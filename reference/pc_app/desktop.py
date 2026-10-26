"""Desktop program (v1.1): a pywebview window around the local server.

    python -m app.desktop [--simulate] [--sim-unplugged] [--start-delay S] [--port 8000]

- Only one instance may run (named mutex); a second start shows a message and exits.
- The web server runs in a background thread and binds to 0.0.0.0 so the phone can watch.
- Closing the window always asks first; ``software off`` is sent on exit. If a set is
  running, the window stays open until the current scan has finished, then closes.
- Data and logs live in ``Documents\\SERS_App`` (see :mod:`app.paths`).
"""
from __future__ import annotations

import argparse
import logging
import socket
import sys
import threading
import time
from pathlib import Path

log = logging.getLogger("mira.desktop")

APP_TITLE = "SERS App - MIRA DS"
MUTEX_NAME = "Local\\SERS_App_MIRA_DS_single_instance"

# MessageBox flags / results (winuser.h)
MB_OK, MB_OKCANCEL = 0x0, 0x1
MB_ICONERROR, MB_ICONQUESTION, MB_ICONWARNING, MB_ICONINFORMATION = 0x10, 0x20, 0x30, 0x40
MB_TOPMOST, MB_SETFOREGROUND = 0x40000, 0x10000
IDOK = 1
ERROR_ALREADY_EXISTS = 183


def message_box(text: str, flags: int = MB_OK | MB_ICONINFORMATION, title: str = APP_TITLE) -> int:
    """Show a Windows message box (works without a console); returns the button id."""
    if sys.platform != "win32":
        print(f"{title}: {text}")
        return IDOK
    import ctypes

    return ctypes.windll.user32.MessageBoxW(None, text, title,
                                            flags | MB_TOPMOST | MB_SETFOREGROUND)


def acquire_single_instance(name: str = MUTEX_NAME):
    """Create the named mutex; return its handle, or None if another instance holds it."""
    if sys.platform != "win32":
        return object()
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    handle = kernel32.CreateMutexW(None, False, name)
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None
    return handle


def release_single_instance(handle) -> None:
    if sys.platform == "win32" and isinstance(handle, int) and handle:
        import ctypes

        ctypes.windll.kernel32.CloseHandle(handle)


def port_free(port: int) -> bool:
    """True if ``0.0.0.0:port`` can be bound right now."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("0.0.0.0", port))
        except OSError:
            return False
    return True


def close_prompt(state: str, software_on: bool) -> tuple[str, int]:
    """Text and icon for the close-confirmation dialog (CLAUDE.md v1.1 item 4)."""
    if state == "measuring":
        return ("A measurement is running.\n\n"
                "SERS App will stop after the current scan (completed scans are saved), "
                "send 'software off' and close.\n"
                "The MIRA will then ask for its PIN.\n\n"
                "Close SERS App?", MB_ICONWARNING)
    if software_on:
        return ("Close SERS App?\n\n"
                "'software off' will be sent to the MIRA; it will then ask for its PIN.",
                MB_ICONQUESTION)
    return "Close SERS App?", MB_ICONQUESTION


class DesktopApp:
    """Owns the worker, the server thread and the window."""

    def __init__(self, args: argparse.Namespace) -> None:
        from .logging_setup import setup_logging
        from .mira.backend import SerialBackend
        from .mira.simulator import SimBackend
        from .paths import DATA_DIR, LOG_DIR
        from .server import create_app
        from .worker import DeviceWorker

        self.args = args
        self.log_path = setup_logging(args.log_dir or LOG_DIR)
        backend = (SimBackend(start_delay=args.start_delay, plugged=not args.sim_unplugged)
                   if args.simulate else SerialBackend())
        presets_file = getattr(args, "presets_file", None)
        self.worker = DeviceWorker(backend, args.data_dir or DATA_DIR,
                                   **({"presets_path": presets_file} if presets_file else {}))
        self.app = create_app(self.worker, phone_port=args.port)
        self.server = None
        self.server_thread: threading.Thread | None = None
        self.window = None
        self._quitting = False

    # ------------------------------------------------------------ server

    def start_server(self, timeout: float = 15.0) -> bool:
        """Run uvicorn in a background thread; True once it is accepting connections.

        The port is checked first: uvicorn starts the app (and so connects to the MIRA
        with ``software on``) before binding, and a clash would then force a PIN login.
        """
        import uvicorn

        if not port_free(self.args.port):
            log.error("port %d is in use", self.args.port)
            return False

        config = uvicorn.Config(self.app, host="0.0.0.0", port=self.args.port,
                                log_config=None, log_level="warning",
                                timeout_graceful_shutdown=3)
        self.server = uvicorn.Server(config)

        def serve() -> None:
            try:
                self.server.run()
            except SystemExit as exc:  # uvicorn exits on startup failure
                log.error("web server stopped during startup (exit %s)", exc.code)

        self.server_thread = threading.Thread(target=serve, name="web-server", daemon=True)
        self.server_thread.start()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.server.started:
                return True
            if not self.server_thread.is_alive():
                return False
            time.sleep(0.05)
        return False

    def stop_server(self) -> None:
        """Stop uvicorn (its lifespan shuts the worker down: software off, close port)."""
        if self.server is not None:
            self.server.should_exit = True
        if self.server_thread is not None:
            self.server_thread.join(150)  # may wait for a running scan to finish
        self.worker.shutdown()  # no-op if the lifespan already did it

    # ------------------------------------------------------------ window

    def on_closing(self) -> bool:
        """pywebview ``closing`` handler (UI thread). Return False to keep the window open."""
        if self._quitting:
            return True
        text, icon = close_prompt(self.worker.state, self.worker.software_on)
        if message_box(text, MB_OKCANCEL | icon) != IDOK:
            return False
        self._quitting = True
        if self.worker.state != "measuring":
            return True
        # Keep the window open (it shows "Cancelling after the current scan ...") and
        # close it once the scan has finished.
        from .worker import Busy

        try:
            self.worker.cancel()
        except Busy:
            pass
        threading.Thread(target=self._close_when_idle, name="close-after-scan",
                         daemon=True).start()
        return False

    def _close_when_idle(self) -> None:
        deadline = time.monotonic() + 150
        while self.worker.state == "measuring" and time.monotonic() < deadline:
            time.sleep(0.2)
        if self.window is not None:
            self.window.destroy()

    def run(self) -> int:
        """Start everything, show the window, clean up when it closes. Returns exit code."""
        import webview

        if not self.start_server():
            message_box(f"Could not start the local server on port {self.args.port}.\n\n"
                        "Is another copy of SERS App (or another program) using it?\n\n"
                        f"Log: {self.log_path}", MB_OK | MB_ICONERROR)
            self.worker.shutdown()
            return 1
        url = f"http://127.0.0.1:{self.args.port}/"
        log.info("server up, opening window on %s", url)
        self.window = webview.create_window(APP_TITLE, url, width=1400, height=900,
                                            min_size=(900, 600))
        self.window.events.closing += self.on_closing
        try:
            webview.start(gui="edgechromium")
        except Exception as exc:
            log.exception("window failed")
            message_box("The window could not be opened.\n\n"
                        "SERS App needs the Microsoft Edge WebView2 Runtime "
                        "(included in Windows 11).\n\n"
                        f"{type(exc).__name__}: {exc}\n\nLog: {self.log_path}",
                        MB_OK | MB_ICONERROR)
            return 1
        finally:
            log.info("window closed, shutting down")
            self.stop_server()
        return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="SERS_App", description="SERS App desktop program")
    ap.add_argument("--simulate", action="store_true", help="use the simulator, not the MIRA")
    ap.add_argument("--sim-unplugged", action="store_true",
                    help="simulator: start with the device unplugged")
    ap.add_argument("--start-delay", type=float, default=2.0,
                    help="simulator: seconds per start (default 2)")
    ap.add_argument("--port", type=int, default=8000, help="HTTP port (default 8000)")
    ap.add_argument("--data-dir", type=Path, default=None,
                    help="where sets are saved (default Documents\\SERS_App\\data)")
    ap.add_argument("--presets-file", type=Path, default=None,
                    help="analyte presets file (default Documents\SERS_App\presets.json)")
    ap.add_argument("--log-dir", type=Path, default=None,
                    help="where logs are written (default Documents\\SERS_App\\logs)")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Entry point of ``SERS_App.exe``."""
    try:
        args = parse_args(argv)
    except SystemExit as exc:  # bad arguments; no console to print to in the exe
        return int(exc.code or 0)
    mutex = acquire_single_instance()
    if mutex is None:
        message_box("SERS App is already running.", MB_OK | MB_ICONINFORMATION)
        return 1
    try:
        return DesktopApp(args).run()
    except Exception as exc:
        log.exception("SERS App failed")
        message_box(f"SERS App stopped because of an error:\n\n{type(exc).__name__}: {exc}",
                    MB_OK | MB_ICONERROR)
        return 1
    finally:
        release_single_instance(mutex)


if __name__ == "__main__":
    sys.exit(main())

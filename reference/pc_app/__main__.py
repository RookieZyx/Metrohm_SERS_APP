"""Start the SERS App server:  ``python -m app [--simulate] [--start-delay S] [--port 8000]``.

Binds to 0.0.0.0 so a phone on the same Wi-Fi can watch. On exit (Ctrl+C, closing the
console window, or an exception) the MIRA gets ``software off`` and the port is closed.
"""
from __future__ import annotations

import argparse
import sys
import threading
import webbrowser
from pathlib import Path

import uvicorn

from .logging_setup import setup_logging
from .mira.backend import SerialBackend
from .netinfo import lan_ipv4
from .mira.simulator import SimBackend
from .server import create_app
from .storage import DATA_DIR
from .worker import DeviceWorker

PIN_REMINDER = "MIRA: 'software off' sent - the device will now ask for its PIN."


def install_console_close_handler(worker: DeviceWorker) -> object | None:
    """On Windows, run the clean shutdown when the console window is closed.

    Windows allows only a few seconds here, so this is best effort; if a scan is
    running, ``software off`` may not get through before the process is killed.
    Returns the handler (keep a reference so it is not garbage-collected).
    """
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    CTRL_CLOSE, CTRL_LOGOFF, CTRL_SHUTDOWN = 2, 5, 6

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)
    def handler(event: int) -> bool:
        if event in (CTRL_CLOSE, CTRL_LOGOFF, CTRL_SHUTDOWN):
            if worker.shutdown(timeout=4.0):
                print(PIN_REMINDER, flush=True)
            return True
        return False  # Ctrl+C / Ctrl+Break: let Python and uvicorn handle it

    ctypes.windll.kernel32.SetConsoleCtrlHandler(handler, True)
    return handler


def main(argv: list[str] | None = None) -> int:
    """Parse arguments, start the worker and the web server, clean up on exit."""
    for stream in (sys.stdout, sys.stderr):  # GBK consoles can't print every character
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(prog="python -m app", description=__doc__)
    ap.add_argument("--simulate", action="store_true", help="use the simulator, not the MIRA")
    ap.add_argument("--start-delay", type=float, default=2.0,
                    help="simulator: seconds per start (default 2)")
    ap.add_argument("--sim-unplugged", action="store_true",
                    help="simulator: start with the device unplugged")
    ap.add_argument("--host", default="0.0.0.0",
                    help="bind address (default 0.0.0.0 = reachable from the phone)")
    ap.add_argument("--port", type=int, default=8000, help="HTTP port (default 8000)")
    ap.add_argument("--no-browser", action="store_true", help="don't open the browser")
    ap.add_argument("--data-dir", type=Path, default=DATA_DIR, help="where sets are saved")
    ap.add_argument("--presets-file", type=Path, default=None,
                    help="analyte presets file (default Documents\SERS_App\presets.json)")
    args = ap.parse_args(argv)

    log_path = setup_logging()
    backend = (SimBackend(start_delay=args.start_delay, plugged=not args.sim_unplugged)
               if args.simulate else SerialBackend())
    worker = DeviceWorker(backend, args.data_dir, **(
        {"presets_path": args.presets_file} if args.presets_file else {}))
    app = create_app(worker, phone_port=args.port if args.host == "0.0.0.0" else None)
    _handler = install_console_close_handler(worker)  # noqa: F841 (keep alive)

    local = f"http://127.0.0.1:{args.port}"
    ip = lan_ipv4() if args.host == "0.0.0.0" else None
    print("SERS App" + (" (SIMULATOR - no hardware)" if args.simulate else ""))
    print(f"  This PC : {local}")
    print(f"  Phone   : http://{ip}:{args.port}" if ip else "  Phone   : (no LAN address found)")
    print(f"  Data    : {args.data_dir}")
    print(f"  Log     : {log_path}")
    print("Press Ctrl+C to quit.", flush=True)

    if not args.no_browser:
        threading.Timer(1.5, webbrowser.open, args=(local,)).start()

    config = uvicorn.Config(app, host=args.host, port=args.port, log_level="warning",
                            timeout_graceful_shutdown=3)
    try:
        uvicorn.Server(config).run()
    finally:
        worker.shutdown()  # no-op if the lifespan already did it
        if worker.software_off_sent:
            print(PIN_REMINDER, flush=True)
        print("Stopped.", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

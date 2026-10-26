"""Command-line smoke test: run one 3-scan set and save it.

    python -m sers.cli --simulate                 # no hardware
    python -m sers.cli --name 4MBA                # REAL device - fires the laser 3 times

Ctrl+C once: stop after the current scan. Ctrl+C twice: quit now (software off is
still sent once any running scan has finished).
"""
from __future__ import annotations

import argparse
import signal
import sys
import threading
from pathlib import Path

from .logging_setup import setup_logging
from .measurement import N_SCANS, run_set
from .mira.device import MiraDevice, Params
from .storage import DATA_DIR, save_set

PIN_REMINDER = "MIRA: 'software off' sent - the device will now ask for its PIN."


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="python -m sers.cli", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--simulate", action="store_true", help="use the simulator, not the MIRA")
    ap.add_argument("--start-delay", type=float, default=2.0,
                    help="simulator: seconds per start (default 2)")
    ap.add_argument("--name", default="sample", help="set name (default: sample)")
    ap.add_argument("--laser", type=int, default=3, help="laser power level 1-5 (default 3)")
    ap.add_argument("--int-time", type=float, default=1.0, help="integration time, s (default 1)")
    ap.add_argument("--averages", type=int, default=1, help="averages 1-10 (default 1)")
    ap.add_argument("--raster", choices=("on", "off"), default="on", help="raster (default on)")
    ap.add_argument("--data-dir", type=Path, default=DATA_DIR, help="where to save sets")
    return ap.parse_args(argv)


def _print_event(e: dict) -> None:
    if e["type"] == "scan_started":
        print(f"  scan {e['index']} / {e['n']} ...  elapsed {e['elapsed_s']:5.1f} s, "
              f"remaining ~{e['remaining_s']:5.1f} s", flush=True)
    elif e["type"] == "spectrum":
        s = e["spectrum"]
        print(f"  scan {e['index']} / {e['n']} done: ScanNumber {s.scan_number}, "
              f"start {s.start_s:.1f} s, download {s.download_s:.2f} s", flush=True)


def main(argv: list[str] | None = None) -> int:
    """Run one measurement set from the command line; return the exit code."""
    for stream in (sys.stdout, sys.stderr):  # e.g. GBK consoles can't print every character
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = _parse_args(argv)
    log_path = setup_logging()
    try:
        params = Params(args.laser, args.int_time, args.averages, args.raster == "on").validate()
    except ValueError as exc:
        print(f"Invalid parameter: {exc}")
        return 2

    print(f"Parameters: laser {params.laser_power}, int_time {params.int_time:g} s, "
          f"averages {params.averages}, raster {'on' if params.raster else 'off'}")
    print(f"Estimated set duration (estimate): {params.set_estimate_s(N_SCANS):.0f} s")
    if not args.simulate:
        answer = input(f"The laser (Class 3B) will fire {N_SCANS} times. Goggles on, tip "
                       "attached, sample in place? Type YES: ")
        if answer.strip() != "YES":
            print("Aborted.")
            return 1

    cancel = threading.Event()

    def on_sigint(signum, frame):  # noqa: ARG001
        if cancel.is_set():
            raise KeyboardInterrupt
        cancel.set()
        print("\nCancel requested - stopping after the current scan (Ctrl+C again to quit now).")

    signal.signal(signal.SIGINT, on_sigint)
    device = MiraDevice(simulate=args.simulate, start_delay=args.start_delay)
    code = 0
    try:
        print("Connecting ...")
        device.connect()
        print(f"Connected on {device.port_name}: serial {device.serial_number}, "
              f"firmware {device.firmware}")
        result = run_set(device, params, name=args.name, cancel=cancel, on_event=_print_event)
        folder = save_set(result, args.data_dir, device.serial_number, device.firmware,
                          simulated=args.simulate)
        print(f"Status: {result.status}" + (f" - {result.error}" if result.error else ""))
        print(f"Total {result.total_s:.1f} s, {len(result.spectra)} / {N_SCANS} scans")
        print(f"Saved to {folder}")
        mean, _ = result.stats()
        if mean is not None:
            x = result.x
            for wn in (1077, 1584):
                i = int(abs(x - wn).argmin())
                print(f"  check: mean intensity at {x[i]:.0f} cm-1 = {mean[i]:.0f} counts")
        code = 0 if result.status == "complete" else 1
    except KeyboardInterrupt:
        print("\nInterrupted.")
        code = 130
    except Exception as exc:
        print(f"Error: {type(exc).__name__}: {exc}")
        code = 1
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)  # don't let a 3rd Ctrl+C skip cleanup
        was_on = device.software_on
        device.close()
        if was_on and not device.software_on:
            print(PIN_REMINDER)
        elif was_on:
            print("WARNING: 'software off' failed - the MIRA may still show 'Connected'.")
        signal.signal(signal.SIGINT, signal.default_int_handler)
        print(f"Log: {log_path}")
    return code


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""taskmon: terminal task manager with live graphs.

Run with:  python3 main.py
Needs only the Python standard library and a Linux /proc filesystem.
"""

import argparse
import curses
import locale
import os
import sys


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Terminal task manager with live graphs.")
    parser.add_argument("-i", "--interval", type=float, default=1.0,
                        help="refresh interval in seconds (default 1.0)")
    parser.add_argument("-n", "--history", type=int, default=120,
                        help="samples kept for the graphs (default 120)")
    args = parser.parse_args(argv)
    if args.interval < 0.1:
        parser.error("interval must be at least 0.1 seconds")
    if not 10 <= args.history <= 3600:
        parser.error("history must be between 10 and 3600")
    return args


def main() -> int:
    args = parse_args()
    if not os.path.exists("/proc/stat"):
        print("taskmon needs Linux (/proc).", file=sys.stderr)
        return 1
    if not sys.stdout.isatty():
        print("taskmon needs an interactive terminal.", file=sys.stderr)
        return 2

    os.environ.setdefault("ESCDELAY", "25")  # make the Esc key responsive
    locale.setlocale(locale.LC_ALL, "")

    from ui import App

    def run(screen):
        App(screen, interval=args.interval, history=args.history).run()

    try:
        curses.wrapper(run)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

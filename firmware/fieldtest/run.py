#!/usr/bin/env python3
"""Copy the field tests to a MicroPython board and run one, with mpremote.

    python run.py                             # fieldtest.run()
    python run.py "fieldtest.overclock()"
    python run.py "si5351_check.check()"
    python run.py "bare_selftest.run()"       # bare board only
    python run.py --port /dev/cu.usbmodem1101 "fieldtest.si5351_off()"

Needs mpremote on the PATH. The files stay on the board, so the same calls
also work from its REPL.
"""

import argparse
import pathlib
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).parent
MODULES = ("si5351", "fieldtest", "si5351_check", "bare_selftest", "burst_code", "beacon", "gps", "long_stability", "xa_probe", "si5351_alive", "joblog", "job")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("call", nargs="?", default="fieldtest.run()")
    ap.add_argument("--port", help="serial port (default: mpremote picks the first board)")
    args = ap.parse_args()

    mpremote = shutil.which("mpremote")
    if mpremote is None:
        sys.exit("mpremote not found: install it with 'uv tool install mpremote' or pip")
    code = "import %s\n_r = %s\nif _r is not None:\n    print(_r)\n" % (
        ", ".join(MODULES), args.call)
    cmd = [mpremote]
    if args.port:
        cmd += ["connect", args.port]
    cmd += ["cp"] + [str(HERE / (m + ".py")) for m in MODULES] + [":", "+", "exec", code]
    sys.exit(subprocess.run(cmd).returncode)


if __name__ == "__main__":
    main()

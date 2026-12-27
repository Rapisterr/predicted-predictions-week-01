"""Sandbox entrypoint for predicted-predictions-week-01.

The make.fun grader runs this file offline, twice, and expects a
byte-identical copy of PREDICTED.json (the bind-by-receipt file) at
/output/PREDICTED.json. Nothing else written here is scored, so this
program does exactly one thing: copy the receipt file, byte for byte.

The live trading strategy lives in bot.py and runs on the entrant's own
infrastructure against api.predicted.gg; it is never executed by the
sandbox.
"""

import os
import shutil
import sys


def source_path():
    # In the grader the repository is mounted at /bot. Locally the file
    # sits beside this script.
    candidates = [
        "/bot/PREDICTED.json",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "PREDICTED.json"),
        os.path.join(os.getcwd(), "PREDICTED.json"),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    raise FileNotFoundError("PREDICTED.json not found in /bot or beside main.py")


def dest_path():
    # The grader provides /output. For a local smoke run, fall back to a
    # ./output directory next to the working directory.
    if os.path.isdir("/output") or os.path.isdir("/bot"):
        return "/output/PREDICTED.json"
    return os.path.join(os.getcwd(), "output", "PREDICTED.json")


def main():
    src = source_path()
    dst = dest_path()
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(src, "rb") as fh:
        payload = fh.read()
    # Write via a temp file in the same directory so a reader never sees
    # a half-written receipt, then rename into place atomically.
    tmp = dst + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(payload)
    os.replace(tmp, dst)
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Sandbox entrypoint: copy the bind receipt to the output directory.

The live trading strategy is bot.py, which runs on the entrant's own
infrastructure against predicted.gg during the race window. The sandbox has
no network and no secrets; it only has to hand PREDICTED.json to the scorer,
byte-identically on every run.
"""
import os
import shutil
import sys


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    candidates = ["/bot/PREDICTED.json", os.path.join(here, "PREDICTED.json")]
    src = next((p for p in candidates if os.path.exists(p)), None)
    if src is None:
        print("PREDICTED.json not found", file=sys.stderr)
        return 1
    out_dir = os.environ.get("MAKEFUN_OUTPUT_DIR") or "/output"
    os.makedirs(out_dir, exist_ok=True)
    shutil.copyfile(src, os.path.join(out_dir, "PREDICTED.json"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

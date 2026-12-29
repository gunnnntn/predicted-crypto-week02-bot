#!/usr/bin/env python3
"""Sandbox entrypoint for predicted-crypto-week-02.

Copies the bind receipt PREDICTED.json from /bot to /output, byte for byte.
Locally (outside the sandbox) it falls back to the PREDICTED.json sitting
next to this file and writes to $MAKEFUN_OUTPUT_DIR or ./output.
Standard library only; no network, no secrets.
"""

import os
import sys


def source_path() -> str:
    sandbox = "/bot/PREDICTED.json"
    if os.path.isfile(sandbox):
        return sandbox
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "PREDICTED.json")


def output_dir() -> str:
    if os.path.isdir("/output"):
        return "/output"
    env_dir = os.environ.get("MAKEFUN_OUTPUT_DIR", "").strip()
    if env_dir:
        return env_dir
    return os.path.join(os.getcwd(), "output")


def main() -> int:
    src = source_path()
    if not os.path.isfile(src):
        print(f"PREDICTED.json not found at {src}", file=sys.stderr)
        return 1
    dst_dir = output_dir()
    os.makedirs(dst_dir, exist_ok=True)
    dst = os.path.join(dst_dir, "PREDICTED.json")
    with open(src, "rb") as fh:
        data = fh.read()
    with open(dst, "wb") as fh:
        fh.write(data)
    print(f"copied {len(data)} bytes to {dst}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

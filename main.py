"""Sandbox entrypoint for predicted-crypto-race-01 (Python 3.13, stdlib only).

Copies PREDICTED.json byte-for-byte to /output/PREDICTED.json (or to
$MAKEFUN_OUTPUT_DIR when set). The live Lantern Grid Capital bot runs outside
the sandbox (python/bot.py); this entrypoint is offline and reads no secrets.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys


def _source_path() -> Path:
    bot_dir = os.environ.get("MAKEFUN_BOT_DIR", "").strip()
    candidates = []
    if bot_dir:
        candidates.append(Path(bot_dir) / "PREDICTED.json")
    candidates.append(Path(__file__).resolve().parent / "PREDICTED.json")
    candidates.append(Path("/bot/PREDICTED.json"))
    candidates.append(Path.cwd() / "PREDICTED.json")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]


def main() -> int:
    src = _source_path()
    try:
        payload = src.read_bytes()
    except OSError as exc:
        print(f"PREDICTED.json could not be read from {src}: {exc}", file=sys.stderr)
        return 1

    env_out = os.environ.get("MAKEFUN_OUTPUT_DIR", "").strip()
    primary = Path(env_out) if env_out else Path("/output")
    try:
        primary.mkdir(parents=True, exist_ok=True)
        (primary / "PREDICTED.json").write_bytes(payload)
    except OSError as exc:
        # Repo-local fallback so a local run still produces the artifact.
        try:
            fallback = Path(__file__).resolve().parent / "output"
            fallback.mkdir(parents=True, exist_ok=True)
            (fallback / "PREDICTED.json").write_bytes(payload)
        except OSError:
            print(f"PREDICTED.json could not be copied to {primary}: {exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

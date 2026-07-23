#!/usr/bin/env python3
"""Add the speech token variable mapping to the existing collector compose file."""

from __future__ import annotations

import argparse
import shutil
from datetime import datetime, timezone
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--compose",
        type=Path,
        required=True,
        help="Path to the existing Collector docker-compose.yaml",
    )
    args = parser.parse_args()
    path = args.compose.expanduser()
    if not path.is_file():
        raise SystemExit(f"compose file not found: {path}")
    text = path.read_text()
    if "SPEECH_INGEST_TOKEN" in text:
        raise SystemExit("SPEECH_INGEST_TOKEN mapping is already present; refusing to duplicate it")
    marker = "    environment:\n"
    if marker not in text:
        raise SystemExit("compose file does not contain the expected service environment block")
    backup = path.with_name(f"{path.name}.bak.{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}")
    shutil.copy2(path, backup)
    text = text.replace(marker, marker + "      - SPEECH_INGEST_TOKEN=${SPEECH_INGEST_TOKEN}\n", 1)
    path.write_text(text)
    print(f"backed up compose file to {backup}")
    print(f"added speech token mapping to {path}")


if __name__ == "__main__":
    main()

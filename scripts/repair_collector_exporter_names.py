#!/usr/bin/env python3
"""Backup-first migration from the Collector's deprecated otlphttp alias."""

from __future__ import annotations

import argparse
import shutil
from datetime import datetime, timezone
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--config",
        type=Path,
        required=True,
        help="Path to the existing Collector agent_config.yaml",
    )
    args = parser.parse_args()
    path = args.config.expanduser()
    text = path.read_text()
    if "otlphttp/" not in text:
        print(f"Collector exporter names are current in {path}")
        return
    updated = text.replace("otlphttp/", "otlp_http/")
    backup = path.with_name(f"{path.name}.bak.{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}")
    shutil.copy2(path, backup)
    path.write_text(updated)
    print(f"backed up collector config to {backup}")
    print(f"migrated deprecated otlphttp aliases in {path}")


if __name__ == "__main__":
    main()

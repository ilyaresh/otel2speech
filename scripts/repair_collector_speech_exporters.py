#!/usr/bin/env python3
"""Split an earlier shared speech exporter into isolated Codex/Claude queues."""

from __future__ import annotations

import argparse
import shutil
from datetime import datetime, timezone
from pathlib import Path


SHARED = "otlp_http/speech"
CODEX = "otlp_http/speech/codex"
CLAUDE = "otlp_http/speech/claude"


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
    if CODEX in text or CLAUDE in text:
        raise SystemExit("isolated speech exporters are already present")
    if f"  {SHARED}:" not in text:
        raise SystemExit("shared speech exporter was not found")
    block_start = text.index(f"  {SHARED}:")
    block_end = text.index("\n\nservice:\n", block_start)
    block = text[block_start:block_end]
    codex_block = block.replace(f"  {SHARED}:", f"  {CODEX}:", 1)
    claude_block = block.replace(f"  {SHARED}:", f"  {CLAUDE}:", 1)
    replacement = codex_block + "\n\n" + claude_block
    updated = text[:block_start] + replacement + text[block_end:]
    updated = updated.replace("exporters: [splunk_hec/codex, otlp_http/speech]", f"exporters: [splunk_hec/codex, {CODEX}]")
    updated = updated.replace("exporters: [splunk_hec/claude, otlp_http/speech]", f"exporters: [splunk_hec/claude, {CLAUDE}]")
    updated = updated.replace("exporters: [otlp_http/speech]", f"exporters: [{CLAUDE}]")
    backup = path.with_name(f"{path.name}.bak.{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}")
    shutil.copy2(path, backup)
    path.write_text(updated)
    print(f"backed up collector config to {backup}")
    print(f"split shared speech exporter into isolated Codex/Claude exporters in {path}")


if __name__ == "__main__":
    main()

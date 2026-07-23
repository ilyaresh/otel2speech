#!/usr/bin/env python3
"""Backup-first split of the existing Collector into explicit agent filters."""

from __future__ import annotations

import argparse
import shutil
from datetime import datetime, timezone
from pathlib import Path


FILTERS = '''  filter/drop_claude_logs:
    error_mode: ignore
    logs:
      log_record:
        - resource.attributes["service.name"] == "claude_code"
        - resource.attributes["service.name"] == "claude"
        - resource.attributes["service.name"] == "claude-code"

  filter/drop_non_claude_logs:
    error_mode: ignore
    logs:
      log_record:
        - resource.attributes["service.name"] != "claude_code" and resource.attributes["service.name"] != "claude" and resource.attributes["service.name"] != "claude-code"

  filter/drop_non_claude_traces:
    error_mode: ignore
    traces:
      span:
        - resource.attributes["service.name"] != "claude_code" and resource.attributes["service.name"] != "claude" and resource.attributes["service.name"] != "claude-code"
'''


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
    if "filter/drop_claude_logs:" in text:
        if 'resource.attributes["service.name"] == "claude-code"' in text:
            print(f"explicit agent filter split already present in {path}")
            return
        updated = text.replace(
            '        - resource.attributes["service.name"] == "claude_code"\n        - resource.attributes["service.name"] == "claude"',
            '        - resource.attributes["service.name"] == "claude_code"\n        - resource.attributes["service.name"] == "claude"\n        - resource.attributes["service.name"] == "claude-code"',
            1,
        )
        updated = updated.replace(
            'resource.attributes["service.name"] != "claude_code" and resource.attributes["service.name"] != "claude"',
            'resource.attributes["service.name"] != "claude_code" and resource.attributes["service.name"] != "claude" and resource.attributes["service.name"] != "claude-code"',
        )
        backup = path.with_name(f"{path.name}.bak.{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}")
        shutil.copy2(path, backup)
        path.write_text(updated)
        print(f"backed up collector config to {backup}")
        print(f"added claude-code service-name routing to {path}")
        return
    if "connectors:\n" not in text or "    logs/codex:\n      receivers: [routing]" not in text:
        raise SystemExit("expected routed Collector config shape was not found")

    updated = text
    connectors_start = updated.index("connectors:\n")
    processors_start = updated.index("\nprocessors:\n", connectors_start)
    updated = updated[:connectors_start] + updated[processors_start:]
    updated = updated.replace("\nprocessors:\n", "\nprocessors:\n" + FILTERS + "\n", 1)
    updated = updated.replace("    logs:\n      receivers: [otlp]\n      exporters: [routing]\n\n", "", 1)
    updated = updated.replace(
        "    logs/codex:\n      receivers: [routing]\n      processors: [transform/normalize, batch]",
        "    logs/codex:\n      receivers: [otlp]\n      processors: [filter/drop_claude_logs, transform/normalize, batch]",
        1,
    )
    updated = updated.replace(
        "    logs/claude:\n      receivers: [routing]\n      processors: [transform/normalize, batch]",
        "    logs/claude:\n      receivers: [otlp]\n      processors: [filter/drop_non_claude_logs, transform/normalize, batch]",
        1,
    )
    updated = updated.replace("    traces:\n      receivers: [otlp]\n      exporters: [routing/traces]\n\n", "", 1)
    updated = updated.replace(
        "    traces/claude:\n      receivers: [routing/traces]\n      processors: [batch/speech]",
        "    traces/claude:\n      receivers: [otlp]\n      processors: [filter/drop_non_claude_traces, batch/speech]",
        1,
    )
    backup = path.with_name(f"{path.name}.bak.{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}")
    shutil.copy2(path, backup)
    path.write_text(updated)
    print(f"backed up collector config to {backup}")
    print(f"installed explicit Codex/Claude filter split in {path}")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Backup-first migration of the original Collector config to OTEL2Speech."""

from __future__ import annotations

import argparse
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path


EXPORTER_BLOCK = '''  otlp_http/speech/codex:
    endpoint: http://host.docker.internal:17860
    headers:
      x-speech-ingest-token: "${SPEECH_INGEST_TOKEN}"
    sending_queue:
      enabled: true
      num_consumers: 1
      queue_size: 10000
    retry_on_failure:
      enabled: true
      initial_interval: 1s
      max_interval: 10s
      max_elapsed_time: 0s

  otlp_http/speech/claude:
    endpoint: http://host.docker.internal:17860
    headers:
      x-speech-ingest-token: "${SPEECH_INGEST_TOKEN}"
    sending_queue:
      enabled: true
      num_consumers: 1
      queue_size: 10000
    retry_on_failure:
      enabled: true
      initial_interval: 1s
      max_interval: 10s
      max_elapsed_time: 0s
'''

PROCESSOR_BLOCK = '''  filter/drop_claude_logs:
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

  batch/speech:
    timeout: 1s
'''

TRACE_PIPELINE = '''
    traces/claude:
      receivers: [otlp]
      processors: [filter/drop_non_claude_traces, batch/speech]
      exporters: [otlp_http/speech/claude]
'''


def _top_level_span(text: str, header: str) -> tuple[int, int]:
    match = re.search(rf"(?m)^{re.escape(header)}\s*$", text)
    if match is None:
        raise SystemExit(f"expected top-level block {header!r} was not found")
    next_block = re.search(r"(?m)^\S", text[match.end() :])
    end = match.end() + (next_block.start() if next_block else len(text[match.end() :]))
    return match.start(), end


def _named_span(text: str, header: str, indent: int) -> tuple[int, int]:
    prefix = " " * indent
    match = re.search(rf"(?m)^{re.escape(prefix + header)}\s*$", text)
    if match is None:
        raise SystemExit(f"expected pipeline {header!r} was not found")
    next_block = re.search(rf"(?m)^{re.escape(prefix)}\S", text[match.end() :])
    end = match.end() + (next_block.start() if next_block else len(text[match.end() :]))
    return match.start(), end


def _remove_original_routing(text: str) -> tuple[str, int]:
    start, end = _top_level_span(text, "connectors:")
    section = text[start:end]
    route_match = re.search(r"(?m)^  routing:\s*$", section)
    if route_match is None:
        raise SystemExit("connectors block does not contain the expected routing connector")
    route_end_match = re.search(r"(?m)^  \S", section[route_match.end() :])
    route_end = route_match.end() + (route_end_match.start() if route_end_match else len(section[route_match.end() :]))
    route_block = section[route_match.start() : route_end]
    if not re.search(r"(?m)^    default_pipelines: \[logs/codex\]", route_block):
        raise SystemExit("routing connector is not the expected original Codex-default baseline")

    route_start = route_match.start()
    while route_start > 0:
        previous_start = section.rfind("\n", 0, route_start - 1) + 1
        previous_line = section[previous_start:route_start].rstrip("\n")
        if previous_line.startswith("  #"):
            route_start = previous_start
            continue
        break
    remaining = section[:route_start] + section[route_end:]
    meaningful_lines = [
        line for line in remaining.splitlines()[1:] if line.strip() and not line.lstrip().startswith("#")
    ]
    if meaningful_lines:
        return text[:start] + remaining + text[end:], 1
    return text[:start] + text[end:], 1


def _remove_logs_ingress(text: str) -> tuple[str, int]:
    service_start, _ = _top_level_span(text, "service:")
    relative = text[service_start:]
    start, end = _named_span(relative, "logs:", 4)
    block = relative[start:end]
    if "      receivers: [otlp]" not in block or "      exporters: [routing]" not in block:
        raise SystemExit("logs ingress is not the expected routing ingress")
    return text[:service_start] + relative[:start] + relative[end:], 1


def _replace_pipeline(text: str, name: str, drop_filter: str, exporter: str) -> tuple[str, int]:
    start, end = _named_span(text, name, 4)
    block = text[start:end]
    pipeline_name = name.rstrip(":").split("/")[-1]
    replacements = (
        ("      receivers: [routing]", "      receivers: [otlp]"),
        ("      processors: [transform/normalize, batch]", f"      processors: [{drop_filter}, transform/normalize, batch]"),
        (f"      exporters: [splunk_hec/{pipeline_name}]", f"      exporters: [splunk_hec/{pipeline_name}, {exporter}]"),
    )
    for old, new in replacements:
        if block.count(old) != 1:
            raise SystemExit(f"pipeline {name!r} did not contain exactly one expected {old!r}")
        block = block.replace(old, new, 1)
    return text[:start] + block + text[end:], 1


def _assert_final(text: str) -> None:
    required = (
        "logs/codex:\n      receivers: [otlp]\n      processors: [filter/drop_claude_logs, transform/normalize, batch]",
        "logs/claude:\n      receivers: [otlp]\n      processors: [filter/drop_non_claude_logs, transform/normalize, batch]",
        "traces/claude:\n      receivers: [otlp]\n      processors: [filter/drop_non_claude_traces, batch/speech]",
        "exporters: [splunk_hec/codex, otlp_http/speech/codex]",
        "exporters: [splunk_hec/claude, otlp_http/speech/claude]",
    )
    missing = [value for value in required if value not in text]
    if missing or "      receivers: [otlp]\n      exporters: [routing]" in text:
        raise SystemExit("final Collector architecture invariants were not satisfied; refusing to write")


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
    if not path.is_file():
        raise SystemExit(f"collector config not found: {path}")
    original = path.read_text()
    if "otlp_http/speech/" in original:
        raise SystemExit("otlp_http/speech is already present; refusing to duplicate it")
    for required in ("processors:\n", "exporters:\n", "service:\n", "logs/codex:", "logs/claude:"):
        if required not in original:
            raise SystemExit(f"collector config does not match expected baseline: {required!r}")

    updated, routing_removed = _remove_original_routing(original)
    updated, ingress_removed = _remove_logs_ingress(updated)
    updated = updated.replace("\n  transform/normalize:", "\n" + PROCESSOR_BLOCK + "\n  transform/normalize:", 1)
    if updated == original or routing_removed != 1 or ingress_removed != 1:
        raise SystemExit("failed to insert Collector processors or remove the old routing ingress; refusing to write")
    updated = updated.replace("\nservice:\n", "\n" + EXPORTER_BLOCK + "\nservice:\n", 1)
    updated, codex_replaced = _replace_pipeline(updated, "logs/codex:", "filter/drop_claude_logs", "otlp_http/speech/codex")
    updated, claude_replaced = _replace_pipeline(updated, "logs/claude:", "filter/drop_non_claude_logs", "otlp_http/speech/claude")
    if codex_replaced != 1 or claude_replaced != 1 or "traces/claude:" in updated:
        raise SystemExit("not every expected Collector pipeline replacement occurred; refusing to write")
    updated = updated.rstrip() + TRACE_PIPELINE
    _assert_final(updated)

    backup = path.with_name(f"{path.name}.bak.{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}")
    shutil.copy2(path, backup)
    path.write_text(updated)
    print(f"backed up collector config to {backup}")
    print(f"installed explicit Codex/Claude filter architecture in {path}")


if __name__ == "__main__":
    main()

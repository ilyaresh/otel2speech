#!/usr/bin/env python3
"""Non-blocking Codex lifecycle hook with a dependency-free OTLP protobuf encoder."""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from typing import Any


def varint(value: int) -> bytes:
    output = bytearray()
    value = max(0, int(value))
    while value > 0x7F:
        output.append((value & 0x7F) | 0x80)
        value >>= 7
    output.append(value)
    return bytes(output)


def field(number: int, payload: bytes) -> bytes:
    return varint((number << 3) | 2) + varint(len(payload)) + payload


def string_field(number: int, value: str) -> bytes:
    return field(number, value.encode("utf-8"))


def fixed64_field(number: int, value: int) -> bytes:
    return varint((number << 3) | 1) + int(value).to_bytes(8, "little", signed=False)


def any_string(value: str) -> bytes:
    return string_field(1, value)


def key_value(key: str, value: str) -> bytes:
    return string_field(1, key) + field(2, any_string(value))


def attributes(values: dict[str, str], field_number: int = 1) -> bytes:
    return b"".join(field(field_number, key_value(key, value)) for key, value in values.items())


def otlp_logs(event_name: str, event: dict[str, Any], session_id: str, turn_id: str, content: str) -> bytes:
    now = time.time_ns()
    attrs = {
        "event.name": event_name,
        "session.id": session_id,
        "turn.id": turn_id,
    }
    if event_name == "user_prompt":
        attrs["prompt"] = content
    else:
        attrs["response"] = content
        attrs["is_final"] = "true"
        attrs["is_main_agent"] = "true"
    # Resource.attributes is itself repeated field 1. ResourceLogs below adds
    # the enclosing Resource message, so wrapping this once more corrupts the
    # first KeyValue and drops service.name at the Collector.
    resource = attributes({"service.name": "codex", "service.version": "0.142.2"})
    scope = string_field(1, "otel2speech.codex.hook")
    record = (
        fixed64_field(1, now)
        + fixed64_field(11, now)
        + field(5, any_string(content))
        + attributes(attrs, field_number=6)
    )
    scope_logs = field(1, scope) + field(2, record)
    resource_logs = field(1, resource) + field(2, scope_logs)
    return field(1, resource_logs)


def first(event: dict[str, Any], *names: str) -> str:
    for name in names:
        value = event.get(name)
        if value not in (None, ""):
            return str(value)
    return ""


def send(event_name: str, event: dict[str, Any]) -> None:
    session_id = first(event, "session_id", "sessionId", "session.id", "conversation_id")
    turn_id = first(event, "turn_id", "turnId", "turn.id", "interaction_id")
    if event_name == "user_prompt":
        content = first(event, "prompt", "user_prompt", "prompt_text", "text")
    else:
        content = first(event, "response", "assistant_response", "last_assistant_message", "text")
    if not session_id or not content:
        return
    collector = os.environ.get("OTEL_COLLECTOR_ENDPOINT", "http://127.0.0.1:4318").rstrip("/")
    if not collector.endswith("/v1/logs"):
        collector = f"{collector}/v1/logs"
    request = urllib.request.Request(
        collector,
        data=otlp_logs(event_name, event, session_id, turn_id, content),
        headers={
            "Content-Type": "application/x-protobuf",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=float(os.environ.get("OTEL_EXPORT_TIMEOUT_MS", "500")) / 1000):
            pass
    except Exception:
        # Hooks must never change agent behavior or print non-JSON diagnostics.
        return


def main() -> None:
    event_name = (sys.argv[1] if len(sys.argv) > 1 else os.environ.get("CODEX_HOOK_EVENT", "")).strip()
    event = {}
    try:
        value = json.load(sys.stdin)
        if isinstance(value, dict):
            event = value
    except Exception:
        event = {}
    if event_name in {"UserPromptSubmit", "user_prompt"}:
        send("user_prompt", event)
    elif event_name in {"Stop", "assistant_response"}:
        send("assistant_response", event)
    print(json.dumps({"continue": True}, separators=(",", ":")))


if __name__ == "__main__":
    main()

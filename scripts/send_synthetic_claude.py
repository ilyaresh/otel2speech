#!/usr/bin/env python3
"""Send a content-bearing synthetic Claude OTLP correlation sequence."""

from __future__ import annotations

import argparse
import hashlib
import time
import urllib.error
import urllib.request

from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest


def add_attr(container, key: str, value: str) -> None:
    item = container.attributes.add()
    item.key = key
    item.value.string_value = value


def add_resource(container, service_name: str) -> None:
    add_attr(container.resource, "service.name", service_name)


def log_batch(session_id: str, turn_id: str, prompt_id: str, marker: str) -> bytes:
    request = ExportLogsServiceRequest()
    resource_logs = request.resource_logs.add()
    add_resource(resource_logs, "claude-code")
    scope_logs = resource_logs.scope_logs.add()
    scope_logs.scope.name = "otel2speech.synthetic.claude"
    records = (
        ("user_prompt", {"prompt": f"{marker} prompt"}),
        ("assistant_response", {"response": f"{marker} first", "event.sequence": "1"}),
        ("assistant_response", {"response": f"{marker} final", "event.sequence": "2"}),
    )
    now = time.time_ns()
    for event_name, content in records:
        record = scope_logs.log_records.add()
        record.time_unix_nano = now
        record.body.string_value = next(iter(content.values()))
        add_attr(record, "event.name", event_name)
        add_attr(record, "session.id", session_id)
        add_attr(record, "turn.id", turn_id)
        add_attr(record, "prompt.id", prompt_id)
        if event_name == "assistant_response":
            add_attr(record, "component", "repl_main_thread")
        for key, value in content.items():
            add_attr(record, key, value)
    return request.SerializeToString()


def root_trace(session_id: str, turn_id: str, marker: str, trace_id: bytes) -> bytes:
    request = ExportTraceServiceRequest()
    resource_spans = request.resource_spans.add()
    add_resource(resource_spans, "claude-code")
    scope_spans = resource_spans.scope_spans.add()
    scope_spans.scope.name = "otel2speech.synthetic.claude"
    span = scope_spans.spans.add()
    span.name = "claude_code.interaction"
    span.trace_id = trace_id
    span.span_id = b"synspan1"
    now = time.time_ns()
    span.start_time_unix_nano = now
    span.end_time_unix_nano = now + 1_000_000
    add_attr(span, "session.id", session_id)
    add_attr(span, "turn.id", turn_id)
    add_attr(span, "user_prompt", f"{marker} prompt")
    return request.SerializeToString()


def post(endpoint: str, path: str, payload: bytes) -> int:
    request = urllib.request.Request(
        endpoint.rstrip("/") + path,
        data=payload,
        headers={"Content-Type": "application/x-protobuf"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=3) as response:
        return response.status


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--endpoint", default="http://127.0.0.1:4318")
    parser.add_argument("--marker", default="OTEL2SPEECH_SYNTHETIC_CLAUDE")
    parser.add_argument("--session-id", default="synthetic-claude")
    parser.add_argument("--turn-id", default="turn-1")
    args = parser.parse_args()
    trace_id = hashlib.sha256(f"{args.session_id}|{args.turn_id}|{args.marker}".encode()).digest()[:16]
    try:
        trace_status = post(args.endpoint, "/v1/traces", root_trace(args.session_id, args.turn_id, args.marker, trace_id))
        log_status = post(args.endpoint, "/v1/logs", log_batch(args.session_id, args.turn_id, "synthetic-prompt", args.marker))
    except (OSError, urllib.error.URLError) as exc:
        raise SystemExit(f"synthetic Claude OTLP delivery failed: {type(exc).__name__}") from exc
    print(f"synthetic Claude sent: traces_http={trace_status} logs_http={log_status} log_records=3")


if __name__ == "__main__":
    main()

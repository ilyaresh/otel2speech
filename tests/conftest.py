from __future__ import annotations

from datetime import datetime, timezone

from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest


def add_attr(container, key: str, value: object) -> None:
    item = container.attributes.add()
    item.key = key
    if isinstance(value, bool):
        item.value.bool_value = value
    elif isinstance(value, int):
        item.value.int_value = value
    elif isinstance(value, float):
        item.value.double_value = value
    else:
        item.value.string_value = str(value)


def add_resource(resource, attrs: dict[str, object]) -> None:
    for key, value in attrs.items():
        item = resource.attributes.add()
        item.key = key
        item.value.string_value = str(value)


def log_request(
    *,
    source: str,
    event_name: str,
    session_id: str = "session-1",
    turn_id: str = "turn-1",
    prompt: str = "",
    response: str = "",
    component: str = "",
    prompt_event_id: str = "",
    trace_id: bytes | str = b"",
    sequence: str = "",
    event_sequence: str = "",
    is_final: bool | None = None,
    is_main_agent: bool | None = None,
    timestamp: datetime | None = None,
) -> bytes:
    request = ExportLogsServiceRequest()
    resource_logs = request.resource_logs.add()
    add_resource(resource_logs.resource, {"service.name": source})
    scope_logs = resource_logs.scope_logs.add()
    scope_logs.scope.name = "test"
    record = scope_logs.log_records.add()
    if trace_id:
        record.trace_id = bytes.fromhex(trace_id) if isinstance(trace_id, str) else trace_id
    record.time_unix_nano = int((timestamp or datetime.now(timezone.utc)).timestamp() * 1_000_000_000)
    record.body.string_value = response or prompt
    add_attr(record, "event.name", event_name)
    add_attr(record, "session.id", session_id)
    if turn_id:
        add_attr(record, "turn.id", turn_id)
    if prompt:
        add_attr(record, "prompt", prompt)
    if response:
        add_attr(record, "response", response)
    if component:
        add_attr(record, "component", component)
        add_attr(record, "query_source", component)
    if prompt_event_id:
        add_attr(record, "prompt.id", prompt_event_id)
    if sequence:
        add_attr(record, "interaction.sequence", sequence)
    if event_sequence:
        add_attr(record, "event.sequence", event_sequence)
    if is_final is not None:
        add_attr(record, "is_final", is_final)
    if is_main_agent is not None:
        add_attr(record, "is_main_agent", is_main_agent)
    return request.SerializeToString()


def trace_request(
    *,
    source: str = "claude_code",
    name: str = "claude_code.interaction",
    session_id: str = "session-1",
    turn_id: str = "turn-1",
    prompt_event_id: str = "",
    trace_id: bytes | str = b"1234567890123456",
    sequence: str = "",
    event_sequence: str = "",
    user_prompt: str = "",
    parent_span_id: bytes = b"",
    timestamp: datetime | None = None,
) -> bytes:
    request = ExportTraceServiceRequest()
    resource_spans = request.resource_spans.add()
    add_resource(resource_spans.resource, {"service.name": source})
    scope_spans = resource_spans.scope_spans.add()
    scope_spans.scope.name = "test"
    span = scope_spans.spans.add()
    span.name = name
    span.trace_id = bytes.fromhex(trace_id) if isinstance(trace_id, str) else trace_id
    span.span_id = b"12345678"
    span.parent_span_id = parent_span_id
    start = int((timestamp or datetime.now(timezone.utc)).timestamp() * 1_000_000_000)
    span.start_time_unix_nano = start
    span.end_time_unix_nano = start + 1_000_000
    add_attr(span, "session.id", session_id)
    add_attr(span, "turn.id", turn_id)
    if prompt_event_id:
        add_attr(span, "prompt.id", prompt_event_id)
    if sequence:
        add_attr(span, "interaction.sequence", sequence)
    if event_sequence:
        add_attr(span, "event.sequence", event_sequence)
    if user_prompt:
        add_attr(span, "user_prompt", user_prompt)
    return request.SerializeToString()

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable

from google.protobuf.message import Message
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue


def any_value_to_python(value: AnyValue) -> Any:
    kind = value.WhichOneof("value")
    if kind == "string_value":
        return value.string_value
    if kind == "bool_value":
        return value.bool_value
    if kind == "int_value":
        return value.int_value
    if kind == "double_value":
        return value.double_value
    if kind == "bytes_value":
        return bytes(value.bytes_value)
    if kind == "array_value":
        return [any_value_to_python(item) for item in value.array_value.values]
    if kind == "kvlist_value":
        return {item.key: any_value_to_python(item.value) for item in value.kvlist_value.values}
    return None


def attributes_to_dict(values: Iterable[KeyValue]) -> dict[str, Any]:
    return {item.key: any_value_to_python(item.value) for item in values}


def timestamp_from_nanos(nanos: int, fallback: datetime | None = None) -> datetime:
    if nanos:
        return datetime.fromtimestamp(nanos / 1_000_000_000, tz=timezone.utc)
    return fallback or datetime.now(timezone.utc)


def parse_json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


@dataclass(slots=True)
class LogEvent:
    body: Any
    attributes: dict[str, Any]
    resource: dict[str, Any]
    scope_name: str
    time: datetime
    trace_id: str = ""
    span_id: str = ""

    @property
    def body_object(self) -> dict[str, Any]:
        return parse_json_object(self.body)

    def values(self) -> dict[str, Any]:
        values = dict(self.resource)
        values.update(self.attributes)
        values.update(self.body_object)
        if isinstance(self.body, str):
            values.setdefault("body", self.body)
        return values


@dataclass(slots=True)
class SpanEvent:
    name: str
    attributes: dict[str, Any]
    resource: dict[str, Any]
    start_time: datetime
    end_time: datetime
    parent_span_id: str
    trace_id: str
    span_id: str
    status_code: int = 0

    def values(self) -> dict[str, Any]:
        values = dict(self.resource)
        values.update(self.attributes)
        return values


def _hex_id(raw: bytes) -> str:
    return bytes(raw).hex() if raw else ""


def iter_log_events(request: ExportLogsServiceRequest) -> Iterable[LogEvent]:
    for resource_logs in request.resource_logs:
        resource = attributes_to_dict(resource_logs.resource.attributes)
        for scope_logs in resource_logs.scope_logs:
            scope_name = scope_logs.scope.name
            for record in scope_logs.log_records:
                yield LogEvent(
                    body=any_value_to_python(record.body),
                    attributes=attributes_to_dict(record.attributes),
                    resource=resource,
                    scope_name=scope_name,
                    time=timestamp_from_nanos(record.time_unix_nano or record.observed_time_unix_nano),
                    trace_id=_hex_id(record.trace_id),
                    span_id=_hex_id(record.span_id),
                )


def iter_spans(request: ExportTraceServiceRequest) -> Iterable[SpanEvent]:
    for resource_spans in request.resource_spans:
        resource = attributes_to_dict(resource_spans.resource.attributes)
        for scope_spans in resource_spans.scope_spans:
            for span in scope_spans.spans:
                yield SpanEvent(
                    name=span.name,
                    attributes=attributes_to_dict(span.attributes),
                    resource=resource,
                    start_time=timestamp_from_nanos(span.start_time_unix_nano),
                    end_time=timestamp_from_nanos(span.end_time_unix_nano),
                    parent_span_id=_hex_id(span.parent_span_id),
                    trace_id=_hex_id(span.trace_id),
                    span_id=_hex_id(span.span_id),
                    status_code=span.status.code,
                )


def parse_message(payload: bytes, message_type: type[Message]) -> Message:
    message = message_type()
    message.ParseFromString(payload)
    return message

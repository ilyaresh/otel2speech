from __future__ import annotations

from app.normalization import TurnCorrelator
from app.otlp import iter_log_events, parse_message
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest

from .conftest import log_request, trace_request
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from app.otlp import iter_spans


def test_protobuf_log_and_trace_decoding() -> None:
    logs = parse_message(log_request(source="codex", event_name="user_prompt", prompt="hi"), ExportLogsServiceRequest)
    events = list(iter_log_events(logs))
    assert events[0].attributes["event.name"] == "user_prompt"
    traces = parse_message(trace_request(), ExportTraceServiceRequest)
    spans = list(iter_spans(traces))
    assert spans[0].name == "claude_code.interaction"


def test_subagent_compaction_intermediate_and_duplicate_events_are_ignored() -> None:
    correlator = TurnCorrelator()
    for event_name, kwargs in (
        ("assistant_response", {"response": "subagent", "is_main_agent": False}),
        ("compaction_summary", {"response": "compact"}),
        ("assistant_response_intermediate", {"response": "partial"}),
    ):
        request = parse_message(log_request(source="codex", event_name=event_name, **kwargs), ExportLogsServiceRequest)
        assert not list(correlator.ingest_log(next(iter(iter_log_events(request)))))
    prompt_request = parse_message(log_request(source="codex", event_name="user_prompt", prompt="do it"), ExportLogsServiceRequest)
    response_request = parse_message(log_request(source="codex", event_name="assistant_response", response="done"), ExportLogsServiceRequest)
    assert len(correlator.ingest_log(next(iter(iter_log_events(prompt_request))))) == 0
    first = correlator.ingest_log(next(iter(iter_log_events(response_request))))
    duplicate = correlator.ingest_log(next(iter(iter_log_events(response_request))))
    assert len(first) == 1
    assert duplicate == []


def test_codex_desktop_without_turn_ids_emits_each_session_turn_once() -> None:
    correlator = TurnCorrelator()

    def ingest(payload: bytes):
        request = parse_message(payload, ExportLogsServiceRequest)
        return correlator.ingest_log(next(iter(iter_log_events(request))))

    first_prompt = log_request(
        source="codex", event_name="user_prompt", session_id="desktop", turn_id="",
        prompt="first desktop prompt",
    )
    first_response = log_request(
        source="codex", event_name="assistant_response", session_id="desktop", turn_id="",
        response="first desktop response",
    )
    second_prompt = log_request(
        source="codex", event_name="user_prompt", session_id="desktop", turn_id="",
        prompt="second desktop prompt",
    )
    second_response = log_request(
        source="codex", event_name="assistant_response", session_id="desktop", turn_id="",
        response="second desktop response",
    )

    assert ingest(first_prompt) == []
    first = ingest(first_response)
    assert ingest(first_response) == []
    assert ingest(second_prompt) == []
    second = ingest(second_response)

    assert len(first) == len(second) == 1
    assert first[0].turn_id.startswith("codex-")
    assert second[0].turn_id.startswith("codex-")
    assert first[0].turn_id != second[0].turn_id
    assert first[0].prompt == "first desktop prompt"
    assert second[0].response == "second desktop response"
    assert correlator.emitted_count == 2


def test_codex_desktop_without_turn_id_handles_response_before_prompt() -> None:
    correlator = TurnCorrelator()
    response = parse_message(
        log_request(
            source="codex", event_name="assistant_response", session_id="desktop-reordered",
            turn_id="", response="response arrived first",
        ),
        ExportLogsServiceRequest,
    )
    prompt = parse_message(
        log_request(
            source="codex", event_name="user_prompt", session_id="desktop-reordered",
            turn_id="", prompt="prompt arrived second",
        ),
        ExportLogsServiceRequest,
    )

    assert correlator.ingest_log(next(iter(iter_log_events(response)))) == []
    emitted = correlator.ingest_log(next(iter(iter_log_events(prompt))))
    assert len(emitted) == 1
    assert emitted[0].prompt == "prompt arrived second"
    assert emitted[0].response == "response arrived first"
    assert emitted[0].turn_id.startswith("codex-")


def test_claude_root_trace_is_not_accepted_when_nested() -> None:
    correlator = TurnCorrelator()
    assert correlator.ingest_span(next(iter(iter_spans(parse_message(trace_request(parent_span_id=b"parent12"), ExportTraceServiceRequest))))) == []


def test_claude_interleaved_turns_use_prompt_id_then_trace_id_and_latest_main_response() -> None:
    correlator = TurnCorrelator()
    trace_one = "11" * 16
    trace_two = "22" * 16
    events = [
        log_request(
            source="claude_code", event_name="assistant_response", session_id="shared",
            turn_id="turn-one", prompt_event_id="prompt-one", trace_id=trace_one,
            response="turn one first response", component="repl_main_thread", sequence="1",
        ),
        log_request(
            source="claude_code", event_name="assistant_response", session_id="shared",
            turn_id="turn-two", trace_id=trace_two,
            response="turn two response", component="repl_main_thread", sequence="1",
        ),
        log_request(
            source="claude_code", event_name="assistant_response", session_id="shared",
            turn_id="turn-one", prompt_event_id="prompt-one", trace_id=trace_one,
            response="turn one latest response", component="repl_main_thread", sequence="2",
        ),
        log_request(
            source="claude_code", event_name="assistant_response", session_id="shared",
            turn_id="turn-one", prompt_event_id="prompt-one", trace_id=trace_one,
            response="subagent must not win", component="repl_subagent", sequence="3",
            is_main_agent=False,
        ),
        log_request(
            source="claude_code", event_name="assistant_response", session_id="shared",
            turn_id="turn-one", prompt_event_id="prompt-one", trace_id=trace_one,
            response="compact must not win", component="compact_thread", sequence="4",
        ),
        log_request(
            source="claude_code", event_name="user_prompt", session_id="shared",
            turn_id="turn-one", prompt_event_id="prompt-one", trace_id=trace_one,
            prompt="first interleaved prompt",
        ),
        log_request(
            source="claude_code", event_name="user_prompt", session_id="shared",
            turn_id="turn-two", trace_id=trace_two,
            prompt="second interleaved prompt",
        ),
    ]
    for payload in events:
        request = parse_message(payload, ExportLogsServiceRequest)
        for event in iter_log_events(request):
            assert correlator.ingest_log(event) == []

    # Roots arrive in the opposite order from the first responses and prompts.
    roots = [
        trace_request(session_id="shared", turn_id="turn-two", trace_id=trace_two, sequence="2"),
        trace_request(session_id="shared", turn_id="turn-one", prompt_event_id="prompt-one", trace_id=trace_one, sequence="1"),
    ]
    emitted = []
    for payload in roots:
        request = parse_message(payload, ExportTraceServiceRequest)
        for span in iter_spans(request):
            emitted.extend(correlator.ingest_span(span))
    assert len(emitted) == 2
    assert {(turn.turn_id, turn.response) for turn in emitted} == {
        ("prompt-one", "turn one latest response"),
        ("turn-two", "turn two response"),
    }
    assert correlator.emitted_count == 2


def test_claude_root_first_flushes_entire_log_batch_and_recovers_prompt_id_without_log_trace_ids() -> None:
    correlator = TurnCorrelator()
    trace_id = "33" * 16
    root_payload = trace_request(
        session_id="root-first", turn_id="turn-recovered", trace_id=trace_id, user_prompt="recover this prompt"
    )
    assert correlator.ingest_span(
        next(iter(iter_spans(parse_message(root_payload, ExportTraceServiceRequest))))
    ) == []

    batch = ExportLogsServiceRequest()
    for payload in (
        log_request(
            source="claude_code", event_name="user_prompt", session_id="root-first",
            turn_id="turn-recovered", prompt_event_id="recovered-prompt", prompt="recover this prompt",
        ),
        log_request(
            source="claude_code", event_name="assistant_response", session_id="root-first",
            turn_id="turn-recovered", prompt_event_id="recovered-prompt", response="first response",
            component="repl_main_thread", event_sequence="1",
        ),
        log_request(
            source="claude_code", event_name="assistant_response", session_id="root-first",
            turn_id="turn-recovered", prompt_event_id="recovered-prompt", response="second response is final",
            component="repl_main_thread", event_sequence="2",
        ),
    ):
        batch.MergeFrom(parse_message(payload, ExportLogsServiceRequest))
    emitted = list(correlator.ingest_logs(iter_log_events(batch)))
    assert len(emitted) == 1
    assert emitted[0].turn_id == "recovered-prompt"
    assert emitted[0].response == "second response is final"

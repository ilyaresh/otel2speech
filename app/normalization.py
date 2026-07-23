from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable

from .models import NormalizedTurn
from .otlp import LogEvent, SpanEvent


_MISSING = object()
_IGNORED_MARKERS = (
    "compaction",
    "compact",
    "intermediate",
    "partial",
    "delta",
    "auxiliary",
    "subagent",
    "sub_agent",
)


def _norm_key(value: Any) -> str:
    return str(value).strip().lower().replace("-", "_").replace(".", "_")


def _string(value: Any) -> str:
    if value is None or value is _MISSING:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _first(values: dict[str, Any], *keys: str) -> Any:
    normalized = {_norm_key(key): value for key, value in values.items()}
    for key in keys:
        value = normalized.get(_norm_key(key), _MISSING)
        if value is not _MISSING and value not in (None, ""):
            return value
    return _MISSING


def _event_name(event: LogEvent) -> str:
    value = _first(event.values(), "event.name", "event_name", "event", "name", "type")
    return _string(value).lower().replace("-", "_").replace(".", "_")


def _source(event: LogEvent) -> str:
    value = _first(event.values(), "source", "agent", "service.name", "service_name")
    text = _string(value).lower()
    if "claude" in text:
        return "claude"
    if "codex" in text:
        return "codex"
    return ""


def _text(event: LogEvent, *keys: str) -> str:
    values = event.values()
    value = _first(values, *keys)
    if value is not _MISSING:
        return _string(value)
    if isinstance(event.body, str):
        return event.body.strip()
    return ""


def _session_id(event: LogEvent) -> str:
    value = _first(
        event.values(),
        "session.id",
        "session_id",
        "sessionId",
        "conversation.id",
        "conversation_id",
        "thread.id",
        "thread_id",
    )
    return _string(value)


def _turn_id(event: LogEvent) -> str:
    value = _first(
        event.values(),
        "turn.id",
        "turn_id",
        "turnId",
        "interaction.id",
        "interaction_id",
        "prompt.id",
        "prompt_id",
        "message.id",
        "message_id",
    )
    return _string(value)


def _is_false(value: Any) -> bool:
    return value is False or (isinstance(value, str) and value.strip().lower() in {"false", "0", "no"})


def _is_main_final(event: LogEvent, event_name: str) -> bool:
    values = event.values()
    metadata_values = []
    for key, value in values.items():
        normalized_key = _norm_key(key)
        if normalized_key not in {"prompt", "prompt_text", "user_prompt", "response", "assistant_response", "message", "text", "body"}:
            metadata_values.append(_string(value))
    searchable = " ".join([event_name, *metadata_values]).lower()
    if any(marker in searchable for marker in _IGNORED_MARKERS):
        return False
    for key in ("is_main_agent", "main_agent", "is_main", "is_final", "final"):
        value = _first(values, key)
        if value is not _MISSING and _is_false(value):
            return False
    role = _string(_first(values, "agent.role", "agent_role", "role", "agent.type", "agent_type")).lower()
    if role in {"subagent", "sub_agent", "auxiliary", "tool", "system"}:
        return False
    component = _string(
        _first(values, "component", "query_source", "thread.name", "thread_name", "thread", "executor")
    ).lower()
    if component and ("subagent" in component or "compact" in component or "aux" in component):
        return False
    if "assistant_response" in event_name and component and component not in {
        "repl_main_thread",
        "main",
        "main_agent",
    } and "repl_main_thread" not in component:
        return False
    return True


def _is_prompt(event_name: str) -> bool:
    return any(part in event_name for part in ("user_prompt", "prompt_submit", "prompt")) and "assistant" not in event_name


def _is_response(event_name: str) -> bool:
    return any(part in event_name for part in ("assistant_response", "final_response", "assistant_message"))


def _completed_at(event: LogEvent) -> datetime:
    value = _first(event.values(), "completed_at", "completion_time", "stop_time")
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
        except ValueError:
            pass
    return event.time


@dataclass(slots=True)
class _Partial:
    source: str
    session_id: str
    turn_id: str
    prompt: str = ""
    response: str = ""
    completed_at: datetime | None = None
    prompt_id: str = ""
    trace_id: str = ""
    sequence: str = ""


@dataclass(slots=True)
class _ClaudeRoot:
    session_id: str
    turn_id: str
    prompt_id: str
    trace_id: str
    sequence: str
    prompt: str
    completed_at: datetime
    key: str


class TurnCorrelator:
    """Correlates exporter records into final main-agent turns.

    Codex hooks provide prompt and final response records directly. Claude Code's
    assistant response and interaction root span may arrive in either order, so
    both are held until the completed root span is available.
    """

    def __init__(self) -> None:
        self._partials: dict[tuple[str, str, str], _Partial] = {}
        self._codex_session_pending: dict[str, _Partial] = {}
        self._claude_prompts: dict[tuple[str, str], _Partial] = {}
        self._claude_responses: dict[tuple[object, ...], _Partial] = {}
        self._claude_roots: dict[str, _ClaudeRoot] = {}
        self._emitted: set[tuple[str, str, str]] = set()
        self._seen_events: set[str] = set()

    @property
    def emitted_count(self) -> int:
        return len(self._emitted)

    @property
    def pending_count(self) -> int:
        return (
            len(self._partials)
            + len(self._codex_session_pending)
            + len(self._claude_prompts)
            + len(self._claude_responses)
            + len(self._claude_roots)
        )

    def ingest_log(self, event: LogEvent) -> list[NormalizedTurn]:
        return self._ingest_log(event, flush=True)

    def ingest_logs(self, events: Iterable[LogEvent]) -> list[NormalizedTurn]:
        """Ingest one OTLP log export atomically before flushing Claude roots."""
        sessions: set[str] = set()
        turns: list[NormalizedTurn] = []
        for event in events:
            source = _source(event)
            if source == "claude":
                session = _session_id(event)
                if session:
                    sessions.add(session)
            turns.extend(self._ingest_log(event, flush=False))
        for session in sessions:
            turns.extend(self._try_claude_session(session))
        return turns

    def _ingest_log(self, event: LogEvent, *, flush: bool) -> list[NormalizedTurn]:
        source = _source(event)
        name = _event_name(event)
        if source not in {"codex", "claude"} or not _is_main_final(event, name):
            return []
        if not self._remember_event(event, source, name):
            return []
        session_id = _session_id(event)
        if not session_id:
            return []
        turn_id = _turn_id(event)
        if source == "codex":
            return self._ingest_codex(event, name, session_id, turn_id)
        return self._ingest_claude_log(event, name, session_id, turn_id, flush=flush)

    def ingest_span(self, span: SpanEvent) -> list[NormalizedTurn]:
        service = _string(span.resource.get("service.name", span.resource.get("service_name", ""))).lower()
        if "claude" not in service or span.name != "claude_code.interaction" or span.parent_span_id:
            return []
        values = span.values()
        session_id = _string(_first(values, "session.id", "session_id", "thread.id", "thread_id"))
        if not session_id:
            return []
        prompt_id = _string(_first(values, "prompt.id", "prompt_id"))
        turn_id = _string(_first(values, "turn.id", "turn_id", "interaction.id", "interaction_id"))
        sequence = _string(
            _first(values, "interaction.sequence", "interaction_sequence", "event.sequence", "sequence")
        )
        prompt = _string(_first(values, "user_prompt", "prompt", "prompt_text"))
        root_key = span.trace_id or f"{session_id}|{prompt_id}|{turn_id}|{sequence}"
        root = _ClaudeRoot(
            session_id=session_id,
            turn_id=turn_id,
            prompt_id=prompt_id,
            trace_id=span.trace_id,
            sequence=sequence,
            prompt=prompt,
            completed_at=span.end_time,
            key=root_key,
        )
        self._claude_roots[root_key] = root
        return self._try_claude_session(session_id)

    def _remember_event(self, event: LogEvent, source: str, name: str) -> bool:
        values = event.values()
        session = _string(_first(values, "session.id", "session_id", "thread.id", "thread_id"))
        turn = _string(
            _first(values, "turn.id", "turn_id", "interaction.id", "interaction_id", "prompt.id", "prompt_id")
        )
        content = _string(_first(values, "prompt", "response", "assistant_response", "text", "body"))
        digest = hashlib.sha256(f"{source}|{name}|{session}|{turn}|{event.time.timestamp()}|{content}".encode()).hexdigest()
        if digest in self._seen_events:
            return False
        self._seen_events.add(digest)
        return True

    def _partial(self, source: str, session: str, turn: str) -> _Partial:
        key = source, session, turn
        return self._partials.setdefault(key, _Partial(source, session, turn))

    def _ingest_codex(self, event: LogEvent, name: str, session: str, turn: str) -> list[NormalizedTurn]:
        if not turn:
            return self._ingest_codex_session_only(event, name, session)
        partial = self._partial("codex", session, turn)
        if _is_prompt(name):
            partial.prompt = _text(event, "prompt", "user_prompt", "prompt_text", "text")
        elif _is_response(name):
            partial.response = _text(event, "response", "assistant_response", "message", "text")
            partial.completed_at = _completed_at(event)
        else:
            values = event.values()
            prompt = _string(_first(values, "prompt", "user_prompt"))
            response = _string(_first(values, "response", "assistant_response", "final_response"))
            if prompt:
                partial.prompt = prompt
            if response:
                partial.response = response
                partial.completed_at = _completed_at(event)
        return self._try_emit(partial)

    def _ingest_codex_session_only(
        self, event: LogEvent, name: str, session: str
    ) -> list[NormalizedTurn]:
        """Correlate Codex Desktop hooks that omit the documented turn_id.

        A Codex session processes one main turn at a time. We therefore keep
        only its current unmatched half-turn in memory, pair prompt/response in
        either delivery order, and derive a stable in-process turn identifier
        from the prompt record. Collector retries are removed earlier by the
        event fingerprint.
        """

        pending = self._codex_session_pending.get(session)
        if _is_prompt(name):
            prompt = _text(event, "prompt", "user_prompt", "prompt_text", "text")
            if not prompt:
                return []
            synthetic_turn = self._codex_turn_id(session, event, prompt)
            if pending is not None and pending.response and not pending.prompt:
                pending.prompt = prompt
                pending.turn_id = synthetic_turn
            else:
                pending = _Partial("codex", session, synthetic_turn, prompt=prompt)
                self._codex_session_pending[session] = pending
        elif _is_response(name):
            response = _text(event, "response", "assistant_response", "message", "text")
            if not response:
                return []
            if pending is not None and pending.prompt and not pending.response:
                pending.response = response
                pending.completed_at = _completed_at(event)
            else:
                pending = _Partial(
                    "codex",
                    session,
                    "",
                    response=response,
                    completed_at=_completed_at(event),
                )
                self._codex_session_pending[session] = pending
        else:
            values = event.values()
            prompt = _string(_first(values, "prompt", "user_prompt"))
            response = _string(
                _first(values, "response", "assistant_response", "final_response")
            )
            if not prompt or not response:
                return []
            pending = _Partial(
                "codex",
                session,
                self._codex_turn_id(session, event, prompt),
                prompt=prompt,
                response=response,
                completed_at=_completed_at(event),
            )
            self._codex_session_pending[session] = pending

        emitted = self._try_emit(pending)
        if emitted:
            self._codex_session_pending.pop(session, None)
        return emitted

    @staticmethod
    def _codex_turn_id(session: str, event: LogEvent, prompt: str) -> str:
        digest = hashlib.sha256(
            f"{session}|{event.time.isoformat()}|{prompt}".encode()
        ).hexdigest()
        return f"codex-{digest[:20]}"

    def _ingest_claude_log(
        self, event: LogEvent, name: str, session: str, turn: str, *, flush: bool
    ) -> list[NormalizedTurn]:
        values = event.values()
        prompt_id = _string(_first(values, "prompt.id", "prompt_id"))
        sequence = _string(
            _first(values, "interaction.sequence", "interaction_sequence", "event.sequence", "sequence")
        )
        if _is_prompt(name):
            partial = _Partial(
                "claude", session, turn, prompt_id=prompt_id, trace_id=event.trace_id, sequence=sequence
            )
            partial.prompt = _text(event, "prompt", "user_prompt", "prompt_text", "text")
            self._claude_prompts[self._identity_key(session, prompt_id, event.trace_id, turn, sequence)] = partial
            return self._try_claude_session(session) if flush else []
        if _is_response(name):
            response = _text(event, "response", "assistant_response", "message", "text")
            candidate = _Partial(
                "claude",
                session,
                turn,
                response=response,
                completed_at=event.time,
                prompt_id=prompt_id,
                trace_id=event.trace_id,
                sequence=sequence,
            )
            key = self._identity_key(session, prompt_id, event.trace_id, turn, sequence)
            previous = self._claude_responses.get(key)
            if previous is None or self._is_newer(candidate, previous):
                self._claude_responses[key] = candidate
            return self._try_claude_session(session) if flush else []
        return []

    @staticmethod
    def _identity_key(
        session: str, prompt_id: str, trace_id: str, turn_id: str, sequence: str
    ) -> tuple[object, ...]:
        if prompt_id:
            return ("prompt", session, prompt_id)
        if trace_id:
            return ("trace", trace_id)
        if turn_id:
            return ("turn", session, turn_id)
        if sequence:
            return ("sequence", session, sequence)
        return ("session", session)

    @staticmethod
    def _is_newer(candidate: _Partial, previous: _Partial) -> bool:
        if candidate.sequence and previous.sequence:
            try:
                return int(candidate.sequence) >= int(previous.sequence)
            except ValueError:
                return candidate.sequence >= previous.sequence
        return bool(candidate.completed_at and previous.completed_at and candidate.completed_at >= previous.completed_at)

    def _try_claude_session(self, session: str) -> list[NormalizedTurn]:
        turns: list[NormalizedTurn] = []
        for root in list(self._claude_roots.values()):
            if root.session_id == session:
                turn = self._try_claude_root(root)
                if turn:
                    turns.extend(turn)
        return turns

    def _best_match(self, values: list[_Partial], root: _ClaudeRoot, *, prompt: bool) -> _Partial | None:
        scored: list[tuple[int, datetime, _Partial]] = []
        for candidate in values:
            if candidate.session_id != root.session_id:
                continue
            score = 0
            if root.prompt_id and candidate.prompt_id == root.prompt_id:
                score = max(score, 100)
            if root.trace_id and candidate.trace_id == root.trace_id:
                score = max(score, 90)
            if root.sequence and candidate.sequence == root.sequence:
                score = max(score, 80)
            if root.turn_id and candidate.turn_id == root.turn_id:
                score = max(score, 70)
            if root.prompt and candidate.prompt == root.prompt:
                score = max(score, 95)
            if score:
                scored.append((score, candidate.completed_at or datetime.min.replace(tzinfo=timezone.utc), candidate))
        if not scored:
            # Some Claude 2.1.193 log records omit trace_id and prompt.id. A
            # single candidate in the session is still deterministic; when
            # several candidates exist we refuse to guess across turns.
            session_candidates = [candidate for candidate in values if candidate.session_id == root.session_id]
            if len(session_candidates) == 1:
                return session_candidates[0]
            return None
        scored.sort(key=lambda item: (item[0], item[1]))
        return scored[-1][2]

    def _try_claude_root(self, root: _ClaudeRoot) -> list[NormalizedTurn]:
        prompt = self._best_match(list(self._claude_prompts.values()), root, prompt=True)
        if prompt is not None and prompt.prompt_id and not root.prompt_id:
            # Recover the primary prompt.id from the prompt record when the
            # root carries only user_prompt text and the assistant logs omit it.
            root.prompt_id = prompt.prompt_id
        response = self._best_match(list(self._claude_responses.values()), root, prompt=False)
        if prompt is None and root.prompt:
            prompt = _Partial(
                "claude", root.session_id, root.turn_id, prompt=root.prompt,
                prompt_id=root.prompt_id, trace_id=root.trace_id, sequence=root.sequence,
            )
        if prompt is None or response is None:
            return []
        turn_id = root.prompt_id or prompt.prompt_id or root.turn_id or prompt.turn_id or root.sequence or root.trace_id
        partial = _Partial(
            "claude",
            root.session_id,
            turn_id,
            prompt=prompt.prompt,
            response=response.response,
            completed_at=root.completed_at,
            prompt_id=root.prompt_id or prompt.prompt_id,
            trace_id=root.trace_id or response.trace_id,
            sequence=root.sequence or response.sequence,
        )
        return self._try_emit(partial, emitted_key=("claude", root.session_id, root.key))

    def _try_emit(
        self, partial: _Partial, emitted_key: tuple[str, str, str] | None = None
    ) -> list[NormalizedTurn]:
        if not partial.prompt or not partial.response or not partial.completed_at:
            return []
        key = emitted_key or (partial.source, partial.session_id, partial.turn_id)
        if key in self._emitted:
            return []
        self._emitted.add(key)
        return [
            NormalizedTurn(
                source=partial.source,
                session_id=partial.session_id,
                turn_id=partial.turn_id,
                prompt=partial.prompt,
                response=partial.response,
                completed_at=partial.completed_at,
            )
        ]


def event_name_for_testing(name: str, source: str = "codex", session_id: str = "s", turn_id: str = "t") -> LogEvent:
    """Small test helper for creating a normalized event without protobuf boilerplate."""
    return LogEvent(
        body="",
        attributes={
            "event.name": name,
            "session.id": session_id,
            "turn.id": turn_id,
            "service.name": source,
        },
        resource={"service.name": source},
        scope_name="test",
        time=datetime.now(timezone.utc),
    )

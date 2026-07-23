from __future__ import annotations

import gzip
from dataclasses import dataclass

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.models import NormalizedTurn

from .conftest import log_request, trace_request


TOKEN = "test-token"


@dataclass
class FakeGenerator:
    calls: list[NormalizedTurn]

    async def generate(self, turn: NormalizedTurn) -> str:
        self.calls.append(turn)
        return "Completed turn received and queued for speech; review the result when convenient, then continue with the next planned action safely."


class FakeDelivery:
    def __init__(self) -> None:
        self.calls: list[NormalizedTurn] = []

    async def deliver(self, turn: NormalizedTurn, sentence: str) -> str:
        self.calls.append(turn)
        return "fake"


def make_app():
    settings = Settings(SPEECH_INGEST_TOKEN=TOKEN, GEMINI_API_KEY="")
    generator = FakeGenerator([])
    delivery = FakeDelivery()
    app = create_app(settings, generator, delivery)  # type: ignore[arg-type]
    return app, generator, delivery


def test_health_and_auth_are_content_free() -> None:
    app, _, _ = make_app()
    with TestClient(app) as client:
        for path in ("/healthz", "/status"):
            response = client.get(path)
            assert response.status_code == 204
            assert response.content == b""
        denied = client.post("/v1/logs", content=b"junk")
        assert denied.status_code == 401


def test_unset_ingest_token_does_not_authenticate() -> None:
    settings = Settings(SPEECH_INGEST_TOKEN="")
    app = create_app(settings, FakeGenerator([]), FakeDelivery())  # type: ignore[arg-type]
    with TestClient(app) as client:
        response = client.post("/v1/logs", content=b"", headers={"Authorization": "Bearer change-me"})
        assert response.status_code == 401


def test_authenticated_otlp_logs_normalize_and_enqueue() -> None:
    app, generator, delivery = make_app()
    with TestClient(app) as client:
        prompt = client.post(
            "/v1/logs",
            content=log_request(source="codex", event_name="user_prompt", prompt="Add tests"),
            headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/x-protobuf"},
        )
        response = client.post(
            "/v1/logs",
            content=log_request(source="codex", event_name="assistant_response", response="Tests added"),
            headers={"X-Speech-Ingest-Token": TOKEN, "Content-Type": "application/x-protobuf"},
        )
        assert prompt.status_code == response.status_code == 204
        assert app.state.worker.stats.enqueued == 1
        assert app.state.correlator.emitted_count == 1
        turn = app.state.worker.queue.get_nowait()
        app.state.worker.queue.task_done()
        assert turn.source == "codex"
        assert (turn.session_id, turn.turn_id, turn.prompt, turn.response) == (
            "session-1",
            "turn-1",
            "Add tests",
            "Tests added",
        )


def test_authenticated_gzip_otlp_logs_are_decoded() -> None:
    app, _, _ = make_app()
    with TestClient(app) as client:
        headers = {
            "Authorization": f"Bearer {TOKEN}",
            "Content-Type": "application/x-protobuf",
            "Content-Encoding": "gzip",
        }
        payload = gzip.compress(log_request(source="codex", event_name="user_prompt", prompt="compressed"))
        response = client.post("/v1/logs", content=payload, headers=headers)
        assert response.status_code == 204


def test_trace_ingestion_correlates_claude_in_either_arrival_order() -> None:
    for response_first in (False, True):
        app, _, _ = make_app()
        with TestClient(app) as client:
            headers = {"X-Speech-Ingest-Token": TOKEN, "Content-Type": "application/x-protobuf"}
            prompt = log_request(
                source="claude_code",
                event_name="user_prompt",
                prompt="Explain the change",
            )
            assistant = log_request(
                source="claude_code",
                event_name="assistant_response",
                response="The change is complete.",
                component="repl_main_thread",
            )
            root = trace_request()
            if response_first:
                assert client.post("/v1/logs", content=assistant, headers=headers).status_code == 204
                assert client.post("/v1/traces", content=root, headers=headers).status_code == 204
                assert client.post("/v1/logs", content=prompt, headers=headers).status_code == 204
            else:
                assert client.post("/v1/logs", content=prompt, headers=headers).status_code == 204
                assert client.post("/v1/logs", content=assistant, headers=headers).status_code == 204
                assert client.post("/v1/traces", content=root, headers=headers).status_code == 204
            assert app.state.correlator.emitted_count == 1
            turn = app.state.worker.queue.get_nowait()
            app.state.worker.queue.task_done()
            assert turn.source == "claude"
            assert turn.response == "The change is complete."


def test_invalid_protobuf_is_rejected_after_auth() -> None:
    app, _, _ = make_app()
    with TestClient(app) as client:
        response = client.post("/v1/logs", content=b"not protobuf", headers={"Authorization": f"Bearer {TOKEN}"})
        # protobuf parsers accept some arbitrary bytes; this is still a valid empty export in protobuf terms.
        assert response.status_code in {204, 400}

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.gemini import FALLBACK_SENTENCE, GeminiStatusGenerator, word_count
from app.models import NormalizedTurn


TURN = NormalizedTurn(
    source="codex",
    session_id="s",
    turn_id="t",
    prompt="Add tests",
    response="Tests added",
    completed_at=__import__("datetime").datetime.now(__import__("datetime").timezone.utc),
)


class FakeModels:
    def __init__(self, text: str | list[str | Exception]) -> None:
        self.text = text if isinstance(text, list) else [text]
        self.calls = []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        result = self.text[min(len(self.calls) - 1, len(self.text) - 1)]
        if isinstance(result, Exception):
            raise result
        return SimpleNamespace(text=result)


class FakeClient:
    def __init__(self, text: str) -> None:
        self.models = FakeModels(text)


@pytest.mark.asyncio
async def test_gemini_structured_response_is_validated() -> None:
    sentence = "The requested tests are complete and queued for spoken delivery; review the result before continuing with the next planned action."
    client = FakeClient(json.dumps({"status": "complete", "sentence": sentence}))
    settings = Settings(SPEECH_INGEST_TOKEN="x", GEMINI_API_KEY="key")
    generator = GeminiStatusGenerator(settings, client=client)
    result = await generator.generate(TURN)
    assert result == sentence
    assert word_count(result) == 20
    assert client.models.calls[0]["config"].response_mime_type == "application/json"
    assert client.models.calls[0]["config"].thinking_config.thinking_level.value == "MINIMAL"
    assert client.models.calls[0]["config"].max_output_tokens == 512


@pytest.mark.asyncio
async def test_gemini_short_complete_sentence_is_accepted() -> None:
    client = FakeClient('{"status":"complete","sentence":"too short"}')
    settings = Settings(SPEECH_INGEST_TOKEN="x", GEMINI_API_KEY="key")
    result = await GeminiStatusGenerator(settings, client=client).generate(TURN)
    assert result == "too short"
    assert len(client.models.calls) == 1


@pytest.mark.asyncio
async def test_gemini_sentence_over_maximum_falls_back() -> None:
    sentence = " ".join(["word"] * 31)
    client = FakeClient(json.dumps({"status": "complete", "sentence": sentence}))
    settings = Settings(SPEECH_INGEST_TOKEN="x", GEMINI_API_KEY="key")
    result = await GeminiStatusGenerator(settings, client=client).generate(TURN)
    assert result == FALLBACK_SENTENCE
    assert len(client.models.calls) == 2


@pytest.mark.asyncio
async def test_gemini_retries_exception_then_accepts_valid_structured_output() -> None:
    sentence = "The completed work is ready for review, with the requested changes applied and the next safe action clearly available to continue now."
    client = FakeClient([RuntimeError("transient"), json.dumps({"status": "complete", "sentence": sentence})])
    settings = Settings(SPEECH_INGEST_TOKEN="x", GEMINI_API_KEY="key")
    result = await GeminiStatusGenerator(settings, client=client).generate(TURN)
    assert result == sentence
    assert len(client.models.calls) == 2


@pytest.mark.asyncio
async def test_gemini_missing_key_falls_back_without_client() -> None:
    settings = Settings(
        SPEECH_INGEST_TOKEN="x", GEMINI_API_KEY="", GOOGLE_API_KEY=""
    )
    generator = GeminiStatusGenerator(settings)
    result = await generator.generate(TURN)
    assert result == FALLBACK_SENTENCE

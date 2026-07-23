from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from app.audio import AfplayPlayer, CartesiaTTS, SpeechDelivery, resolve_cartesia_key
from app.config import Settings
from app.gemini import FALLBACK_SENTENCE, GeminiStatusGenerator
from app.models import NormalizedTurn
from app.worker import SpeechWorker


def turn(source: str, number: int) -> NormalizedTurn:
    return NormalizedTurn(source, "s", str(number), "prompt", "response", datetime.now(timezone.utc))


class FakeTTS:
    def __init__(self, audio: bytes = b"wav") -> None:
        self.audio = audio
        self.calls = []

    async def synthesize(self, text: str, voice_id: str) -> bytes:
        self.calls.append((text, voice_id))
        return self.audio


class FakePlayer:
    def __init__(self, fail_afplay: bool = False) -> None:
        self.fail_afplay = fail_afplay
        self.afplay_paths: list[Path] = []

    async def afplay(self, path: Path) -> None:
        self.afplay_paths.append(path)
        assert path.exists()
        if self.fail_afplay:
            raise RuntimeError("afplay unavailable")


@pytest.mark.asyncio
async def test_cartesia_request_shape() -> None:
    settings = Settings(SPEECH_INGEST_TOKEN="x", CARTESIA_API_KEY="cartesia")
    request = httpx.Request("POST", settings.cartesia_tts_url)
    response = httpx.Response(200, content=b"wav", request=request)
    seen = {}

    async def handler(req: httpx.Request) -> httpx.Response:
        seen.update({"headers": req.headers, "json": req.content})
        return response

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        audio = await CartesiaTTS(settings, client).synthesize("hello", "voice")
    assert audio == b"wav"
    assert seen["headers"]["authorization"] == "Bearer cartesia"
    assert seen["headers"]["cartesia-version"] == "2026-03-01"
    assert b'"model_id":"sonic-3.5"' in seen["json"]
    assert b'"voice":{"mode":"id","id":"voice"}' in seen["json"]
    assert b'"generation_config":{"speed":1.3}' in seen["json"]


@pytest.mark.asyncio
async def test_cartesia_key_reads_auth_api_key_without_exposing_it(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("[auth]\napi_key = \"config-secret\"\n[cli]\nprofile = \"default\"\n")
    settings = Settings(SPEECH_INGEST_TOKEN="x", CARTESIA_API_KEY="", CARTESIA_CONFIG_PATH=config)
    assert resolve_cartesia_key(settings) == "config-secret"


@pytest.mark.asyncio
async def test_cartesia_missing_key_propagates(tmp_path: Path) -> None:
    settings = Settings(
        SPEECH_INGEST_TOKEN="x",
        CARTESIA_API_KEY="",
        CARTESIA_CONFIG_PATH=tmp_path / "missing.toml",
    )
    with pytest.raises(RuntimeError, match="Cartesia API key unavailable"):
        await CartesiaTTS(settings).synthesize("hello", "voice")


@pytest.mark.asyncio
async def test_cartesia_empty_audio_propagates() -> None:
    settings = Settings(SPEECH_INGEST_TOKEN="x", CARTESIA_API_KEY="cartesia")

    async def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"", request=req)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RuntimeError, match="empty audio"):
            await CartesiaTTS(settings, client).synthesize("hello", "voice")


@pytest.mark.asyncio
async def test_cartesia_playback_cleans_temp_and_uses_distinct_voice() -> None:
    settings = Settings(SPEECH_INGEST_TOKEN="x")
    tts = FakeTTS()
    player = FakePlayer()

    backend = await SpeechDelivery(settings, tts=tts, player=player).deliver(
        turn("claude", 1), "A spoken status sentence."
    )

    assert backend == "cartesia"
    assert player.afplay_paths and not player.afplay_paths[0].exists()
    assert tts.calls[0][1] == "ab7c61f5-3daa-47dd-a23b-4ac0aac5f5c3"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "voice_id"),
    [
        ("codex", "a0e99841-438c-4a64-b679-ae501e7d6091"),
        ("claude", "ab7c61f5-3daa-47dd-a23b-4ac0aac5f5c3"),
    ],
)
async def test_gemini_fallback_text_flows_through_cartesia_voice(
    source: str, voice_id: str
) -> None:
    settings = Settings(
        SPEECH_INGEST_TOKEN="x",
        GEMINI_API_KEY="",
        GOOGLE_API_KEY="",
    )
    sentence = await GeminiStatusGenerator(settings).generate(turn(source, 1))
    tts = FakeTTS()
    player = FakePlayer()

    backend = await SpeechDelivery(settings, tts=tts, player=player).deliver(
        turn(source, 1), sentence
    )

    assert sentence == FALLBACK_SENTENCE
    assert backend == "cartesia"
    assert tts.calls == [(FALLBACK_SENTENCE, voice_id)]
    assert player.afplay_paths and not player.afplay_paths[0].exists()


@pytest.mark.asyncio
async def test_afplay_player_invokes_afplay_only(tmp_path: Path) -> None:
    path = tmp_path / "audio.wav"
    path.write_bytes(b"wav")
    commands: list[list[str]] = []
    player = AfplayPlayer()
    player._run = commands.append  # type: ignore[method-assign]

    await player.afplay(path)

    assert commands == [["afplay", str(path)]]


@pytest.mark.asyncio
async def test_cartesia_synthesis_failure_propagates_without_playback() -> None:
    class FailingTTS(FakeTTS):
        async def synthesize(self, text: str, voice_id: str) -> bytes:
            self.calls.append((text, voice_id))
            raise RuntimeError("Cartesia unavailable")

    settings = Settings(SPEECH_INGEST_TOKEN="x")
    player = FakePlayer()

    with pytest.raises(RuntimeError, match="Cartesia unavailable"):
        await SpeechDelivery(settings, tts=FailingTTS(), player=player).deliver(
            turn("claude", 1), "sentence"
        )

    assert player.afplay_paths == []


@pytest.mark.asyncio
async def test_afplay_failure_propagates_and_cleans_temp() -> None:
    settings = Settings(SPEECH_INGEST_TOKEN="x")
    player = FakePlayer(fail_afplay=True)

    with pytest.raises(RuntimeError, match="afplay unavailable"):
        await SpeechDelivery(settings, tts=FakeTTS(), player=player).deliver(
            turn("claude", 1), "sentence"
        )

    assert player.afplay_paths and not player.afplay_paths[0].exists()


@pytest.mark.asyncio
async def test_worker_fifo_survives_generator_failure() -> None:
    class Generator:
        def __init__(self) -> None:
            self.calls = []

        async def generate(self, item):
            self.calls.append(item.turn_id)
            if item.turn_id == "1":
                raise RuntimeError("one bad item")
            return "sentence"

    class Delivery:
        def __init__(self) -> None:
            self.calls = []

        async def deliver(self, item, sentence):
            self.calls.append(item.turn_id)
            return "fake"

    generator, delivery = Generator(), Delivery()
    worker = SpeechWorker(generator, delivery)  # type: ignore[arg-type]
    await worker.start()
    worker.enqueue(turn("codex", 1))
    worker.enqueue(turn("codex", 2))
    await asyncio.wait_for(worker.drain(), 1)
    await worker.stop()

    assert generator.calls == ["1", "2"]
    assert delivery.calls == ["2"]
    assert worker.stats.failed == 1
    assert worker.stats.completed == 1


@pytest.mark.asyncio
async def test_worker_fifo_continues_after_delivery_failure() -> None:
    class Generator:
        async def generate(self, item):
            return "sentence"

    class Delivery:
        def __init__(self) -> None:
            self.calls = []

        async def deliver(self, item, sentence):
            self.calls.append(item.turn_id)
            if item.turn_id == "1":
                raise RuntimeError("afplay unavailable")
            return "cartesia"

    delivery = Delivery()
    worker = SpeechWorker(Generator(), delivery)  # type: ignore[arg-type]
    await worker.start()
    worker.enqueue(turn("codex", 1))
    worker.enqueue(turn("claude", 2))
    await asyncio.wait_for(worker.drain(), 1)
    await worker.stop()

    assert delivery.calls == ["1", "2"]
    assert worker.stats.failed == 1
    assert worker.stats.completed == 1


@pytest.mark.asyncio
async def test_worker_fifo_continues_after_cartesia_synthesis_failure() -> None:
    class FirstSynthesisFails(FakeTTS):
        async def synthesize(self, text: str, voice_id: str) -> bytes:
            self.calls.append((text, voice_id))
            if len(self.calls) == 1:
                raise RuntimeError("Cartesia unavailable")
            return self.audio

    class Generator:
        async def generate(self, item):
            return "sentence"

    tts = FirstSynthesisFails()
    player = FakePlayer()
    settings = Settings(SPEECH_INGEST_TOKEN="x")
    worker = SpeechWorker(Generator(), SpeechDelivery(settings, tts, player))
    await worker.start()
    worker.enqueue(turn("codex", 1))
    worker.enqueue(turn("claude", 2))
    await asyncio.wait_for(worker.drain(), 1)
    await worker.stop()

    assert len(tts.calls) == 2
    assert worker.stats.failed == 1
    assert worker.stats.completed == 1
    assert len(player.afplay_paths) == 1


@pytest.mark.asyncio
async def test_worker_fifo_continues_after_afplay_failure() -> None:
    class FirstPlaybackFails(FakePlayer):
        async def afplay(self, path: Path) -> None:
            self.afplay_paths.append(path)
            assert path.exists()
            if len(self.afplay_paths) == 1:
                raise RuntimeError("afplay unavailable")

    class Generator:
        async def generate(self, item):
            return "sentence"

    player = FirstPlaybackFails()
    settings = Settings(SPEECH_INGEST_TOKEN="x")
    worker = SpeechWorker(Generator(), SpeechDelivery(settings, FakeTTS(), player))
    await worker.start()
    worker.enqueue(turn("codex", 1))
    worker.enqueue(turn("claude", 2))
    await asyncio.wait_for(worker.drain(), 1)
    await worker.stop()

    assert worker.stats.failed == 1
    assert worker.stats.completed == 1
    assert len(player.afplay_paths) == 2
    assert all(not path.exists() for path in player.afplay_paths)

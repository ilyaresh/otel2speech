from __future__ import annotations

import asyncio
import logging
import subprocess
import tempfile
import tomllib
from pathlib import Path

import httpx

from .config import Settings
from .models import NormalizedTurn

logger = logging.getLogger(__name__)


def resolve_cartesia_key(settings: Settings) -> str | None:
    if settings.cartesia_api_key and settings.cartesia_api_key.get_secret_value().strip():
        return settings.cartesia_api_key.get_secret_value().strip()
    path = settings.expanded_cartesia_config_path
    try:
        data = tomllib.loads(path.read_text())
    except (OSError, ValueError):
        return None
    candidates = [
        data.get("auth", {}) if isinstance(data, dict) else {},
        data,
        data.get("cartesia", {}) if isinstance(data, dict) else {},
    ]
    for mapping in candidates:
        if not isinstance(mapping, dict):
            continue
        for key in ("api_key", "apiKey", "cartesia_api_key", "token"):
            value = mapping.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


class CartesiaTTS:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._client = client

    async def synthesize(self, text: str, voice_id: str) -> bytes:
        api_key = resolve_cartesia_key(self.settings)
        if not api_key:
            raise RuntimeError("Cartesia API key unavailable")
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Cartesia-Version": self.settings.cartesia_version,
            "Content-Type": "application/json",
        }
        payload = {
            "model_id": self.settings.cartesia_model,
            "transcript": text,
            "voice": {"mode": "id", "id": voice_id},
            "generation_config": {"speed": self.settings.speech_rate},
            "output_format": {
                "container": self.settings.cartesia_container,
                "encoding": "pcm_s16le",
                "sample_rate": self.settings.cartesia_sample_rate,
            },
        }
        owns_client = self._client is None
        client = self._client or httpx.AsyncClient(timeout=self.settings.cartesia_timeout_seconds)
        try:
            response = await client.post(self.settings.cartesia_tts_url, headers=headers, json=payload)
            response.raise_for_status()
            if not response.content:
                raise RuntimeError("Cartesia returned empty audio")
            return response.content
        finally:
            if owns_client:
                await client.aclose()


class AfplayPlayer:
    async def afplay(self, path: Path) -> None:
        await asyncio.to_thread(self._run, ["afplay", str(path)])

    @staticmethod
    def _run(command: list[str]) -> None:
        subprocess.run(command, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class SpeechDelivery:
    def __init__(
        self,
        settings: Settings,
        tts: CartesiaTTS | None = None,
        player: AfplayPlayer | None = None,
    ) -> None:
        self.settings = settings
        self.tts = tts or CartesiaTTS(settings)
        self.player = player or AfplayPlayer()

    async def deliver(self, turn: NormalizedTurn, sentence: str) -> str:
        if self.settings.dry_run:
            logger.info("speech dry-run source=%s", turn.source)
            return "dry-run"

        voice_id = self._voice_for(turn.source)
        try:
            audio = await self.tts.synthesize(sentence, voice_id)
        except Exception:
            logger.warning("cartesia synthesis failed source=%s", turn.source)
            raise

        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                suffix=f".{self.settings.cartesia_container}", delete=False
            ) as file:
                temporary_path = Path(file.name)
                file.write(audio)
            try:
                await self.player.afplay(temporary_path)
            except Exception:
                logger.warning("afplay playback failed source=%s", turn.source)
                raise
            return "cartesia"
        finally:
            if temporary_path is not None:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    logger.warning("temporary audio cleanup failed source=%s", turn.source)

    def _voice_for(self, source: str) -> str:
        if source == "claude":
            return self.settings.claude_cartesia_voice_id
        return self.settings.codex_cartesia_voice_id

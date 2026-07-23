from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from .config import Settings
from .models import NormalizedTurn

logger = logging.getLogger(__name__)


class StatusResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: str
    sentence: str

    @field_validator("status", "sentence")
    @classmethod
    def non_empty(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("field must not be empty")
        return value


def word_count(text: str) -> int:
    return len(re.findall(r"\b[\w’'-]+\b", text, flags=re.UNICODE))


FALLBACK_SENTENCE = (
    "Completed turn received and queued for speech; review the result when convenient, then continue with the next planned action safely."
)


class StatusGenerator:
    async def generate(self, turn: NormalizedTurn) -> str:
        raise NotImplementedError


@dataclass(slots=True)
class GeminiStatusGenerator(StatusGenerator):
    settings: Settings
    client: object | None = None

    def _get_client(self) -> object | None:
        if self.client is not None:
            return self.client
        api_key = self.settings.effective_gemini_api_key
        if not api_key:
            return None
        try:
            from google import genai

            self.client = genai.Client(api_key=api_key)
        except Exception:
            logger.warning("gemini client initialization failed; using fallback")
            return None
        return self.client

    async def generate(self, turn: NormalizedTurn) -> str:
        client = self._get_client()
        if client is None:
            return FALLBACK_SENTENCE
        for attempt in range(2):
            try:
                response = await asyncio.wait_for(
                    asyncio.to_thread(self._generate_sync, client, turn),
                    timeout=self.settings.gemini_timeout_seconds,
                )
                result = self._validate(response)
                if result is None:
                    raise ValueError("invalid structured response")
                return result.sentence
            except Exception:
                if attempt == 0:
                    logger.warning("gemini generation retry source=%s", turn.source)
                else:
                    logger.warning(
                        "gemini generation failed; using fallback sentence source=%s",
                        turn.source,
                    )
        return FALLBACK_SENTENCE

    def _generate_sync(self, client: object, turn: NormalizedTurn) -> str:
        from google.genai import types

        prompt = (
            "Summarize the completed coding-agent turn for text-to-speech. "
            f"Return JSON with status and sentence. Aim for {self.settings.gemini_min_words}-"
            f"{self.settings.gemini_max_words} words; a shorter complete sentence is acceptable. "
            "Use plain spoken language, no markdown, and never quote the prompt or response.\n"
            f"Status: infer a concise status from the turn.\nPrompt: {turn.prompt}\nResponse: {turn.response}"
        )
        result = client.models.generate_content(
            model=self.settings.gemini_model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=StatusResponse,
                thinking_config=types.ThinkingConfig(
                    thinking_level=self.settings.gemini_thinking_level
                ),
                max_output_tokens=self.settings.gemini_max_output_tokens,
            ),
        )
        return result.text or ""

    def _validate(self, raw: str) -> StatusResponse | None:
        try:
            parsed = StatusResponse.model_validate_json(raw)
        except (ValidationError, ValueError, TypeError, json.JSONDecodeError):
            return None
        count = word_count(parsed.sentence)
        if count < 1 or count > self.settings.gemini_max_words:
            return None
        return parsed

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Environment-backed runtime settings.

    Secrets are represented by SecretStr and are never included in repr/log output.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    host: str = Field("0.0.0.0", validation_alias="SPEECH_HOST")
    port: int = Field(17860, validation_alias="SPEECH_PORT")
    speech_ingest_token: SecretStr = Field(
        SecretStr(""), validation_alias="SPEECH_INGEST_TOKEN"
    )
    log_level: str = Field("INFO", validation_alias="SPEECH_LOG_LEVEL")
    dry_run: bool = Field(False, validation_alias="SPEECH_DRY_RUN")
    speech_rate: float = Field(1.3, validation_alias="SPEECH_RATE")

    gemini_api_key: SecretStr | None = Field(None, validation_alias="GEMINI_API_KEY")
    google_api_key: SecretStr | None = Field(None, validation_alias="GOOGLE_API_KEY")
    gemini_model: str = Field("gemini-3.5-flash", validation_alias="GEMINI_MODEL")
    gemini_timeout_seconds: float = Field(20.0, validation_alias="GEMINI_TIMEOUT_SECONDS")
    gemini_min_words: int = Field(20, validation_alias="GEMINI_MIN_WORDS")
    gemini_max_words: int = Field(30, validation_alias="GEMINI_MAX_WORDS")
    gemini_max_output_tokens: int = Field(
        512, validation_alias="GEMINI_MAX_OUTPUT_TOKENS"
    )
    gemini_thinking_level: str = Field(
        "minimal", validation_alias="GEMINI_THINKING_LEVEL"
    )

    cartesia_api_key: SecretStr | None = Field(None, validation_alias="CARTESIA_API_KEY")
    cartesia_config_path: Path = Field(
        Path("~/.cartesia/config.toml"), validation_alias="CARTESIA_CONFIG_PATH"
    )
    cartesia_model: str = Field("sonic-3.5", validation_alias="CARTESIA_MODEL")
    cartesia_version: str = Field("2026-03-01", validation_alias="CARTESIA_VERSION")
    cartesia_tts_url: str = Field(
        "https://api.cartesia.ai/tts/bytes", validation_alias="CARTESIA_TTS_URL"
    )
    cartesia_timeout_seconds: float = Field(20.0, validation_alias="CARTESIA_TIMEOUT_SECONDS")
    cartesia_sample_rate: int = Field(22050, validation_alias="CARTESIA_SAMPLE_RATE")
    cartesia_container: str = Field("wav", validation_alias="CARTESIA_CONTAINER")

    codex_cartesia_voice_id: str = Field(
        "a0e99841-438c-4a64-b679-ae501e7d6091", validation_alias="CODEX_CARTESIA_VOICE_ID"
    )
    claude_cartesia_voice_id: str = Field(
        "ab7c61f5-3daa-47dd-a23b-4ac0aac5f5c3", validation_alias="CLAUDE_CARTESIA_VOICE_ID"
    )

    otel_export_interval_ms: int = Field(1000, validation_alias="OTEL_EXPORT_INTERVAL_MS")
    otel_export_timeout_ms: int = Field(500, validation_alias="OTEL_EXPORT_TIMEOUT_MS")

    @field_validator(
        "gemini_min_words", "gemini_max_words", "gemini_max_output_tokens"
    )
    @classmethod
    def validate_word_count(cls, value: int) -> int:
        if value < 1:
            raise ValueError("value must be positive")
        return value

    @field_validator("gemini_thinking_level")
    @classmethod
    def validate_thinking_level(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"minimal", "low", "medium", "high"}:
            raise ValueError(
                "GEMINI_THINKING_LEVEL must be minimal, low, medium, or high"
            )
        return normalized

    @field_validator("speech_rate")
    @classmethod
    def validate_speech_rate(cls, value: float) -> float:
        if not 0.6 <= value <= 1.5:
            raise ValueError("SPEECH_RATE must be between 0.6 and 1.5")
        return value

    @model_validator(mode="after")
    def validate_word_range(self) -> "Settings":
        if self.gemini_min_words > self.gemini_max_words:
            raise ValueError("GEMINI_MIN_WORDS must not exceed GEMINI_MAX_WORDS")
        return self

    @property
    def effective_gemini_api_key(self) -> str | None:
        for candidate in (self.gemini_api_key, self.google_api_key):
            if candidate and candidate.get_secret_value().strip():
                return candidate.get_secret_value().strip()
        return None

    @property
    def expanded_cartesia_config_path(self) -> Path:
        return self.cartesia_config_path.expanduser()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()

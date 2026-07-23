from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone


@dataclass(frozen=True, slots=True)
class NormalizedTurn:
    source: str
    session_id: str
    turn_id: str
    prompt: str
    response: str
    completed_at: datetime

    @property
    def key(self) -> tuple[str, str, str]:
        return self.source, self.session_id, self.turn_id

    @property
    def completed_at_iso(self) -> str:
        return self.completed_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

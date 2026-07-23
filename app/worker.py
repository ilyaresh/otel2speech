from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from .audio import SpeechDelivery
from .gemini import StatusGenerator
from .models import NormalizedTurn

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class WorkerStats:
    enqueued: int = 0
    completed: int = 0
    failed: int = 0
    last_source: str = ""


class SpeechWorker:
    """One unbounded FIFO worker; one bad turn never terminates the loop."""

    def __init__(self, generator: StatusGenerator, delivery: SpeechDelivery) -> None:
        self.generator = generator
        self.delivery = delivery
        self.queue: asyncio.Queue[NormalizedTurn] = asyncio.Queue()
        self.stats = WorkerStats()
        self._task: asyncio.Task[None] | None = None
        self._stopping = False

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._stopping = False
            self._task = asyncio.create_task(self._run(), name="otel2speech-worker")

    async def stop(self) -> None:
        self._stopping = True
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    def enqueue(self, turn: NormalizedTurn) -> None:
        self.queue.put_nowait(turn)
        self.stats.enqueued += 1

    async def drain(self) -> None:
        await self.queue.join()

    async def _run(self) -> None:
        while not self._stopping:
            turn = await self.queue.get()
            try:
                sentence = await self.generator.generate(turn)
                backend = await self.delivery.deliver(turn, sentence)
                self.stats.completed += 1
                self.stats.last_source = turn.source
                logger.info(
                    "speech completed source=%s backend=%s",
                    turn.source,
                    backend,
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                self.stats.failed += 1
                logger.warning("speech worker item failed source=%s", turn.source)
            finally:
                self.queue.task_done()

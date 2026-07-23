from __future__ import annotations

import hmac
import logging
import gzip
import zlib
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request, Response, status

from .audio import SpeechDelivery
from .config import Settings, get_settings
from .gemini import GeminiStatusGenerator, StatusGenerator
from .normalization import TurnCorrelator
from .otlp import ExportLogsServiceRequest, ExportTraceServiceRequest, iter_log_events, iter_spans
from .worker import SpeechWorker

logger = logging.getLogger(__name__)


def _authorized(settings: Settings, authorization: str | None, token_header: str | None) -> bool:
    expected = settings.speech_ingest_token.get_secret_value()
    candidates = []
    if authorization and authorization.lower().startswith("bearer "):
        candidates.append(authorization[7:].strip())
    if token_header:
        candidates.append(token_header.strip())
    return bool(expected) and any(hmac.compare_digest(candidate, expected) for candidate in candidates)


def _decode_otlp_payload(payload: bytes, content_encoding: str | None) -> bytes:
    encoding = (content_encoding or "").strip().lower()
    if encoding in {"", "identity"}:
        return payload
    if encoding == "gzip":
        return gzip.decompress(payload)
    if encoding == "deflate":
        return zlib.decompress(payload)
    raise ValueError(f"unsupported content encoding: {encoding}")


def create_app(
    settings: Settings | None = None,
    generator: StatusGenerator | None = None,
    delivery: SpeechDelivery | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    correlator = TurnCorrelator()
    worker = SpeechWorker(generator or GeminiStatusGenerator(settings), delivery or SpeechDelivery(settings))

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await worker.start()
        yield
        await worker.stop()

    app = FastAPI(title="OTEL2Speech", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.settings = settings
    app.state.correlator = correlator
    app.state.worker = worker

    @app.get("/healthz", status_code=status.HTTP_204_NO_CONTENT)
    async def healthz() -> Response:
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.get("/status", status_code=status.HTTP_204_NO_CONTENT)
    async def status_endpoint() -> Response:
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    async def authorize(authorization: str | None, token_header: str | None) -> None:
        if not _authorized(settings, authorization, token_header):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="unauthorized")

    @app.post("/v1/logs", status_code=status.HTTP_204_NO_CONTENT)
    async def logs(
        request: Request,
        authorization: str | None = Header(default=None),
        x_speech_ingest_token: str | None = Header(default=None),
    ) -> Response:
        await authorize(authorization, x_speech_ingest_token)
        payload = await request.body()
        message = ExportLogsServiceRequest()
        try:
            payload = _decode_otlp_payload(payload, request.headers.get("content-encoding"))
            message.ParseFromString(payload)
        except Exception as exc:
            raise HTTPException(status_code=400, detail="invalid OTLP logs protobuf") from exc
        events = list(iter_log_events(message))
        turns = correlator.ingest_logs(events)
        for turn in turns:
            worker.enqueue(turn)
        logger.info(
            "OTLP logs processed records=%d turns=%d pending=%d",
            len(events),
            len(turns),
            correlator.pending_count,
        )
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.post("/v1/traces", status_code=status.HTTP_204_NO_CONTENT)
    async def traces(
        request: Request,
        authorization: str | None = Header(default=None),
        x_speech_ingest_token: str | None = Header(default=None),
    ) -> Response:
        await authorize(authorization, x_speech_ingest_token)
        payload = await request.body()
        message = ExportTraceServiceRequest()
        try:
            payload = _decode_otlp_payload(payload, request.headers.get("content-encoding"))
            message.ParseFromString(payload)
        except Exception as exc:
            raise HTTPException(status_code=400, detail="invalid OTLP traces protobuf") from exc
        spans = list(iter_spans(message))
        turn_count = 0
        for span in spans:
            for turn in correlator.ingest_span(span):
                worker.enqueue(turn)
                turn_count += 1
        logger.info(
            "OTLP traces processed spans=%d turns=%d pending=%d",
            len(spans),
            turn_count,
            correlator.pending_count,
        )
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    runtime_settings = get_settings()
    logging.basicConfig(level=runtime_settings.log_level)
    uvicorn.run("app.main:app", host=runtime_settings.host, port=runtime_settings.port, reload=False)

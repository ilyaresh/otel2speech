from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest

from app.otlp import iter_log_events


def test_hook_stdout_is_valid_json_and_encoder_is_parseable() -> None:
    command = [sys.executable, "scripts/codex_otel_hook.py", "Stop"]
    result = subprocess.run(
        command,
        input=json.dumps(
            {
                "session_id": "hook-session",
                "turn_id": "hook-turn",
                "last_assistant_message": "Finished the task",
            }),
        text=True,
        capture_output=True,
        timeout=2,
        env={"PATH": "/usr/bin:/bin", "OTEL_COLLECTOR_ENDPOINT": "http://127.0.0.1:1/v1/logs"},
    )
    assert result.returncode == 0
    assert json.loads(result.stdout) == {"continue": True}


def test_hook_posts_protobuf_to_collector_logs_endpoint_not_speech_service() -> None:
    received: list[tuple[str, bytes, dict[str, str]]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers["Content-Length"])
            received.append((self.path, self.rfile.read(length), {key.lower(): value for key, value in self.headers.items()}))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *_args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        env = os.environ.copy()
        env.pop("SPEECH_INGEST_TOKEN", None)
        env["SPEECH_COLLECTOR_URL"] = "http://127.0.0.1:1/should-not-be-used"
        env["OTEL_COLLECTOR_ENDPOINT"] = f"http://127.0.0.1:{server.server_port}/v1/logs"
        result = subprocess.run(
            [sys.executable, "scripts/codex_otel_hook.py", "UserPromptSubmit"],
            input=json.dumps({"session_id": "capture-session", "turn_id": "capture-turn", "prompt": "capture prompt"}),
            text=True,
            capture_output=True,
            env=env,
            timeout=2,
            check=True,
        )
    finally:
        server.shutdown()
        thread.join(timeout=2)
    assert json.loads(result.stdout) == {"continue": True}
    assert len(received) == 1
    path, payload, headers = received[0]
    assert path == "/v1/logs"
    assert headers["content-type"] == "application/x-protobuf"
    assert "authorization" not in headers
    request = ExportLogsServiceRequest()
    request.ParseFromString(payload)
    event = next(iter(iter_log_events(request)))
    assert event.resource["service.name"] == "codex"
    assert event.resource["service.version"] == "0.142.2"
    assert event.attributes["event.name"] == "user_prompt"
    assert event.attributes["session.id"] == "capture-session"

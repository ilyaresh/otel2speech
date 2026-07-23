# OTEL2Speech

OTEL2Speech is a host-native Python 3.12+ FastAPI bridge that receives authenticated OTLP/HTTP protobuf logs and traces, correlates completed main-agent turns, summarizes them with Gemini, and speaks them through Cartesia with local macOS `afplay` playback.

The service is deliberately manual and in-memory: there is no LaunchAgent, UI, database, Redis, or durable queue. It binds to `0.0.0.0:17860` by default and has a single unbounded FIFO speech worker. Spoken output contains only the summary sentence—no agent-name prefix—and both Cartesia voices default to 1.3× speed through `SPEECH_RATE`.

## Run manually

```sh
uv sync
cp .env.example .env
# edit .env; never commit it
uv run uvicorn app.main:app --host 0.0.0.0 --port 17860
```

`GEMINI_API_KEY` is preferred; the existing `GOOGLE_API_KEY` name is accepted as a fallback. Cartesia uses `CARTESIA_API_KEY`, then reads `[auth].api_key` from `~/.cartesia/config.toml`. The Bytes request defaults to model `sonic-3.5` and Cartesia API version `2026-03-01`. The default voices are intentionally different: Codex uses Cartesia `a0e99841-438c-4a64-b679-ae501e7d6091`, and Claude Code uses Cartesia's Friendly French Man (`ab7c61f5-3daa-47dd-a23b-4ac0aac5f5c3`).

Gemini targets a 20–30-word announcement but accepts any non-empty sentence up to the configured maximum. It uses minimal thinking and a 512-token output allowance by default so reasoning cannot consume the entire structured-output budget.

If Gemini is unavailable or fails after retrying, the fixed fallback sentence still goes through Cartesia. Cartesia synthesis and `afplay` failures mark that worker item failed; no alternate speech synthesizer is attempted, and the FIFO worker continues with later items.

## One-time integration setup

Run these commands in order. They are backup-first and do not print secret values:

```sh
cd /path/to/OTEL2Speech
OTEL_COLLECTOR_DIR=/path/to/your/collector-project
uv sync
uv run python scripts/ensure_shared_token.py
uv run python scripts/install_collector_config.py --config "$OTEL_COLLECTOR_DIR/agent_config.yaml"
uv run python scripts/install_collector_compose_env.py --compose "$OTEL_COLLECTOR_DIR/docker-compose.yaml"
uv run python scripts/install_claude_settings.py --settings ~/.claude/settings.json
uv run python scripts/install_codex_hooks.py
docker compose --env-file ~/.config/otel2speech/collector.env \
  -f "$OTEL_COLLECTOR_DIR/docker-compose.yaml" config --quiet
docker compose --env-file ~/.config/otel2speech/collector.env \
  -f "$OTEL_COLLECTOR_DIR/docker-compose.yaml" up -d --force-recreate splunk-otel
uv run uvicorn app.main:app --host 0.0.0.0 --port 17860
```

The fresh Collector installer targets the original routing-ingress baseline and produces direct `otlp` log branches with preserved `transform/normalize, batch`, explicit agent drop filters, retained Splunk exporters, isolated speech queues, and filtered Claude traces. If the config has already been migrated, it refuses to duplicate speech exporters; use the relevant backup-first repair script only for that known intermediate state. The token is stored in ignored `.env` and `~/.config/otel2speech/collector.env` (mode `600`); the external Compose project is always started with `--env-file`.

## HTTP contract

`GET /healthz` and `GET /status` return `204 No Content`. `POST /v1/logs` and `POST /v1/traces` require either `Authorization: Bearer $SPEECH_INGEST_TOKEN` or `X-Speech-Ingest-Token: $SPEECH_INGEST_TOKEN`, and accept `application/x-protobuf` OTLP export messages. Successful ingestion returns `204 No Content`; malformed protobuf returns `400`.

The bridge retains prompt and response text only in process memory while correlation and speech work are pending. Application logs contain source, counts, and failure categories, never raw prompt/response content.

## Codex hooks

The hook installer is additive and does not read or alter `~/.codex/config.toml`, including the existing Computer Use `notify` array. It creates `~/.codex/hooks.json` when absent and backs up an existing hooks file before editing:

```sh
scripts/install_codex_hooks.sh
```

It adds `UserPromptSubmit` and `Stop` commands. The hook reads JSON stdin, emits a short-timeout OTLP protobuf POST, ignores delivery failures, and always prints valid JSON. Remove only these commands with:

```sh
scripts/remove_codex_hooks.sh
```

After installing or changing hooks, restart Codex Desktop and open a new task. Review and trust the hooks if Codex prompts you; in the CLI, use `/hooks`. Existing tasks keep the hook set they loaded when they started and will not begin running newly installed lifecycle hooks.

The hook sends unauthenticated OTLP/HTTP protobuf to the local Collector first, using `OTEL_COLLECTOR_ENDPOINT` (default `http://127.0.0.1:4318/v1/logs`). It does not use the speech service token. The Collector fans the event out to Splunk and, through its authenticated speech exporter, to this bridge. `OTEL_EXPORT_TIMEOUT_MS` defaults to a short non-blocking timeout.

## Claude Code and collector setup

Back up live configuration files before additive edits. `config/collector-speech-snippet.yaml` shows the final known-active pipeline lists, including preserved `transform/normalize, batch`. `scripts/install_collector_compose_env.sh` adds the compose environment mapping for `SPEECH_INGEST_TOKEN`. `scripts/ensure_shared_token.py` establishes one PoC-only token in this repo’s ignored `.env` and the persistent out-of-repository `~/.config/otel2speech/collector.env`; it never prints the token. The endpoint is `http://host.docker.internal:17860`; the collector container must be able to resolve that host name.

Claude Code 2.1.193 can be configured additively with `scripts/install_claude_settings.sh`. It backs up `~/.claude/settings.json`, enables prompt and assistant-response events, enables enhanced OTLP traces, and sets both log and trace batch intervals to 1000 ms. Keep Splunk’s full-content exporters intact. Do not put any token or API key into this repository.

Start the collector from its existing directory after validating the config, then start this service manually. No service manager is installed by this PoC.

## Synthetic events

After starting the bridge and Collector, exercise Codex with two separate lifecycle events. The prompt event must arrive before the final response event so the pair can be correlated:

```sh
export OTEL_COLLECTOR_ENDPOINT=http://127.0.0.1:4318/v1/logs
printf '%s\n' '{"session_id":"synthetic-codex","turn_id":"turn-1","prompt":"Add tests"}' \
  | python3 scripts/codex_otel_hook.py UserPromptSubmit
printf '%s\n' '{"session_id":"synthetic-codex","turn_id":"turn-1","last_assistant_message":"Tests added"}' \
  | python3 scripts/codex_otel_hook.py Stop
```

For Claude, use the executable synthetic sender, which sends the completed root first and then a three-record log batch containing the prompt and two main-thread responses:

```sh
uv run python scripts/send_synthetic_claude.py --marker OTEL2SPEECH_SYNTHETIC_CLAUDE
```

The installed Claude Code runtime may report `service.name=claude-code` (hyphenated); the Collector filters accept that and the underscore/test variant. The automated tests build both arrival orders, interleave two turns in one session, retain the latest main-thread response, and validate dedupe, filtering, FIFO, auth, Gemini fallback text, Cartesia voices, and temp-file cleanup.

## Tests

```sh
uv run pytest -q
```

Live Codex/Claude and Splunk checks depend on the local collector, valid credentials, running `afplay`, and explicit permission to edit or restart external configuration. The handoff reports each attempted check and any blocker exactly.

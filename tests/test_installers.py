from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


COLLECTOR_BASELINE = """receivers:
  otlp:
    protocols:
      grpc:
        endpoint: 0.0.0.0:4317
      http:
        endpoint: 0.0.0.0:4318

connectors:
  # Splits the incoming log stream by which agent produced it.
  routing:
    default_pipelines: [logs/codex]          # anything not matched -> codex
    error_mode: ignore
    table:
      - statement: route() where IsMatch(resource.attributes["service.name"], "^claude(-|$).*")
        pipelines: [logs/claude]

processors:
  # Shared normalization (your original transform, reused for both agents)
  transform/normalize:
    error_mode: ignore
    log_statements:
      - set(log.time_unix_nano, log.observed_time_unix_nano) where log.time_unix_nano == 0
      - set(log.body, log.attributes) where log.attributes["event.name"] != nil
      - merge_maps(log.body, resource.attributes, "insert") where IsMap(log.body)
      - keep_keys(log.attributes, []) where IsMap(log.body)
  batch:

exporters:
  debug:
    verbosity: detailed
  splunk_hec/codex:
    token: "${SPLUNK_HEC_TOKEN}"
    endpoint: "${SPLUNK_HEC_URL}"
    source: "codex"
    sourcetype: "otel:ai:codex"
  splunk_hec/claude:
    token: "${SPLUNK_HEC_TOKEN}"
    endpoint: "${SPLUNK_HEC_URL}"
    source: "claude_code"
    sourcetype: "otel:ai:claude"

service:
  pipelines:
    # 1) Receive everything, hand to the router
    logs:
      receivers: [otlp]
      exporters: [routing]

    # 2) Codex branch (default)
    logs/codex:
      receivers: [routing]
      processors: [transform/normalize, batch]
#      exporters: [debug, splunk_hec/codex]
      exporters: [splunk_hec/codex]

    # 3) Claude Code branch
    logs/claude:
      receivers: [routing]
      processors: [transform/normalize, batch]
#      exporters: [debug, splunk_hec/claude]
      exporters: [splunk_hec/claude]
"""


def test_collector_installer_is_backup_first_and_additive(tmp_path: Path) -> None:
    config = tmp_path / "agent_config.yaml"
    config.write_text(COLLECTOR_BASELINE)
    result = subprocess.run(
        [sys.executable, "scripts/install_collector_config.py", "--config", str(config)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "backed up" in result.stdout
    updated = config.read_text()
    assert "otlp_http/speech/codex" in updated
    assert "otlp_http/speech/claude" in updated
    assert "exporters: [splunk_hec/codex, otlp_http/speech/codex]" in updated
    assert "exporters: [splunk_hec/claude, otlp_http/speech/claude]" in updated
    assert "logs/codex:\n      receivers: [otlp]\n      processors: [filter/drop_claude_logs, transform/normalize, batch]" in updated
    assert "logs/claude:\n      receivers: [otlp]\n      processors: [filter/drop_non_claude_logs, transform/normalize, batch]" in updated
    assert "traces/claude:\n      receivers: [otlp]\n      processors: [filter/drop_non_claude_traces, batch/speech]" in updated
    assert "      exporters: [routing]" not in updated
    assert "    logs:\n      receivers: [otlp]\n      exporters: [routing]" not in updated
    assert "transform/normalize" in updated
    assert "debug:" in updated
    assert "traces/claude:" in updated
    assert len(list(tmp_path.glob("agent_config.yaml.bak.*"))) == 1


def test_collector_installer_fails_without_writing_when_expected_branch_is_missing(tmp_path: Path) -> None:
    config = tmp_path / "agent_config.yaml"
    original = COLLECTOR_BASELINE.replace("      processors: [transform/normalize, batch]\n#      exporters: [debug, splunk_hec/claude]", "      processors: [batch]\n#      exporters: [debug, splunk_hec/claude]")
    config.write_text(original)
    result = subprocess.run(
        [sys.executable, "scripts/install_collector_config.py", "--config", str(config)],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert config.read_text() == original
    assert not list(tmp_path.glob("agent_config.yaml.bak.*"))


def test_collector_installer_preserves_unrelated_connectors(tmp_path: Path) -> None:
    config = tmp_path / "agent_config.yaml"
    original = COLLECTOR_BASELINE.replace(
        "connectors:\n  # Splits",
        "connectors:\n  unrelated:\n    setting: keep-me\n\n  # Splits",
    )
    config.write_text(original)
    subprocess.run(
        [sys.executable, "scripts/install_collector_config.py", "--config", str(config)],
        capture_output=True,
        text=True,
        check=True,
    )
    updated = config.read_text()
    assert "  unrelated:\n    setting: keep-me" in updated
    assert "  routing:" not in updated


def test_codex_hook_installer_preserves_existing_entries(tmp_path: Path) -> None:
    hooks = tmp_path / "hooks.json"
    script = str((Path.cwd() / "scripts" / "codex_otel_hook.py").resolve())
    hooks.write_text(
        json.dumps(
            {
                "hooks": {
                    "Stop": [
                        {
                            "matcher": "stop",
                            "hooks": [{"type": "command", "command": "echo keep"}],
                        },
                        {"command": ["python3", script, "Stop"]},
                    ],
                    "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "echo prompt", "timeout": 2}]}],
                }
            }
        )
    )
    result = subprocess.run(
        [
            sys.executable,
            "scripts/install_codex_hooks.py",
            "--repo",
            str(Path.cwd()),
            "--hooks-path",
            str(hooks),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "installed additive" in result.stdout
    data = json.loads(hooks.read_text())
    assert data["hooks"]["Stop"][0]["matcher"] == "stop"
    assert data["hooks"]["Stop"][0]["hooks"] == [{"type": "command", "command": "echo keep"}]
    assert all("hooks" in item for item in data["hooks"]["Stop"] + data["hooks"]["UserPromptSubmit"])
    own_stop = [handler for item in data["hooks"]["Stop"] for handler in item["hooks"] if script in handler["command"]]
    own_prompt = [handler for item in data["hooks"]["UserPromptSubmit"] for handler in item["hooks"] if script in handler["command"]]
    assert own_stop == [{"type": "command", "command": f"python3 {script} Stop", "timeout": 2}]
    assert own_prompt == [{"type": "command", "command": f"python3 {script} UserPromptSubmit", "timeout": 2}]
    assert own_stop[0]["timeout"] == 2

    first_text = hooks.read_text()
    again = subprocess.run(
        [sys.executable, "scripts/install_codex_hooks.py", "--repo", str(Path.cwd()), "--hooks-path", str(hooks)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "already installed" in again.stdout
    assert hooks.read_text() == first_text
    assert len(list(tmp_path.glob("hooks.json.bak.*"))) == 1

    removed = subprocess.run(
        [sys.executable, "scripts/remove_codex_hooks.py", "--repo", str(Path.cwd()), "--hooks-path", str(hooks)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "removed only" in removed.stdout
    after_remove = json.loads(hooks.read_text())
    assert after_remove["hooks"]["Stop"] == [{"matcher": "stop", "hooks": [{"type": "command", "command": "echo keep"}]}]
    assert after_remove["hooks"]["UserPromptSubmit"] == [{"hooks": [{"type": "command", "command": "echo prompt", "timeout": 2}]}]
    assert script not in hooks.read_text()


def test_codex_exact_legacy_live_shape_is_migrated_and_second_install_is_noop(tmp_path: Path) -> None:
    hooks = tmp_path / "hooks.json"
    script = str((Path.cwd() / "scripts" / "codex_otel_hook.py").resolve())
    hooks.write_text(
        json.dumps(
            {
                "hooks": {
                    "UserPromptSubmit": [{"command": ["python3", script, "UserPromptSubmit"]}],
                    "Stop": [{"command": ["python3", script, "Stop"]}],
                }
            }
        )
    )
    command = [sys.executable, "scripts/install_codex_hooks.py", "--repo", str(Path.cwd()), "--hooks-path", str(hooks)]
    subprocess.run(command, capture_output=True, text=True, check=True)
    data = json.loads(hooks.read_text())
    for event in ("UserPromptSubmit", "Stop"):
        assert data["hooks"][event] == [
            {"hooks": [{"type": "command", "command": f"python3 {script} {event}", "timeout": 2}]}
        ]
    first_text = hooks.read_text()
    second = subprocess.run(command, capture_output=True, text=True, check=True)
    assert "already installed" in second.stdout
    assert hooks.read_text() == first_text


def test_shared_token_installer_is_idempotent_and_never_prints_value(tmp_path: Path) -> None:
    repo_env = tmp_path / "repo.env"
    collector_env = tmp_path / "collector.env"
    repo_env.write_text("KEEP_ME=present\n")
    first = subprocess.run(
        [sys.executable, "scripts/ensure_shared_token.py", "--repo-env", str(repo_env), "--collector-env", str(collector_env)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "SPEECH_INGEST_TOKEN" not in first.stdout
    repo_token = next(line.split("=", 1)[1] for line in repo_env.read_text().splitlines() if line.startswith("SPEECH_INGEST_TOKEN="))
    collector_token = next(line.split("=", 1)[1] for line in collector_env.read_text().splitlines() if line.startswith("SPEECH_INGEST_TOKEN="))
    assert repo_token and repo_token == collector_token
    before = (repo_env.read_text(), collector_env.read_text())
    second = subprocess.run(
        [sys.executable, "scripts/ensure_shared_token.py", "--repo-env", str(repo_env), "--collector-env", str(collector_env)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert repo_token not in second.stdout
    assert (repo_env.read_text(), collector_env.read_text()) == before


def test_claude_settings_installer_preserves_existing_env(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"env": {"KEEP_ME": "yes"}, "theme": "dark"}))
    result = subprocess.run(
        [sys.executable, "scripts/install_claude_settings.py", "--settings", str(settings)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "backed up" in result.stdout
    data = json.loads(settings.read_text())
    assert data["env"]["KEEP_ME"] == "yes"
    assert data["env"]["OTEL_LOG_USER_PROMPTS"] == "1"
    assert data["env"]["OTEL_LOG_ASSISTANT_RESPONSES"] == "1"
    assert data["env"]["OTEL_TRACES_EXPORTER"] == "otlp"
    assert len(list(tmp_path.glob("settings.json.bak.*"))) == 1


def test_compose_installer_adds_only_speech_token_mapping(tmp_path: Path) -> None:
    compose = tmp_path / "docker-compose.yaml"
    compose.write_text("services:\n  collector:\n    environment:\n      - EXISTING=value\n")
    result = subprocess.run(
        [sys.executable, "scripts/install_collector_compose_env.py", "--compose", str(compose)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "backed up" in result.stdout
    assert "SPEECH_INGEST_TOKEN=${SPEECH_INGEST_TOKEN}" in compose.read_text()
    assert "EXISTING=value" in compose.read_text()
    assert len(list(tmp_path.glob("docker-compose.yaml.bak.*"))) == 1


def test_shared_collector_exporter_repair_splits_queues(tmp_path: Path) -> None:
    config = tmp_path / "agent_config.yaml"
    config.write_text(
        """exporters:\n  otlp_http/speech:\n    endpoint: http://host.docker.internal:17860\n    sending_queue:\n      enabled: true\n\nservice:\n  pipelines:\n    logs/codex:\n      exporters: [splunk_hec/codex, otlp_http/speech]\n    logs/claude:\n      exporters: [splunk_hec/claude, otlp_http/speech]\n    traces/claude:\n      exporters: [otlp_http/speech]\n"""
    )
    result = subprocess.run(
        [sys.executable, "scripts/repair_collector_speech_exporters.py", "--config", str(config)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "split shared" in result.stdout
    updated = config.read_text()
    assert "otlp_http/speech/codex" in updated
    assert "otlp_http/speech/claude" in updated
    assert "exporters: [otlp_http/speech/claude]" in updated


def test_collector_exporter_name_repair_uses_current_component_type(tmp_path: Path) -> None:
    config = tmp_path / "agent_config.yaml"
    config.write_text("exporters:\n  otlphttp/speech/codex:\n    endpoint: http://speech\n")
    result = subprocess.run(
        [sys.executable, "scripts/repair_collector_exporter_names.py", "--config", str(config)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "migrated deprecated" in result.stdout
    assert "otlp_http/speech/codex" in config.read_text()
    assert "otlphttp/" not in config.read_text()


def test_collector_agent_split_preserves_exporters_and_uses_filters(tmp_path: Path) -> None:
    config = tmp_path / "agent_config.yaml"
    config.write_text(
        """connectors:\n  routing:\n    default_pipelines: [logs/codex]\n\nprocessors:\n  transform/normalize: {}\n\nservice:\n  pipelines:\n    logs:\n      receivers: [otlp]\n      exporters: [routing]\n\n    logs/codex:\n      receivers: [routing]\n      processors: [transform/normalize, batch]\n      exporters: [splunk_hec/codex, otlp_http/speech/codex]\n    logs/claude:\n      receivers: [routing]\n      processors: [transform/normalize, batch]\n      exporters: [splunk_hec/claude, otlp_http/speech/claude]\n    traces:\n      receivers: [otlp]\n      exporters: [routing/traces]\n    traces/claude:\n      receivers: [routing/traces]\n      processors: [batch/speech]\n      exporters: [otlp_http/speech/claude]\n"""
    )
    result = subprocess.run(
        [sys.executable, "scripts/repair_collector_agent_split.py", "--config", str(config)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "explicit Codex/Claude filter split" in result.stdout
    updated = config.read_text()
    assert "filter/drop_claude_logs" in updated
    assert "filter/drop_non_claude_logs" in updated
    assert 'resource.attributes["service.name"] == "claude-code"' in updated
    assert 'resource.attributes["service.name"] != "claude-code"' in updated
    assert "receivers: [otlp]" in updated
    assert "splunk_hec/codex, otlp_http/speech/codex" in updated
    assert "splunk_hec/claude, otlp_http/speech/claude" in updated
    assert "receivers: [routing]" not in updated

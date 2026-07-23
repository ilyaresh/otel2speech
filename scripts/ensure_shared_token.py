#!/usr/bin/env python3
"""Establish one ignored speech-ingest token in the app and Collector env files."""

from __future__ import annotations

import argparse
import secrets
from pathlib import Path


KEY = "SPEECH_INGEST_TOKEN"


def _value(text: str) -> str:
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, value = stripped.split("=", 1)
        if name.strip() != KEY:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        return value.strip()
    return ""


def _set_value(path: Path, text: str, token: str) -> str:
    lines = text.splitlines()
    replaced = False
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith(f"{KEY}="):
            lines[index] = f"{KEY}={token}"
            replaced = True
            break
    if not replaced:
        if lines and text.endswith("\n") is False:
            lines.append("")
        lines.append(f"{KEY}={token}")
    updated = "\n".join(lines).rstrip("\n") + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(updated)
    path.chmod(0o600)
    return updated


def establish(repo_env: Path, collector_env: Path) -> tuple[Path, Path]:
    repo_text = repo_env.read_text() if repo_env.exists() else ""
    collector_text = collector_env.read_text() if collector_env.exists() else ""
    repo_token = _value(repo_text)
    collector_token = _value(collector_text)
    if repo_token and collector_token and repo_token != collector_token:
        raise SystemExit("SPEECH_INGEST_TOKEN differs between the app and Collector env files")
    token = repo_token or collector_token or secrets.token_urlsafe(32)
    if repo_token != token:
        _set_value(repo_env, repo_text, token)
    elif not repo_env.exists():
        _set_value(repo_env, repo_text, token)
    if collector_token != token:
        _set_value(collector_env, collector_text, token)
    elif not collector_env.exists():
        _set_value(collector_env, collector_text, token)
    return repo_env, collector_env


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-env", type=Path, default=Path(__file__).resolve().parents[1] / ".env")
    parser.add_argument(
        "--collector-env",
        type=Path,
        default=Path.home() / ".config" / "otel2speech" / "collector.env",
    )
    args = parser.parse_args()
    repo_env, collector_env = establish(args.repo_env.expanduser(), args.collector_env.expanduser())
    print(f"shared speech ingest token established in {repo_env} and {collector_env}")


if __name__ == "__main__":
    main()

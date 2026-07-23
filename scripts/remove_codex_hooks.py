#!/usr/bin/env python3
"""Remove only the OTEL2Speech hook commands; preserve unrelated hooks."""

from __future__ import annotations

import argparse
import json
import shlex
import shutil
from datetime import datetime, timezone
from pathlib import Path


def _is_ours(value: object, script: str, event: str) -> bool:
    command = value.get("command") if isinstance(value, dict) else None
    if isinstance(command, str):
        return command == shlex.join(["python3", script, event])
    if isinstance(command, list):
        parts = [str(part) for part in command]
        return script in parts and event in parts
    return False


def _remove_event(entries: list[object], script: str, event: str) -> tuple[list[object], bool]:
    updated: list[object] = []
    changed = False
    for item in entries:
        if not isinstance(item, dict):
            updated.append(item)
            continue
        if isinstance(item.get("hooks"), list):
            group = dict(item)
            handlers = [handler for handler in item["hooks"] if not _is_ours(handler, script, event)]
            if len(handlers) != len(item["hooks"]):
                changed = True
            group["hooks"] = handlers
            if handlers or len(group) > 1:
                updated.append(group)
            else:
                changed = True
            continue
        if _is_ours(item, script, event):
            changed = True
            continue
        updated.append(item)
    return updated, changed


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--hooks-path", type=Path, default=Path.home() / ".codex" / "hooks.json")
    args = parser.parse_args()
    path = args.hooks_path.expanduser()
    if not path.exists():
        print(f"no hooks file at {path}")
        return
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or not isinstance(data.get("hooks"), dict):
        raise SystemExit("hooks file must contain a hooks object")
    script = str((args.repo / "scripts" / "codex_otel_hook.py").resolve())
    changed = False
    for event in ("UserPromptSubmit", "Stop"):
        entries = data["hooks"].get(event, [])
        if isinstance(entries, list):
            data["hooks"][event], event_changed = _remove_event(entries, script, event)
            changed = changed or event_changed
    if changed:
        backup = path.with_name(f"{path.name}.bak.{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}")
        shutil.copy2(path, backup)
        path.write_text(json.dumps(data, indent=2) + "\n")
        print(f"backed up existing hooks to {backup}")
        print(f"removed only OTEL2Speech hooks from {path}")
    else:
        print(f"no OTEL2Speech hooks found in {path}")


if __name__ == "__main__":
    main()

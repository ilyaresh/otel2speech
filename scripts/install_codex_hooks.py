#!/usr/bin/env python3
"""Add OTEL2Speech hooks without touching ~/.codex/config.toml or its notify entry."""

from __future__ import annotations

import argparse
import json
import shlex
import shutil
from datetime import datetime, timezone
from pathlib import Path


def _command_for(script: Path, event: str) -> str:
    return shlex.join(["python3", str(script), event])


def _is_ours(value: object, script: str, event: str) -> bool:
    command = value.get("command") if isinstance(value, dict) else None
    expected = _command_for(Path(script), event)
    if command == expected:
        return True
    if isinstance(command, list):
        return bool(command) and script in [str(part) for part in command] and event in [str(part) for part in command]
    return False


def _is_correct_ours(value: object, script: str, event: str) -> bool:
    return (
        isinstance(value, dict)
        and value.get("type") == "command"
        and value.get("command") == _command_for(Path(script), event)
        and value.get("timeout") == 2
    )


def _official_handler(handler: dict[str, object]) -> dict[str, object]:
    command = handler.get("command")
    if isinstance(command, list):
        command = shlex.join([str(part) for part in command])
    result = dict(handler)
    result["type"] = str(result.get("type") or "command")
    result["command"] = str(command or "")
    result["timeout"] = int(result.get("timeout", 2))
    return result


def _prepare_event(entries: list[object], script: Path, event: str) -> tuple[list[object], bool]:
    script_text = str(script)
    changed = False
    found = False
    prepared: list[object] = []
    for item in entries:
        if not isinstance(item, dict):
            prepared.append(item)
            continue
        if isinstance(item.get("hooks"), list):
            group = dict(item)
            handlers: list[object] = []
            for raw_handler in item["hooks"]:
                if not isinstance(raw_handler, dict):
                    handlers.append(raw_handler)
                    continue
                if _is_ours(raw_handler, script_text, event):
                    if not found:
                        corrected = (
                            raw_handler
                            if _is_correct_ours(raw_handler, script_text, event)
                            else {"type": "command", "command": _command_for(script, event), "timeout": 2}
                        )
                        handlers.append(corrected)
                        found = True
                        changed = changed or corrected != raw_handler
                    else:
                        changed = True
                    continue
                # Existing nested handlers may use valid optional fields and matchers.
                # Preserve them byte-for-byte; only OTEL2Speech handlers are migrated.
                handlers.append(raw_handler)
            group["hooks"] = handlers
            if handlers or len(group) > 1:
                prepared.append(group)
            else:
                changed = True
            continue
        if "command" in item:
            if _is_ours(item, script_text, event):
                found = True
                changed = True
                group = {key: value for key, value in item.items() if key != "command"}
                group["hooks"] = [{"type": "command", "command": _command_for(script, event), "timeout": 2}]
                prepared.append(group)
            else:
                prepared.append(item)
            continue
        prepared.append(item)
    if not found:
        prepared.append({"hooks": [{"type": "command", "command": _command_for(script, event), "timeout": 2}]})
        changed = True
    return prepared, changed


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--hooks-path", type=Path, default=Path.home() / ".codex" / "hooks.json")
    args = parser.parse_args()
    hooks_path = args.hooks_path.expanduser()
    hooks_path.parent.mkdir(parents=True, exist_ok=True)
    original = hooks_path.read_text() if hooks_path.exists() else ""
    if hooks_path.exists():
        data = json.loads(hooks_path.read_text())
    else:
        data = {}
    if not isinstance(data, dict):
        raise SystemExit("hooks file must contain a JSON object")
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise SystemExit("hooks property must contain a JSON object")
    hook_script = (args.repo / "scripts" / "codex_otel_hook.py").resolve()
    changed = False
    for event in ("UserPromptSubmit", "Stop"):
        entries = hooks.setdefault(event, [])
        if not isinstance(entries, list):
            raise SystemExit(f"hooks.{event} must be an array")
        updated, event_changed = _prepare_event(entries, hook_script, event)
        hooks[event] = updated
        changed = changed or event_changed
    updated_text = json.dumps(data, indent=2) + "\n"
    if changed and updated_text != original:
        backup = hooks_path.with_name(
            f"{hooks_path.name}.bak.{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
        ) if hooks_path.exists() else None
        if backup is not None:
            shutil.copy2(hooks_path, backup)
        hooks_path.write_text(updated_text)
        if backup is not None:
            print(f"backed up existing hooks to {backup}")
        print(f"installed additive hooks in {hooks_path}")
    else:
        print(f"hooks already installed in {hooks_path}")
    print(
        "restart Codex Desktop, open a new task, and review/trust the hooks "
        "when prompted (or use /hooks in the CLI)"
    )


if __name__ == "__main__":
    main()

#!/bin/sh
set -eu
exec python3 "$(dirname "$0")/remove_codex_hooks.py" "$@"

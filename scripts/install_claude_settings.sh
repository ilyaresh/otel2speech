#!/bin/sh
set -eu
exec python3 "$(dirname "$0")/install_claude_settings.py" "$@"

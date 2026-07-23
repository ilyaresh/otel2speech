#!/bin/sh
set -eu
exec python3 "$(dirname "$0")/install_collector_compose_env.py" "$@"

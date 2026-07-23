#!/bin/sh
set -eu
exec python3 "$(dirname "$0")/install_collector_config.py" "$@"

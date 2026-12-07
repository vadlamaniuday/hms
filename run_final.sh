#!/usr/bin/env bash
# Final run: archive any practice state and start a clean hotel day.
set -euo pipefail
cd "$(dirname "$0")"
exec python3 main.py --reset "$@"

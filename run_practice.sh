#!/usr/bin/env bash
# Practice run: also starts clean, so a practice never leaks into the final.
set -euo pipefail
cd "$(dirname "$0")"
exec python3 main.py --reset "$@"

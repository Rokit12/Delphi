#!/usr/bin/env bash
# Every check in both stacks: Python agent tests, official-SDK conformance, dashboard tests, typecheck.
set -euo pipefail
cd "$(dirname "$0")"
[ -d dashboard/node_modules ] || (cd dashboard && npm install --silent)
python3 -m pytest -q "$@"

#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

URL="http://127.0.0.1:8765"

if curl -fsS "$URL/api/state" >/dev/null 2>&1; then
  open "$URL"
  exit 0
fi

if [ ! -x ".venv/bin/python" ]; then
  python3 -m venv .venv
fi

.venv/bin/python -m pip install -e . >/dev/null
.venv/bin/python -m ifdian_downloader.ui --open

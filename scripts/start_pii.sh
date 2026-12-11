#!/usr/bin/env bash
# 啟動個資遮罩服務（呼叫 NER 服務做人名辨識）
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
source "$ROOT/scripts/find_python.sh"

export NER_API_URL="${NER_API_URL:-http://127.0.0.1:${NER_PORT:-9461}}"

cd "$ROOT/src"
exec "$PY" -m uvicorn pii:app \
  --host "${PII_HOST:-0.0.0.0}" --port "${PII_PORT:-9455}" --workers "${PII_WORKERS:-1}"

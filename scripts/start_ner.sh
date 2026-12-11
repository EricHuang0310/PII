#!/usr/bin/env bash
# 啟動 NER（人名辨識）服務：ONNX Runtime，CPU 執行
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
source "$ROOT/scripts/find_python.sh"

export NER_DEVICE="${NER_DEVICE:--1}"   # Mac 無 NVIDIA GPU，固定使用 CPU
export NER_MODEL_PATH="${NER_MODEL_PATH:-$ROOT/models/bert-base-chinese-ner}"
export NER_ONNX_PATH="${NER_ONNX_PATH:-$ROOT/models/bert-base-chinese-ner-onnx/model.onnx}"

cd "$ROOT/src"
exec "$PY" -m uvicorn ner_service.app_onnx:app \
  --host "${NER_HOST:-127.0.0.1}" --port "${NER_PORT:-9461}" --workers "${NER_WORKERS:-1}"

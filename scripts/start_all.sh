#!/usr/bin/env bash
# 在背景依序啟動 NER 服務與個資遮罩服務；日誌與 PID 放在 logs/
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LOG="$ROOT/logs"
mkdir -p "$LOG"
NER_PORT="${NER_PORT:-9461}"
PII_PORT="${PII_PORT:-9455}"

wait_ready() {  # $1=名稱 $2=URL
  for _ in $(seq 1 120); do
    if curl -sf "$2" >/dev/null 2>&1; then echo "$1 已就緒：$2"; return 0; fi
    sleep 1
  done
  echo "$1 啟動逾時，請查看 $LOG" >&2
  return 1
}

nohup bash "$ROOT/scripts/start_ner.sh" >"$LOG/ner.log" 2>&1 &
echo $! >"$LOG/ner.pid"
wait_ready "NER 服務" "http://127.0.0.1:$NER_PORT/health"

nohup bash "$ROOT/scripts/start_pii.sh" >"$LOG/pii.log" 2>&1 &
echo $! >"$LOG/pii.pid"
wait_ready "個資遮罩服務" "http://127.0.0.1:$PII_PORT/health"

echo "停止服務：bash scripts/stop_all.sh"

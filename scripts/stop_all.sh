#!/usr/bin/env bash
# 停止 start_all.sh 啟動的服務
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
for name in pii ner; do
  pidfile="$ROOT/logs/$name.pid"
  if [ -f "$pidfile" ]; then
    pid="$(cat "$pidfile")"
    if kill "$pid" 2>/dev/null; then echo "已停止 ${name}（PID ${pid}）"; else echo "${name} 未在執行"; fi
    rm -f "$pidfile"
  fi
done

# 由其他腳本 source，需先設定 ROOT；決定要用的 Python，結果放在 PY。
# 順序：PY 環境變數 > install.sh 建的 $ROOT/.venv > 本機 uv 建的 $ROOT/src/.venv
if [ -z "${PY:-}" ]; then
  if [ -x "$ROOT/.venv/bin/python" ]; then
    PY="$ROOT/.venv/bin/python"
  elif [ -x "$ROOT/src/.venv/bin/python" ]; then
    PY="$ROOT/src/.venv/bin/python"
  else
    echo "找不到 Python 虛擬環境：請先執行 bash scripts/install.sh（或在 src 執行 uv sync），或用 PY=/path/to/python 指定。" >&2
    exit 1
  fi
fi

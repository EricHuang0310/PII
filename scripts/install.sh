#!/usr/bin/env bash
# 建立 Python 虛擬環境並安裝套件（需可連網）
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PYTHON="${PYTHON:-python3}"

ver="$("$PYTHON" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
if [ "$ver" != "3.12" ]; then
  echo "需要 Python 3.12，目前 $PYTHON 是 $ver。可用 PYTHON=/path/to/python3.12 bash scripts/install.sh 指定。" >&2
  exit 1
fi

"$PYTHON" -m venv "$ROOT/.venv"
"$ROOT/.venv/bin/python" -m pip install --upgrade pip
"$ROOT/.venv/bin/python" -m pip install -r "$ROOT/requirements.txt"
echo "安裝完成：$ROOT/.venv"

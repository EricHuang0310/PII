#!/usr/bin/env bash
# 確認兩個服務正常運作
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
source "$ROOT/scripts/find_python.sh"
NER_PORT="${NER_PORT:-9461}"
PII_PORT="${PII_PORT:-9455}"

echo "== NER 服務健康檢查"
curl -s "http://127.0.0.1:$NER_PORT/health"; echo
echo "== 個資遮罩服務健康檢查"
curl -s "http://127.0.0.1:$PII_PORT/health"; echo
echo "== 遮罩測試"
"$PY" - "$PII_PORT" <<'EOF'
import json, sys, urllib.request
text = "我是王小明，身分證A123456789，手機0912345678，住台北市信義區松仁路100號5樓，email是test.user@example.com"
req = urllib.request.Request(
    f"http://127.0.0.1:{sys.argv[1]}/masked-info",
    data=json.dumps({"TEXT": text}).encode("utf-8"),
    headers={"Content-Type": "application/json"},
)
result = json.loads(urllib.request.urlopen(req, timeout=30).read())
print("輸入：", text)
print("輸出：", result["masked_text"])
expected = {"NAME", "ID", "PHONE", "ADDRESS", "EMAIL"}
found = {item["label"] for item in result["masked_content"]}
print("結果：", "通過" if expected <= found else f"缺少 {sorted(expected - found)}")
EOF

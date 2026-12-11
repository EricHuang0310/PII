# 個資遮罩服務（Mac 部署版）

由兩個服務組成：

```
呼叫端 ──HTTP──▶ 個資遮罩服務（port 9455）──HTTP──▶ NER 服務（port 9461）
                  正則比對：身分證、電話、email、地址…      CKIP BERT 人名辨識（ONNX Runtime）
```

- **個資遮罩服務**（`src/pii.py`）：對外提供 `POST /masked-info`（遮罩）與 `POST /blocked-info`（含個資即阻擋）。
- **NER 服務**（`src/ner_service/`）：提供 `POST /ner`，只給個資遮罩服務呼叫人名辨識，預設只開在本機 `127.0.0.1`。

兩個服務是各自獨立的 FastAPI 程式，端點不同：對外使用請打 9455；9461 是內部服務。

## 環境需求

| 項目 | 需求 |
|---|---|
| 電腦 | Apple Silicon（M 系列）Mac |
| 作業系統 | macOS 14（Sonoma）以上（`onnxruntime` Mac 版需求） |
| Python | 3.12 |
| 網路 | 安裝套件時需要連網；執行時不需要 |

Mac 沒有 NVIDIA GPU，模型以 **CPU** 執行。

## 安裝

擇一即可：

**方式 A：pip（部署機器，不需要 uv）**

```bash
cd pii_deploy
bash scripts/install.sh
# 若 python3 不是 3.12：PYTHON=/path/to/python3.12 bash scripts/install.sh
```

會在 `pii_deploy/.venv` 建立虛擬環境並安裝 `requirements.txt` 的套件。

**方式 B：uv（本機開發）**

```bash
cd pii_deploy/src
uv sync --frozen
```

會在 `pii_deploy/src/.venv` 依 `uv.lock` 建立環境。

啟動腳本會依序尋找 Python（邏輯在 `scripts/find_python.sh`）：`PY` 環境變數 → `pii_deploy/.venv` → `pii_deploy/src/.venv`。

> 虛擬環境不能跨機器複製（macOS / Linux 套件不同、路徑寫死），每台機器都要重新安裝。
> 改了依賴後，請重新產生 `requirements.txt`：`cd src && uv export --frozen --no-hashes --no-dev --no-emit-project -o ../requirements.txt`

## 準備模型

模型檔很大且授權為 GPL-3.0，**不放在 git 裡**（`models/` 已列入 `.gitignore`），需自行下載並轉成 ONNX（在可連網的機器做一次即可）：

```bash
cd pii_deploy

# 1. 從 Hugging Face 下載 CKIP 原始模型
uvx --from huggingface_hub hf download ckiplab/bert-base-chinese-ner \
    --local-dir models/bert-base-chinese-ner

# 2. 轉成 ONNX（需要 torch、transformers，只在轉檔時臨時安裝，服務本身不需要）
cd src
uv run --with torch --with transformers --with onnx python -m ner_service.export_onnx
```

轉檔會輸出 `models/bert-base-chinese-ner-onnx/model.onnx`，並自動與 PyTorch 比對 logits（不一致會報錯）。

部署機器只需要：`models/bert-base-chinese-ner/` 裡的 `vocab.txt`、`config.json`，以及 `models/bert-base-chinese-ner-onnx/model.onnx`（`pytorch_model.bin`、`flax_model.msgpack` 不需要）。

## 啟動與停止

**背景啟動（建議）**：

```bash
bash scripts/start_all.sh     # 依序啟動 NER 服務、個資遮罩服務，就緒後返回
bash scripts/smoke_test.sh    # 確認服務正常
bash scripts/stop_all.sh      # 停止
```

日誌：`logs/ner.log`、`logs/pii.log`。

**前景啟動（除錯用，開兩個終端機）**：

```bash
bash scripts/start_ner.sh     # 終端機 1：先啟動 NER 服務
bash scripts/start_pii.sh     # 終端機 2：再啟動個資遮罩服務
```

## API

### `POST /masked-info`

```bash
curl -X POST http://127.0.0.1:9455/masked-info \
  -H 'Content-Type: application/json' \
  -d '{"TEXT": "我是王小明，手機0912345678"}'
```

```json
{
  "masked_text": "我是[NAME],手機[PHONE]",
  "masked_content": [
    {"start": 2, "end": 5, "label": "NAME", "text": "王小明"},
    {"start": 9, "end": 19, "label": "PHONE", "text": "0912345678"}
  ],
  "errormessage": null
}
```

- `start` / `end` 為字元位置，對應的是**全形轉半形後**的文字。
- 遮罩類別：`NAME`、`ID`、`PASSPORT`、`CREDIT_CARD`、`DATE`、`PHONE`、`EMAIL`、`ACCOUNT`、`ADDRESS`、`LICENSE_PLATE`、`OTHER`（未被其他規則命中的 3 碼以上數字）。

| HTTP 狀態 | 情況 |
|---|---|
| 200 | 成功 |
| 400 | `TEXT` 為空 |
| 422 | 輸入格式錯誤（需為 `{"TEXT": "字串"}`） |
| 503 | NER 服務無法連線 |
| 500 | 其他處理錯誤 |

API 文件頁面：`http://127.0.0.1:9455/docs`（Swagger 頁面需連網載入）。NER 服務另有自己的文件頁面 `http://127.0.0.1:9461/docs`，端點與此不同。

### `POST /blocked-info`

判斷條件與 `/masked-info` 相同，但不回傳遮罩結果，只告訴呼叫端是否含有個資。

```bash
curl -X POST http://127.0.0.1:9455/blocked-info \
  -H 'Content-Type: application/json' \
  -d '{"TEXT": "我是王小明"}'
```

```json
{"blocked": true, "errormessage": "內容含有個資，請重新確認內容"}
```

未含個資時回傳 `{"blocked": false, "errormessage": null}`。錯誤狀態碼與 `/masked-info` 相同。

### `POST /ner`（NER 服務，port 9461，內部使用）

個資遮罩服務會以 `{"texts": [文字], "labels": ["PERSON"]}` 呼叫，一般不需要直接使用。

```bash
curl -X POST http://127.0.0.1:9461/ner \
  -H 'Content-Type: application/json' \
  -d '{"texts": ["我是王小明，在台積電上班"], "labels": ["PERSON", "ORG"]}'
```

```json
{
  "results": [[
    {"word": "王小明", "label": "PERSON", "start": 2, "end": 5},
    {"word": "台積電", "label": "ORG", "start": 7, "end": 10}
  ]],
  "errormessage": null
}
```

- `texts`：要辨識的句子清單；`results` 依序對應每一句。
- `labels`（選填）：只回傳指定類別；不填或空清單則回傳全部。**需全大寫且完全相符**，填錯不會報錯、只會得到空結果。

可用類別（OntoNotes，共 18 種）：

| 類別 | 說明 | 類別 | 說明 |
|---|---|---|---|
| `PERSON` | 人名 | `DATE` | 日期 |
| `ORG` | 機構、公司 | `TIME` | 時間 |
| `GPE` | 國家、城市、行政區 | `MONEY` | 金額 |
| `LOC` | 地點（非行政區，如山、河） | `PERCENT` | 百分比 |
| `FAC` | 建築、設施 | `QUANTITY` | 數量 |
| `NORP` | 國籍、宗教、政治團體 | `CARDINAL` | 數字 |
| `EVENT` | 事件 | `ORDINAL` | 序數 |
| `PRODUCT` | 產品 | `LANGUAGE` | 語言 |
| `WORK_OF_ART` | 作品名稱 | `LAW` | 法律條文 |

### `GET /health`

兩個服務都有。NER 服務會回傳 `backend`、`device`，例如 `{"status":"healthy","backend":"onnx","device":"cpu"}`。

## 設定（環境變數）

| 變數 | 預設 | 說明 |
|---|---|---|
| `PII_HOST` / `PII_PORT` | `0.0.0.0` / `9455` | 個資遮罩服務位址；只給本機使用可設 `PII_HOST=127.0.0.1` |
| `PII_WORKERS` | `1` | 個資遮罩服務 worker 數 |
| `NER_HOST` / `NER_PORT` | `127.0.0.1` / `9461` | NER 服務位址 |
| `NER_WORKERS` | `1` | NER 服務 worker 數（每個 worker 各載入一份模型） |
| `NER_API_URL` | `http://127.0.0.1:9461` | 個資遮罩服務呼叫 NER 的位址 |
| `NER_API_TIMEOUT` | `30` | 呼叫 NER 的逾時秒數 |
| `NER_MAX_TEXTS` / `NER_MAX_CHARS` | `2000` / `200000` | NER 服務單次 request 的句數／總字數上限 |
| `NER_BATCH_SIZE` | `64` | NER 推論批次大小 |
| `NER_DEVICE` | `-1` | `-1` 為 CPU；Linux + NVIDIA GPU 可設 GPU 編號 |
| `NER_MODEL_PATH` | `models/bert-base-chinese-ner` | 原始模型目錄（讀 `vocab.txt`、`config.json`） |
| `NER_ONNX_PATH` | `models/bert-base-chinese-ner-onnx/model.onnx` | ONNX 模型路徑 |
| `PY` | 自動尋找 | 指定啟動腳本使用的 Python |

例如：`PII_PORT=8000 bash scripts/start_all.sh`

## 效能參考

以下為 Linux 伺服器（224 核心 CPU）上的 NER 服務實測，逐句送、1 個 worker；**Mac 上的實際數字請另行測試**：

- ONNX + CPU：每秒約 60–88 句，單句延遲約 13–16ms。
- 約 20 個併發即達處理上限，再增加只會延長等待時間，不會出錯。
- NER 服務主機記憶體約 0.6 GiB。

## 檔案說明

```
pii_deploy/
├── README.md
├── requirements.txt                 # pip 安裝用套件清單（由 uv.lock 匯出，版本以 uv.lock 為準）
├── scripts/
│   ├── install.sh                   # 建立 .venv 並以 pip 安裝
│   ├── find_python.sh               # 啟動腳本共用：決定使用哪個 Python
│   ├── start_all.sh / stop_all.sh   # 背景啟動／停止兩個服務
│   ├── start_ner.sh / start_pii.sh  # 前景啟動單一服務
│   └── smoke_test.sh                # 健康檢查與遮罩測試
├── src/
│   ├── pyproject.toml / uv.lock     # uv 專案設定與鎖定版本
│   ├── pii.py                       # 個資遮罩服務
│   └── ner_service/
│       ├── common.py                # NER 前後處理、API
│       ├── app_onnx.py              # ONNX Runtime 版 NER 服務
│       └── export_onnx.py           # 將 CKIP 模型轉成 ONNX
├── logs/                            # 執行時產生（不在 git 內）
└── models/                          # 需自行準備（不在 git 內，見「準備模型」）
    ├── bert-base-chinese-ner/       # 詞表與標籤設定（vocab.txt、config.json）
    └── bert-base-chinese-ner-onnx/
        └── model.onnx               # CKIP bert-base-chinese-ner 轉出的 ONNX 模型
```

模型來源：中研院 CKIP Lab `ckiplab/bert-base-chinese-ner`，授權為 **GPL-3.0**（見 `models/bert-base-chinese-ner/README.md`）。

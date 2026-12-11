"""CKIP NER 模型服務的共用邏輯。

transformers 版（app_transformers.py）與 ONNX 版（app_onnx.py）共用這裡的：
    - 前處理：逐字轉 token id、超過 510 字自動切段、padding（與 ckip_transformers 相同）
    - 後處理：BIOES 標籤解碼成實體（與 CkipNerChunker 相同）
    - FastAPI app（API 格式、輸入限制、鎖）

兩個版本只差在「給 input_ids / attention_mask，回傳 logits」這一步。
"""

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable, Dict, List, Optional, Protocol, Sequence, Tuple

import numpy as np
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

logger = logging.getLogger("NerService")
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)

DEFAULT_MODEL_PATH = "/raid2/model/ckip/bert-base-chinese-ner"
MAX_SEQ_TOKENS = 510  # BERT 上限 512，扣掉 [CLS]、[SEP]


def env_int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


# --------------------------------------------------------------------------
# 前後處理
# --------------------------------------------------------------------------
class NerTokenizer:
    """只做 ckip_transformers 用到的部分：逐字查詞表（不做 WordPiece、不轉小寫）。"""

    def __init__(self, model_path: str):
        vocab_file = Path(model_path) / "vocab.txt"
        with open(vocab_file, encoding="utf-8") as f:
            self.vocab: Dict[str, int] = {
                line.rstrip("\n"): idx for idx, line in enumerate(f)
            }
        self.unk_id = self.vocab["[UNK]"]
        self.cls_id = self.vocab["[CLS]"]
        self.sep_id = self.vocab["[SEP]"]
        self.pad_id = self.vocab["[PAD]"]

        with open(Path(model_path) / "config.json", encoding="utf-8") as f:
            config = json.load(f)
        self.id2label: Dict[int, str] = {
            int(k): v for k, v in config["id2label"].items()
        }

    def encode(
        self, texts: Sequence[str], max_tokens: int = MAX_SEQ_TOKENS
    ) -> Tuple[List[List[int]], List[List[Optional[Tuple[int, int]]]]]:
        """逐字轉 id；單句超過 max_tokens 時切成多段。

        Returns:
            segments:  每一段的 token id（不含 [CLS]/[SEP]）
            index_map: 每句每個字對應到 (段落索引, 段內位置)
        """
        segments: List[List[int]] = []
        index_map: List[List[Optional[Tuple[int, int]]]] = []
        for text in texts:
            sent_map: List[Optional[Tuple[int, int]]] = []
            current: List[int] = []
            for char in text:
                if len(current) + 1 > max_tokens:
                    segments.append(current)
                    current = []
                sent_map.append((len(segments), len(current)))
                current.append(self.vocab.get(char, self.unk_id))
            if current:
                segments.append(current)
            index_map.append(sent_map)
        return segments, index_map

    def pad(self, segments: Sequence[List[int]]) -> Tuple[np.ndarray, np.ndarray]:
        max_len = max(map(len, segments)) + 2
        input_ids = np.full((len(segments), max_len), self.pad_id, dtype=np.int64)
        attention_mask = np.zeros((len(segments), max_len), dtype=np.int64)
        for row, seg in enumerate(segments):
            input_ids[row, : len(seg) + 2] = [self.cls_id, *seg, self.sep_id]
            attention_mask[row, : len(seg) + 2] = 1
        return input_ids, attention_mask


def decode_entities(
    text: str,
    label_ids: Sequence[Optional[int]],
    id2label: Dict[int, str],
) -> List[Dict]:
    """BIOES 解碼，邏輯與 CkipNerChunker.__call__ 相同。"""
    entities = []
    entity_word, entity_ner, entity_start = "", None, 0
    for idx, (char, label_id) in enumerate(zip(text, label_ids)):
        label = "O" if label_id is None else id2label[label_id]
        if label == "O":
            entity_ner = None
            continue
        bioes, ner = label.split("-")
        if bioes == "S":
            entities.append({"word": char, "label": ner, "start": idx, "end": idx + 1})
            entity_ner = None
        elif bioes == "B":
            entity_word, entity_ner, entity_start = char, ner, idx
        elif bioes == "I":
            if entity_ner == ner:
                entity_word += char
            else:
                entity_ner = None
        elif bioes == "E":
            if entity_ner == ner:
                entity_word += char
                entities.append(
                    {"word": entity_word, "label": ner, "start": entity_start, "end": idx + 1}
                )
            entity_ner = None
    return entities


# --------------------------------------------------------------------------
# 推論流程
# --------------------------------------------------------------------------
class Backend(Protocol):
    name: str
    device: str

    def infer(self, input_ids: np.ndarray, attention_mask: np.ndarray) -> np.ndarray:
        """回傳 logits，shape = (batch, seq_len, num_labels)。"""


class NerPipeline:
    def __init__(self, tokenizer: NerTokenizer, backend: Backend, batch_size: int):
        self.tokenizer = tokenizer
        self.backend = backend
        self.batch_size = batch_size

    def __call__(self, texts: Sequence[str]) -> List[List[Dict]]:
        segments, index_map = self.tokenizer.encode(texts)
        if not segments:
            return [[] for _ in texts]

        # 依長度排序後分批，減少 padding；結果再放回原本順序
        order = sorted(range(len(segments)), key=lambda i: len(segments[i]))
        seg_labels: List[np.ndarray] = [None] * len(segments)  # type: ignore
        for start in range(0, len(order), self.batch_size):
            batch_idx = order[start : start + self.batch_size]
            input_ids, attention_mask = self.tokenizer.pad([segments[i] for i in batch_idx])
            logits = self.backend.infer(input_ids, attention_mask)
            preds = logits[:, 1:, :].argmax(axis=-1)  # 去掉 [CLS]
            for row, seg_i in enumerate(batch_idx):
                seg_labels[seg_i] = preds[row]

        results = []
        for text, sent_map in zip(texts, index_map):
            label_ids = [
                None if m is None else int(seg_labels[m[0]][m[1]]) for m in sent_map
            ]
            results.append(decode_entities(text, label_ids, self.tokenizer.id2label))
        return results


# --------------------------------------------------------------------------
# FastAPI
# --------------------------------------------------------------------------
class NerRequest(BaseModel):
    texts: List[str]
    labels: Optional[List[str]] = None  # 只回傳指定類別，例如 ["PERSON"]；不填則全部回傳


class Entity(BaseModel):
    word: str
    label: str
    start: int
    end: int


class NerResponse(BaseModel):
    results: List[List[Entity]]
    errormessage: Optional[str] = None


def create_app(title: str, backend_factory: Callable[[str], Backend]) -> FastAPI:
    """建立 NER 服務。

    環境變數：
        NER_MODEL_PATH     模型目錄（含 vocab.txt、config.json），預設 /raid2/model/ckip/bert-base-chinese-ner
        NER_DEVICE         -1 = CPU；0 以上 = GPU 編號（預設 -1）
        NER_BATCH_SIZE     模型一次計算的段落數（預設 64）
        NER_MAX_TEXTS      單次 request 最多幾句（預設 2000）
        NER_MAX_CHARS      單次 request 總字數上限（預設 200000）
    """
    model_path = os.environ.get("NER_MODEL_PATH", DEFAULT_MODEL_PATH)
    batch_size = env_int("NER_BATCH_SIZE", 64)
    max_texts = env_int("NER_MAX_TEXTS", 2000)
    max_chars = env_int("NER_MAX_CHARS", 200_000)
    state: Dict[str, object] = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        tokenizer = NerTokenizer(model_path)
        backend = backend_factory(model_path)
        state["pipeline"] = NerPipeline(tokenizer, backend, batch_size)
        state["backend"] = backend
        # 同一 worker 內一次只讓一個 request 使用模型；
        # 鎖在 event loop 取得後才進 threadpool，確保只有同一條執行緒碰 GPU。
        state["lock"] = asyncio.Lock()
        logger.info(
            "服務初始化完成：backend=%s device=%s batch_size=%d", backend.name, backend.device, batch_size
        )
        yield
        logger.info("服務關閉")

    app = FastAPI(title=title, lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        logger.warning("Request validation failed: %s", exc.errors())
        return JSONResponse(
            status_code=422, content={"errormessage": "請確認輸入格式：{\"texts\": [\"句子1\", ...]}"}
        )

    @app.get("/health")
    async def health():
        backend = state.get("backend")
        return {
            "status": "healthy" if backend else "starting",
            "backend": getattr(backend, "name", None),
            "device": getattr(backend, "device", None),
        }

    @app.post("/ner", response_model=NerResponse)
    async def ner(request: NerRequest):
        texts = request.texts
        if not texts:
            return JSONResponse(status_code=400, content={"errormessage": "texts 不可為空"})
        if len(texts) > max_texts:
            return JSONResponse(
                status_code=413, content={"errormessage": f"單次最多 {max_texts} 句"}
            )
        if sum(map(len, texts)) > max_chars:
            return JSONResponse(
                status_code=413, content={"errormessage": f"單次總字數上限 {max_chars}"}
            )

        try:
            async with state["lock"]:  # type: ignore[union-attr]
                results = await run_in_threadpool(state["pipeline"], texts)  # type: ignore[arg-type]
        except Exception:
            logger.exception("NER 推論失敗")
            return JSONResponse(status_code=500, content={"errormessage": "處理過程中發生錯誤"})

        if request.labels:
            wanted = set(request.labels)
            results = [[e for e in sent if e["label"] in wanted] for sent in results]
        return {"results": results, "errormessage": None}

    return app

"""CKIP NER 服務（ONNX Runtime 版）。

需先用 export_onnx.py 產生 ONNX 模型。

啟動：
    cd src
    NER_DEVICE=1 uv run uvicorn ner_service.app_onnx:app --host 0.0.0.0 --port 9461 --workers 1

除了 common.create_app 的環境變數外，另有：
    NER_ONNX_PATH   ONNX 模型路徑（預設 <專案>/models/bert-base-chinese-ner-onnx/model.onnx）
    NER_MODEL_PATH  仍需指向原始模型目錄，用來讀 vocab.txt 與 config.json（標籤對照）
"""

import os
from pathlib import Path

import numpy as np
import onnxruntime as ort

from ner_service.common import create_app, env_int, logger

DEFAULT_ONNX_PATH = (
    Path(__file__).resolve().parents[2] / "models" / "bert-base-chinese-ner-onnx" / "model.onnx"
)


class OnnxBackend:
    name = "onnx"

    def __init__(self, onnx_path: str, device: int):
        if device >= 0:
            # 從 pip 安裝的 nvidia-* 套件載入 CUDA / cuDNN 函式庫
            ort.preload_dlls()
            providers = [("CUDAExecutionProvider", {"device_id": device}), "CPUExecutionProvider"]
        else:
            providers = ["CPUExecutionProvider"]

        options = ort.SessionOptions()
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.session = ort.InferenceSession(onnx_path, sess_options=options, providers=providers)

        active = self.session.get_providers()
        if device >= 0 and "CUDAExecutionProvider" not in active:
            raise RuntimeError(f"指定 GPU {device}，但 ONNX Runtime 無法使用 CUDA（目前可用：{active}）")
        self.device = f"cuda:{device}" if device >= 0 else "cpu"

    def infer(self, input_ids: np.ndarray, attention_mask: np.ndarray) -> np.ndarray:
        return self.session.run(
            ["logits"], {"input_ids": input_ids, "attention_mask": attention_mask}
        )[0]


app = create_app(
    title="CKIP NER Service (ONNX)",
    backend_factory=lambda model_path: OnnxBackend(
        os.environ.get("NER_ONNX_PATH", str(DEFAULT_ONNX_PATH)), env_int("NER_DEVICE", -1)
    ),
)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "ner_service.app_onnx:app",
        host="0.0.0.0",
        port=env_int("PORT", 9461),
        workers=env_int("WORKERS", 1),
        log_level="info",
    )

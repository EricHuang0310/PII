"""把 ckiplab/bert-base-chinese-ner 轉成 app_onnx.py 用的 ONNX 模型。

輸入只有 input_ids、attention_mask（與 common.NerTokenizer.pad 一致，不含 token_type_ids），
輸出名稱為 logits，batch 與序列長度皆為動態。轉完會用 ONNX Runtime 與 PyTorch 比對輸出。

需要 torch 與 transformers，但服務本身不需要，所以臨時帶入即可：
    cd src
    uv run --with torch --with transformers python -m ner_service.export_onnx

參數：
    --model-dir  原始模型目錄（預設 <專案>/models/bert-base-chinese-ner）
    --output     輸出路徑（預設 <專案>/models/bert-base-chinese-ner-onnx/model.onnx）
    --opset      ONNX opset 版本（預設 17）
"""

import argparse
from pathlib import Path

import numpy as np
import onnxruntime as ort
import torch
from transformers import AutoModelForTokenClassification

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MODEL_DIR = ROOT / "models" / "bert-base-chinese-ner"
DEFAULT_OUTPUT = ROOT / "models" / "bert-base-chinese-ner-onnx" / "model.onnx"


class LogitsOnly(torch.nn.Module):
    """讓匯出的圖只有 input_ids / attention_mask 兩個輸入、只輸出 logits。"""

    def __init__(self, model: torch.nn.Module):
        super().__init__()
        self.model = model

    def forward(self, input_ids: torch.Tensor, attention_mask: torch.Tensor) -> torch.Tensor:
        return self.model(input_ids=input_ids, attention_mask=attention_mask).logits


def export(model: torch.nn.Module, output: Path, opset: int) -> None:
    # mask 要含 0：若全為 1，transformers 會把 mask 省略，tracing 就把「無 padding」寫死進圖裡
    dummy_ids = torch.ones((2, 16), dtype=torch.long)
    dummy_mask = torch.ones((2, 16), dtype=torch.long)
    dummy_mask[1, 8:] = 0
    output.parent.mkdir(parents=True, exist_ok=True)
    with torch.no_grad():
        torch.onnx.export(
            # 要 .eval()：export 結束會把模組還原成原本模式，新建的 Module 預設是 training，
            # 會連帶讓 model 開啟 dropout
            LogitsOnly(model).eval(),
            (dummy_ids, dummy_mask),
            str(output),
            input_names=["input_ids", "attention_mask"],
            output_names=["logits"],
            dynamic_axes={
                "input_ids": {0: "batch", 1: "seq"},
                "attention_mask": {0: "batch", 1: "seq"},
                "logits": {0: "batch", 1: "seq"},
            },
            opset_version=opset,
            dynamo=False,
        )
    print(f"已輸出：{output}")


def verify(model: torch.nn.Module, output: Path) -> None:
    """用不同 batch / 長度（含 padding）比對 PyTorch 與 ONNX Runtime 的 logits。"""
    session = ort.InferenceSession(str(output), providers=["CPUExecutionProvider"])
    rng = np.random.default_rng(0)
    for batch, seq in [(1, 8), (3, 64), (2, 512)]:
        ids = rng.integers(1000, model.config.vocab_size, size=(batch, seq), dtype=np.int64)
        mask = np.ones((batch, seq), dtype=np.int64)
        if batch > 1:  # 第二句模擬 padding
            ids[1, seq // 2 :] = 0
            mask[1, seq // 2 :] = 0
        with torch.no_grad():
            expected = model(
                input_ids=torch.from_numpy(ids), attention_mask=torch.from_numpy(mask)
            ).logits.numpy()
        actual = session.run(["logits"], {"input_ids": ids, "attention_mask": mask})[0]
        valid = mask.astype(bool)
        diff = float(np.abs(expected - actual)[valid].max())
        same = bool((expected.argmax(-1) == actual.argmax(-1))[valid].all())
        print(f"  batch={batch} seq={seq}: max|diff|={diff:.2e}, 標籤一致={same}")
        if diff > 1e-3 or not same:
            raise SystemExit("ONNX 輸出與 PyTorch 不一致")
    print("驗證通過")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--model-dir", type=Path, default=DEFAULT_MODEL_DIR)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--opset", type=int, default=17)
    args = parser.parse_args()

    # eager attention：SDPA 路徑裡的 Python 判斷會被 tracing 寫死，換序列長度就算錯
    model = AutoModelForTokenClassification.from_pretrained(
        args.model_dir, attn_implementation="eager"
    ).eval()
    export(model, args.output, args.opset)
    verify(model, args.output)


if __name__ == "__main__":
    main()

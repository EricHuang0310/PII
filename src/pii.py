import logging
import os
import regex as re
from typing import List, Set, Optional, Union, Tuple, Dict, Any
import warnings
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from contextlib import asynccontextmanager
import threading
import uvicorn
import requests
from pydantic import BaseModel

warnings.simplefilter(action="ignore", category=FutureWarning)

logger = logging.getLogger("InfoFilter")
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)

# NER（人名辨識）改由獨立的 CKIP NER 服務提供（src/ner_service）：
#   transformers 版：http://127.0.0.1:9460
#   ONNX 版      ：http://127.0.0.1:9461
NER_API_URL = os.environ.get("NER_API_URL", "http://127.0.0.1:9461")
NER_API_TIMEOUT = float(os.environ.get("NER_API_TIMEOUT", "30"))


class NerServiceError(Exception):
    """NER 服務無法連線或回應異常。"""


class NerClient:
    """呼叫 NER 服務取得人名位置；每條執行緒各自使用一個 HTTP Session。"""

    def __init__(self, base_url: str, timeout: float):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._local = threading.local()

    @property
    def _session(self) -> requests.Session:
        if not hasattr(self._local, "session"):
            self._local.session = requests.Session()
        return self._local.session

    def find_persons(self, text: str) -> List[Tuple[int, int]]:
        """回傳文字中人名的 (start, end) 位置。"""
        try:
            resp = self._session.post(
                f"{self.base_url}/ner",
                json={"texts": [text], "labels": ["PERSON"]},
                timeout=self.timeout,
            )
            resp.raise_for_status()
            entities = resp.json()["results"][0]
        except (requests.RequestException, KeyError, IndexError, ValueError) as e:
            raise NerServiceError(f"NER 服務呼叫失敗（{self.base_url}）：{e}") from e
        return [(e["start"], e["end"]) for e in entities]

    def health(self) -> Dict[str, Any]:
        resp = self._session.get(f"{self.base_url}/health", timeout=5)
        resp.raise_for_status()
        return resp.json()

MASK_TOKEN_MAP = {
    "ID": "[ID]",
    "passport": "[PASSPORT]",
    "credit_card": "[CREDIT_CARD]",
    "date": "[DATE]",
    "phone": "[PHONE]",
    "mail": "[EMAIL]",
    "acc": "[ACCOUNT]",
    "address": "[ADDRESS]",
    "license_plate": "[LICENSE_PLATE]",
    "PERSON": "[NAME]",
    "OTHER": "[OTHER]",
}
CONTENT_LABEL_MAP = {
    "ID": "ID",
    "passport": "PASSPORT",
    "credit_card": "CREDIT_CARD",
    "date": "DATE",
    "phone": "PHONE",
    "mail": "EMAIL",
    "acc": "ACCOUNT",
    "address": "ADDRESS",
    "license_plate": "LICENSE_PLATE",
    "PERSON": "NAME",
    "OTHER": "OTHER",
}


class EndpointFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return (
            record.args  # type: ignore
            and len(record.args) >= 3
            and record.args[2] not in ["/health", "/metrics/"]  # type: ignore
        )


logging.getLogger("uvicorn.access").addFilter(EndpointFilter())

# 中華民國身分證字號 / 統一證號 驗證用字母對照表
ID_LETTER_MAP = {
    "A": 10,
    "B": 11,
    "C": 12,
    "D": 13,
    "E": 14,
    "F": 15,
    "G": 16,
    "H": 17,
    "I": 34,
    "J": 18,
    "K": 19,
    "L": 20,
    "M": 21,
    "N": 22,
    "O": 35,
    "P": 23,
    "Q": 24,
    "R": 25,
    "S": 26,
    "T": 27,
    "U": 28,
    "V": 29,
    "W": 32,
    "X": 30,
    "Y": 31,
    "Z": 33,
}


# 全形 ASCII 變體（！到～, U+FF01–U+FF5E）→ 半形對照表
_FULLWIDTH_TABLE = str.maketrans(
    "".join(chr(i) for i in range(0xFF01, 0xFF5F)),
    "".join(chr(i - 0xFEE0) for i in range(0xFF01, 0xFF5F)),
)
_STT_DIGIT_TABLE = str.maketrans(
    {
        "零": "0",
        "〇": "0",
        "一": "1",
        "壹": "1",
        "二": "2",
        "貳": "2",
        "三": "3",
        "參": "3",
        "四": "4",
        "肆": "4",
        "五": "5",
        "伍": "5",
        "六": "6",
        "陸": "6",
        "七": "7",
        "柒": "7",
        "八": "8",
        "捌": "8",
        "九": "9",
        "玖": "9",
    }
)


def fullwidth_to_halfwidth(text: str) -> str:
    return text.translate(_FULLWIDTH_TABLE).replace("　", " ")


def normalize_stt_digits(text: str) -> str:
    """將 STT 常見中文逐碼數字轉為阿拉伯數字，供個資規則比對使用。"""
    return text.translate(_STT_DIGIT_TABLE)


def validate_roc_id(id_str: str) -> bool:
    """
    驗證中華民國身分證字號 / 居留證統一證號的檢查碼。

    支援格式：
        - 國民身分證：1英文字母 + 9位數字 (如 A123456789)
        - 新式居留證：1英文字母 + (8或9) + 8位數字
        - 舊式居留證：2英文字母 + 8位數字 (如 AB12345678)

    檢查邏輯：
        1. 將首字母轉換為對應的二位數字 (N1, N2)
        2. 若第二碼為英文字母(舊式居留證)，取其對照值的個位數
        3. 將所有數字依權重 [1, 9, 8, 7, 6, 5, 4, 3, 2, 1, 1] 加權求和
        4. 總和能被 10 整除則為合法證號

    Args:
        id_str (str): 待驗證的證號字串

    Returns:
        bool: 驗證通過為 True，否則為 False
    """
    id_str = id_str.upper()

    if len(id_str) != 10:
        return False

    first_letter = id_str[0]
    if first_letter not in ID_LETTER_MAP:
        return False

    weights = [1, 9, 8, 7, 6, 5, 4, 3, 2, 1, 1]
    first_code = ID_LETTER_MAP[first_letter]
    digits = [first_code // 10, first_code % 10]

    if id_str[1].isalpha():
        # 舊式居留證 (2英文字母 + 8位數字)
        second_letter = id_str[1].upper()
        if second_letter not in ID_LETTER_MAP:
            return False
        digits.append(ID_LETTER_MAP[second_letter] % 10)
        remaining = id_str[2:]
    else:
        # 國民身分證 / 新式居留證 (1英文字母 + 9位數字)
        remaining = id_str[1:]

    if not remaining.isdigit():
        return False

    digits.extend(int(d) for d in remaining)

    if len(digits) != len(weights):
        return False

    total = sum(d * w for d, w in zip(digits, weights))
    return total % 10 == 0


def validate_credit_card(card_number: str) -> bool:
    """驗證支援發卡組織的 15 至 16 碼信用卡號與 Luhn 檢查碼。"""
    normalized_card_number = re.sub(r"[ -]", "", card_number)

    if (
        not normalized_card_number.isascii()
        or not normalized_card_number.isdigit()
        or not 15 <= len(normalized_card_number) <= 16
    ):
        return False

    is_visa = normalized_card_number.startswith("4")
    is_mastercard = 51 <= int(normalized_card_number[:2]) <= 55
    is_jcb = 3528 <= int(normalized_card_number[:4]) <= 3589
    if not (is_visa or is_mastercard or is_jcb):
        return False

    total = 0
    for index, digit in enumerate(reversed(normalized_card_number)):
        value = int(digit)
        if index % 2 == 1:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


# 定義 Request / Response Model
class MaskTextRequest(BaseModel):
    TEXT: str


class ContentItem(BaseModel):
    start: int
    end: int
    label: str
    text: str


class MaskTextResponse(BaseModel):
    masked_text: str
    masked_content: List[ContentItem]
    errormessage: Optional[str] = None


class BlockCheckResponse(BaseModel):
    blocked: bool
    errormessage: Optional[str] = None


BLOCK_MESSAGE = "內容含有個資，請重新確認內容"


# 20250320 Kee 修飾程式内容，方便後續維護
# InfoFilter 用於個資過濾
class InfoFilter:
    """
    InfoFilter 用於個資過濾，可識別並過濾文本中的個人資訊。

    這個類別提供了一系列方法來使用正則表達式尋找並處理個人識別資訊，
    例如電話號碼、身分證號、地址等，並可根據白名單進行過濾。
    """

    def mask_text(
        self,
        patterns: Tuple[Tuple[re.Pattern, str], ...],
        text: str,
        ner_client: NerClient,
    ) -> Tuple[str, List[Dict[str, Union[int, str]]]]:
        """遮罩個資，並回傳遮罩後文字與每個實體的原始位置資訊。"""
        normalized_text = fullwidth_to_halfwidth(text)
        matching_text = normalize_stt_digits(normalized_text)
        spans: List[Tuple[int, int, str, str]] = []

        for pattern, pattern_type in patterns:
            for match in pattern.finditer(matching_text):
                value = match.group()
                if pattern_type == "ID" and not validate_roc_id(value):
                    continue
                if pattern_type == "credit_card" and not validate_credit_card(value):
                    continue

                start, end = match.span()
                spans.append(
                    (
                        start,
                        end,
                        MASK_TOKEN_MAP[pattern_type],
                        CONTENT_LABEL_MAP[pattern_type],
                    )
                )

        for start, end in ner_client.find_persons(normalized_text):
            spans.append(
                (
                    start,
                    end,
                    MASK_TOKEN_MAP["PERSON"],
                    CONTENT_LABEL_MAP["PERSON"],
                )
            )

        # 針對「未被既有規則或 NER 命中」的連續 3 碼以上數字，一律補遮罩；
        # 不再只在整段文字完全沒有任何命中時才觸發，避免僅因文字內已有
        # 其他個資（如人名）就整段跳過對漏抓數字的防護。
        covered_ranges = [(s, e) for s, e, _, _ in spans]
        decimal_duration_suffix = re.compile(
            r"\.\d+(?:s|sec|secs|seconds|秒)(?![A-Za-z0-9])",
            re.IGNORECASE,
        )
        for match in re.finditer(r"\d{3,}", matching_text):
            start, end = match.span()
            if decimal_duration_suffix.match(matching_text[end:]):
                continue
            if any(start < c_end and end > c_start for c_start, c_end in covered_ranges):
                continue
            spans.append(
                (
                    start,
                    end,
                    MASK_TOKEN_MAP["OTHER"],
                    CONTENT_LABEL_MAP["OTHER"],
                )
            )

        # 保留每個重疊區間中範圍最長的實體，避免重複或巢狀遮罩。
        selected_spans: List[Tuple[int, int, str, str]] = []
        for span in sorted(spans, key=lambda item: (item[0], -(item[1] - item[0]))):
            start, end, token, label = span
            if selected_spans and start < selected_spans[-1][1]:
                continue
            selected_spans.append((start, end, token, label))

        content = [
            {
                "start": start,
                "end": end,
                "label": label,
                "text": normalized_text[start:end],
            }
            for start, end, _, label in selected_spans
        ]

        masked_text = normalized_text
        for start, end, token, _ in reversed(selected_spans):
            masked_text = masked_text[:start] + token + masked_text[end:]
        return masked_text, content


# regex pattern
def filter_pattern(
    filter_types: Union[str, List[str]] = "all",
) -> Tuple[Tuple[re.Pattern, str], ...]:
    """
    根據傳入的 filter_types（可為單一類別或列表）回傳對應的正則表示式組成的 tuple。
    若未指定，則回傳所有已定義的過濾規則。

    Args:
        filter_types (Union[str, List[str]], optional): 過濾類型，可用的規則選項：
            "ID"            : 身分證字號或統編
            "passport"      : 護照號碼
            "date"      : 日期
            "phone"         : 市內電話號碼或行動電話號碼
            "mail"          : 電子郵件位址
            "acc"           : 帳號（如銀行帳戶）
            "address"       : 地址
            "license_plate" : 車牌號碼（3英文+4數字，支持連字符）
            "all"           : 所有類型 (預設值)

    Returns:
        Tuple[Tuple[re.Pattern, str], ...]: 包含正則表示式模式和對應類型名稱的元組

    Example:
        >>> patterns = filter_pattern(['ID', 'phone'])
        >>> for pattern, pattern_type in patterns:
        ...     print(f"Type: {pattern_type}, Pattern: {pattern.pattern}")
    """
    # 定義各種正則模式
    # 20250319 Kee 調整正規表示式判斷地址
    # 20250828 Kee 調整正規表示式判斷地址，跳過“手機”、“電話”及“門號”
    # 20260415 Richard 調整ID規則及新增護照規則
    # 20260825 Richard 新增車牌號碼規則（3英文+4數字，支持連字符）
    patterns = {
        "ID": re.compile(r"(?:[a-zA-Z][0-9]{9})|(?:[a-zA-Z]{2}[0-9]{8})"),
        "passport": re.compile(r"(?<![0-9a-zA-Z])[3DFG][0-9]{8}(?![0-9])"),
        "license_plate": re.compile(r"[A-Z]{3}-?[0-9]{4}"),
        "credit_card": re.compile(
            r"(?<![0-9])[0-9]{4}(?:[ -]*[0-9]{4}){2}[ -]*[0-9]{3,4}(?![0-9])"
        ),
        "date": re.compile(
            r"(?<!\d)(?:民國\d{2,3}年\d{1,2}月\d{1,2}[日號]?|\d{4}[年/]\d{1,2}[月/]\d{1,2}[日號]?|[\d十百廿卅]{2,4}年[\d十廿卅]{1,3}月[\d十廿卅]{1,3}(?:日|號))(?!\d)",
        ),
        "phone": re.compile(
            r"(?<!\d)([(]?\+?(0[2-9]|0[2-9]\d{2}|886[2-9]|037|049|089|0800)[)]?[ -]*(\d{3,4})[ -]*(\d{3,4}))(?!\d)"
        ),
        "mail": re.compile(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+"),
        "acc": re.compile(
            r"(?:\d{4}?[-\s]?){2}\d{2,4}?[-\s]?\d{4}|(?:\d{4}?[-\s]?){3}\d{3,4}"
        ),
        "address": re.compile(
            # (1) 縣市名稱可有可無
            r"(?:"
            r"(?:台灣|臺灣|台北市|臺北市|新北市|桃園市|台中市|臺中市|台南市|臺南市|高雄市|基隆市|"
            r"新竹市|嘉義市|苗栗縣|彰化縣|南投縣|雲林縣|屏東縣|宜蘭縣|花蓮縣|台東縣|臺東縣|澎湖縣|"
            r"金門縣|連江縣|"
            r"台北|臺北|新北|桃園|台中|臺中|台南|臺南|高雄|基隆|"
            r"新竹|嘉義|苗栗|彰化|南投|雲林|屏東|宜蘭|花蓮|台東|臺東|澎湖|"
            r"金門|連江)"
            # 若有縣市，後面可能跟「XX區 / XX鎮 / 里 / 村」等各種文字
            r"[\u4e00-\u9fa5\d\-\s]{0,5}" r")?"
            # (2) 7/27改動，必須出現「 街 / 大道 / 路」，路後加負向前瞻排除「路上/路況/路過」等非地址用法
            #     中間只允許中文、數字、空白、連字號，且限制 20 字以內，防止跨句誤判
            # (2.1) 8/31 修正必須出現「鄉 / 村 / 里 / 鄰 / 鎮 / 區 /街 / 大道 / 路」
            # (2.2) 8/31 因擴大 (2.1) 範圍後「里/鄰/鎮/區」屬高頻一般用詞
            #     （社區、地區、鄰居、鎮上…），故新增前瞻要求後續必須出現至少
            #     一個數字，過濾掉沒有門牌/樓層數字佐證的誤判
            # (3) 至少 **一次** 出現「巷 / 弄 / 號 / 樓 / 室」，
            #     並允許在這些關鍵字之間有任意中文、數字、空白、連字號
            #     跳過“手機”、“電話”、“門號”、“辦公室”及“座號/稱號/編號/等號/符號”
            r"""
                (?:鄉|村|里|鄰|鎮|區|街|大道|路(?!上|過|況|程|由|人|面|線|網|邊|局 ))
                (?=[\u4e00-\u9fa5A-Za-z\d\-\s~之]{0,20}\d)
                [\u4e00-\u9fa5A-Za-z\d\-\s~之]{0,20}
                (?:巷|弄|樓|衖衕|(?<!辦公)室|
                   (?<!手機)(?<!電話)(?<!網路)(?<!門)(?<!座)(?<!稱)(?<!編)(?<!符)(?<!等)號)
            """,
            re.VERBOSE,
        ),
    }

    # 如果未傳入參數，預設為全部
    if filter_types == "all":
        filter_types = list(patterns.keys())
    # 若傳入為單一字串，轉為清單處理
    elif isinstance(filter_types, str):
        filter_types = [filter_types]

    # 回傳對應的正則 Pattern tuple
    return tuple((patterns[ft], ft) for ft in filter_types if ft in patterns)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global patterns, info_filter, ner_client
    try:
        patterns = filter_pattern()
        info_filter = InfoFilter()
        ner_client = NerClient(NER_API_URL, NER_API_TIMEOUT)
        try:
            logger.info(f"NER 服務 {NER_API_URL}：{ner_client.health()}")
        except Exception as e:
            # NER 服務可能晚於本服務啟動，僅提醒不中斷；實際呼叫失敗時會回傳 503
            logger.warning(f"目前無法連線 NER 服務 {NER_API_URL}：{e}")
        logger.info("服務初始化完成")
    except Exception as e:
        logger.error(f"服務初始化失敗: {e}")
        raise
    yield
    logger.info("服務關閉")


app = FastAPI(title="Info Filter API", lifespan=lifespan)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    logger.warning(f"Request validation failed: {exc.errors()}")
    return JSONResponse(
        status_code=422, content={"errormessage": "請確認輸入的格式是否為字串"}
    )


# Health Check Endpoint
@app.get("/health")
async def health_check():
    return {
        "status": "healthy",
    }


# API Endpoint
@app.post("/masked-info", response_model=MaskTextResponse)
async def extract_info(request: MaskTextRequest):
    text = request.TEXT

    if not text.strip():
        return JSONResponse(status_code=400, content={"errormessage": "請提供字串"})

    logger.info("開始遮罩字串")
    try:
        # 模型已移至 NER 服務（服務端自行控制併發），本服務不需再加鎖。
        masked_text, content = await run_in_threadpool(
            info_filter.mask_text, patterns, text, ner_client
        )
    except NerServiceError:
        logger.exception("NER 服務錯誤")
        return JSONResponse(
            status_code=503, content={"errormessage": "人名辨識服務暫時無法使用"}
        )
    except Exception as e:
        logger.exception("The detailed error message -")
        return JSONResponse(
            status_code=500, content={"errormessage": "處理過程中發生錯誤"}
        )

    return {"masked_text": masked_text, "masked_content": content, "errormessage": None}


# 阻擋 Endpoint：只要偵測到任何個資（與 /masked-info 相同的判斷條件）即阻擋
@app.post("/blocked-info", response_model=BlockCheckResponse)
async def block_info(request: MaskTextRequest):
    text = request.TEXT

    if not text.strip():
        return JSONResponse(status_code=400, content={"errormessage": "請提供字串"})

    logger.info("開始檢查字串是否含有個資")
    try:
        _, content = await run_in_threadpool(
            info_filter.mask_text, patterns, text, ner_client
        )
    except NerServiceError:
        logger.exception("NER 服務錯誤")
        return JSONResponse(
            status_code=503, content={"errormessage": "人名辨識服務暫時無法使用"}
        )
    except Exception:
        logger.exception("The detailed error message -")
        return JSONResponse(
            status_code=500, content={"errormessage": "處理過程中發生錯誤"}
        )

    if content:
        logger.info(f"偵測到個資，已阻擋（{len(content)} 筆）")
        return {"blocked": True, "errormessage": BLOCK_MESSAGE}
    return {"blocked": False, "errormessage": None}


if __name__ == "__main__":
    uvicorn.run(
        "pii:app",
        host="0.0.0.0",
        port=9455,
        reload=False,  # 正式環境請保持關閉；開啟時 uvicorn 會忽略 workers
        workers=1,  # 本服務已不載入模型，可依需求增加；NER 處理量由 NER 服務的 worker 數決定
        log_level="info",
    )
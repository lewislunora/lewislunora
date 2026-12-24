"""Groq 免費方案的 429 限流自動重試與錯誤遮罩。

設計取捨：
- 只對 429 / rate limit 做指數退避重試（1s → 2s → 4s，尊重 Retry-After 但不超過 8s）。
- 重試耗盡或非限流錯誤時回傳 None，由呼叫端改用固定親切訊息，
  绝不把 SDK 的原始 JSON / 錯誤結構（可能含 quota 提示）送到聊天室。
- `sleep` 可注入，單元測試不必真的等待。
"""
from __future__ import annotations

import logging
import re
import time

logger = logging.getLogger(__name__)

BUSY_MESSAGE = (
    "目前同時諮詢的人數較多，AI 助理正在排隊處理中，"
    "請稍候 10 秒再試一次，或直接點擊「免費聊聊」留下您的聯絡方式！"
)

_RATE_LIMIT_RE = re.compile(r"\b429\b|rate.?limit|too many requests", re.I)


def is_rate_limit(exc: Exception) -> bool:
    """辨識 Groq SDK / HTTP 例外是否為限流。"""
    if getattr(exc, "status_code", None) == 429:
        return True
    if getattr(getattr(exc, "response", None), "status_code", None) == 429:
        return True
    return bool(_RATE_LIMIT_RE.search(str(exc)))


def retry_after(exc: Exception) -> float | None:
    """讀取 Retry-After（秒），只在合理範圍內採用。"""
    headers = getattr(getattr(exc, "response", None), "headers", None) or {}
    raw = headers.get("retry-after") or headers.get("Retry-After")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if 0 <= value <= 30 else None


def call_with_retry(create_fn, *, max_retries: int = 3, sleep=time.sleep) -> str | None:
    """執行一次 Groq 請求；成功回傳字串，失敗回傳 None（已遮罩）。"""
    attempts = max(1, int(max_retries))
    for attempt in range(attempts):
        try:
            resp = create_fn()
            choices = getattr(resp, "choices", None) or []
            if not choices:
                return None
            content = getattr(choices[0], "message", None)
            return (getattr(content, "content", None) or "").strip() or None
        except Exception as exc:
            limited = is_rate_limit(exc)
            if limited and attempt < attempts - 1:
                delay = min(retry_after(exc) or (1.0 * (2 ** attempt)), 8.0)
                logger.warning("Groq 429，%.1fs 後重試（%d/%d）", delay, attempt + 1, attempts)
                sleep(delay)
                continue
            # 只記例外類型，不記原始訊息，避免把 quota/JSON 細節帶進 log 或前端
            logger.warning("Groq 呼叫失敗（%s, rate_limit=%s）", type(exc).__name__, limited)
            return None
    return None

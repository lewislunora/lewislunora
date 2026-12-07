"""對外發文前的內容資安／防詐審核（outbound content guard）。

目的：所有會送到 Telegram / Bluesky / Threads / 官網 feed 的內容，
在真正發佈前都先過一次規則審核，阻擋：

- 賭博／博彩／運動投注（例如 BETLY、娛樂城、百家樂）
- 保證獲利、帶單、飆股等投資詐騙
- 空投、私鑰、助記詞、錢包授權等加密詐騙
- 免保人、當日撥款等借貸詐騙
- 假客服、帳號異常、重新驗證等釣魚訊息
- 站外短連結 + 優惠碼／限時話術
- 不小心把 token／私鑰／密碼貼進貼文

設計原則
- 預設 `block`：命中即不發送；`warn` 只記錄仍發送；`off` 完全停用。
- 允許清單以自家網域為主；站外連結本身不擋，但「站外 + 優惠/限時」會擋。
- 每次審核都寫入 `content_reviews`，可事後追查是誰、哪個平台、為什麼被擋。

環境變數
    CONTENT_GUARD_MODE=block|warn|off        （預設 block）
    CONTENT_GUARD_ALLOW_DOMAINS=a.com,b.com  （額外允許網域，逗號分隔）
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from urllib.parse import urlparse

from ..database import execute

logger = logging.getLogger(__name__)

DEFAULT_ALLOWED_DOMAINS = {
    "lewislunora.com",
    "www.lewislunora.com",
    "lewislunora.onrender.com",
    "lewislunora.github.io",
    "github.com",
    "t.me",
    "telegram.me",
    "bsky.app",
    "threads.net",
    "instagram.com",
    "facebook.com",
    "line.me",
}

SHORTENER_DOMAINS = {
    "bit.ly", "tinyurl.com", "t.co", "goo.gl", "is.gd", "cutt.ly",
    "rebrand.ly", "shorturl.at", "s.id", "lihi.cc", "pse.is",
    "reurl.cc", "ppt.cc", "0rz.tw", "tiny.cc", "buff.ly",
}

_URL_RE = re.compile(r"https?://[^\s<>\"'）)】]+|(?:t\.me|telegram\.me)/[A-Za-z0-9_+\-]+", re.I)
_PROMO_RE = re.compile(
    r"(?:promo\s*code|優惠碼|折扣碼|促銷碼|邀請碼|redeem\s*code|coupon\s*code"
    r"|輸入.{0,10}(?:碼|code)|使用.{0,10}(?:碼|code))",
    re.I,
)
_URGENCY_RE = re.compile(
    r"(?:限時|快搶|立即領取|免費領取|今日限定|名額有限|最後機會|錯過不再"
    r"|just\s+for\s+you|limited\s+time|claim\s+now|act\s+fast)",
    re.I,
)

# 命中一個就擋（強訊號）
_STRONG_RULES = [
    (
        "gambling",
        "賭博／博彩",
        re.compile(
            r"(?:\bbetly\b|\bbet365\b|\b1xbet\b|\bpinnacle\b|\bdafabet\b|\bsbobet\b"
            r"|\b188bet\b|\bwilliamhill\b|\bdraftkings\b|\bfanduel\b"
            r"|娛樂城|線上賭場|賭場|博彩|博弈|運彩|體育投注|百家樂|老虎機"
            r"|吃角子老虎|現金版|信用版|球版|賠率|下注|儲值送|首儲|返水|免費投注"
            r"|\bcasino\b|\bsportsbook\b|free\s*spins|slot\s*machine"
            r"|place\s*(?:a\s*)?bet|betting\s*site)",
            re.I,
        ),
    ),
    (
        "investment_scam",
        "投資詐騙",
        re.compile(
            r"(?:穩賺不賠|保證獲利|保證回報|零風險|穩賺|帶單|跟單|老師帶"
            r"|飆股|內線消息|炒股|代操|量化套利|每天穩賺|快速致富|保證被動收入"
            r"|guaranteed\s+(?:returns?|profit)|risk[- ]free\s+profit"
            r"|double\s+your\s+money|insider\s+tip|pump\s+and\s+dump)",
            re.I,
        ),
    ),
    (
        "crypto_scam",
        "加密貨幣詐騙",
        re.compile(
            r"(?:(?:空投|airdrop)[\s\S]{0,24}(?:領取|claim|free|usdt|btc|eth)"
            r"|(?:私鑰|助記詞|seed\s*phrase|private\s*key)"
            r"|(?:連接錢包|connect\s+wallet|wallet\s+validation)"
            r"|(?:usdt|trc20|erc20)[\s\S]{0,20}(?:轉帳|充值|提領|地址|address))",
            re.I,
        ),
    ),
    (
        "loan_scam",
        "借貸詐騙",
        re.compile(
            r"(?:免保人|當日撥款|身分證借款|機車借款|小額借款|代辦貸款"
            r"|債務整合|信用瑕疵可貸|借款免照會"
            r"|instant\s+loan|no\s+credit\s+check|guaranteed\s+approval)",
            re.I,
        ),
    ),
    (
        "phishing",
        "釣魚／假客服",
        re.compile(
            r"(?:帳號異常|帳號被盜|帳號遭凍結|重新驗證|解除限制|實名認證"
            r"|點此驗證|立即驗證|重新登入|驗證身分|官方客服"
            r"|客服[\s\S]{0,6}(?:加|私訊|聯絡)[\s\S]{0,6}(?:line|telegram|微信)"
            r"|verify\s+your\s+account|account\s+(?:suspended|locked)"
            r"|click\s+here\s+to\s+(?:verify|claim))",
            re.I,
        ),
    ),
    (
        "adult",
        "成人／色情",
        re.compile(r"(?:外約|包養|裸聊|一夜情|約炮|成人交友|性服務)", re.I),
    ),
    (
        "data_broker",
        "個資代查",
        re.compile(r"(?:查個資|個資代查|徵信|定位找人|查電話|查地址|查前科)", re.I),
    ),
    (
        "secret_leak",
        "憑證／私鑰外洩",
        re.compile(
            r"(?:\b\d{6,12}:[A-Za-z0-9_-]{30,}\b"
            r"|gh[pousr]_[A-Za-z0-9]{20,}"
            r"|sk-[A-Za-z0-9]{20,}"
            r"|AKIA[0-9A-Z]{16}"
            r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
            r"|xox[baprs]-[A-Za-z0-9-]{10,})"
        ),
    ),
]

# 需多個弱訊號才擋（避免正常文章提到投資、加密就被誤擋）
_WEAK_GROUPS = [
    ("investment", [r"投資", r"理財", r"股票", r"期貨", r"外匯", r"翻倍"], 3),
    ("crypto", [r"加密貨幣", r"虛擬貨幣", r"usdt", r"比特幣", r"區塊鏈"], 3),
    ("loan", [r"借款", r"貸款", r"週轉"], 3),
]

_MODE_VALUES = {"block", "warn", "off"}


class ContentBlocked(Exception):
    """內容審核未通過（block 模式）。"""

    def __init__(self, review: dict):
        self.review = review
        super().__init__(_detail(review))


def mode() -> str:
    value = (os.getenv("CONTENT_GUARD_MODE", "block") or "block").strip().lower()
    return value if value in _MODE_VALUES else "block"


def allowed_domains() -> set[str]:
    extra = os.getenv("CONTENT_GUARD_ALLOW_DOMAINS", "")
    domains = set(DEFAULT_ALLOWED_DOMAINS)
    domains.update(d.strip().lower().lstrip(".") for d in extra.split(",") if d.strip())
    return domains


def _host(url: str) -> str:
    parsed = urlparse(url if "://" in url else f"https://{url}")
    host = (parsed.hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _is_allowed_host(host: str) -> bool:
    if not host:
        return True
    for domain in allowed_domains():
        d = domain[4:] if domain.startswith("www.") else domain
        if host == d or host.endswith("." + d):
            return True
    return False


def _urls(text: str) -> list[str]:
    seen, out = set(), []
    for match in _URL_RE.finditer(text or ""):
        url = match.group(0).rstrip(".,;:!?、。")
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


def _external_urls(text: str) -> list[str]:
    return [u for u in _urls(text) if not _is_allowed_host(_host(u))]


def _has_shortener(text: str) -> bool:
    return any(_host(u) in SHORTENER_DOMAINS for u in _urls(text))


def _preview(text: str, limit: int = 240) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())[:limit]


def review(text: str, *, source: str = "", platform: str = "", target: str = "",
           persist: bool = True) -> dict:
    """審核一段即將發佈的文字，回傳結果並（預設）寫入 content_reviews。"""
    text = text or ""
    current_mode = mode()

    if current_mode == "off":
        result = {
            "allowed": True, "blocked": False, "would_block": False,
            "score": 0, "categories": [], "reasons": ["guard disabled"],
            "mode": current_mode, "id": None,
        }
        return result

    score = 0
    categories: list[str] = []
    reasons: list[str] = []

    for category, label, pattern in _STRONG_RULES:
        match = pattern.search(text)
        if match:
            score += 5
            categories.append(category)
            reasons.append(f"{label}（{match.group(0)[:40]}）")

    for category, patterns, threshold in _WEAK_GROUPS:
        hits = [p for p in patterns if re.search(p, text, re.I)]
        if len(hits) >= threshold:
            score += len(hits)
            categories.append(category)
            reasons.append(f"{category} 多個可疑詞：{'、'.join(hits)}")

    external = _external_urls(text)
    if external:
        score += 1
        reasons.append(f"站外連結 {len(external)} 個")
        if _has_shortener(text):
            score += 2
            categories.append("short_link")
            reasons.append("使用短網址")
        if _PROMO_RE.search(text) or _URGENCY_RE.search(text):
            score += 3
            categories.append("promo_external_link")
            reasons.append("站外連結搭配優惠碼／限時話術")

    blocked = bool(score >= 5 or "secret_leak" in categories or
                   "promo_external_link" in categories)
    if current_mode == "warn":
        allowed = True
    else:
        allowed = not blocked

    review_id = None
    if persist:
        review_id = _persist(
            source=source, platform=platform, target=target, text=text,
            allowed=allowed, blocked=blocked, score=score,
            categories=categories, reasons=reasons, current_mode=current_mode,
        )

    result = {
        "allowed": allowed,
        "blocked": blocked and current_mode == "block",
        "would_block": blocked,
        "score": score,
        "categories": sorted(set(categories)),
        "reasons": reasons,
        "mode": current_mode,
        "id": review_id,
    }
    if blocked:
        logger.warning("content guard %s: %s（source=%s platform=%s）",
                       "blocked" if result["blocked"] else "would-block",
                       _detail(result), source, platform)
    return result


def _persist(*, source: str, platform: str, target: str, text: str,
             allowed: bool, blocked: bool, score: int, categories: list[str],
             reasons: list[str], current_mode: str):
    try:
        return execute(
            "INSERT INTO content_reviews "
            "(source, platform, target, text_hash, preview, allowed, blocked, "
            " score, categories, reasons, mode) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [
                (source or "")[:80], (platform or "")[:40], str(target or "")[:120],
                hashlib.sha256(text.encode("utf-8", "replace")).hexdigest(),
                _preview(text),
                1 if allowed else 0, 1 if blocked else 0, int(score),
                json.dumps(sorted(set(categories)), ensure_ascii=False),
                json.dumps(reasons, ensure_ascii=False)[:2000],
                current_mode,
            ],
        )
    except Exception as exc:  # 審核紀錄失敗不應讓發文流程爆掉
        logger.warning("content_reviews persist failed: %s", exc)
        return None


def _detail(result: dict) -> str:
    reasons = result.get("reasons") or []
    return "；".join(reasons)[:180] or f"score={result.get('score', 0)}"


def detail(result: dict) -> str:
    """給 API／log 用的短摘要。"""
    return _detail(result)


def enforce(text: str, *, source: str = "", platform: str = "",
            target: str = "") -> dict:
    """block 模式下未通過就丟 ContentBlocked，否則回傳審核結果。"""
    result = review(text, source=source, platform=platform, target=target)
    if result["blocked"]:
        raise ContentBlocked(result)
    return result


def check(text: str, *, source: str = "manual", platform: str = "",
          target: str = "") -> dict:
    """唯讀檢查（仍會寫入審核紀錄，方便追查手動測試）。"""
    return review(text, source=source, platform=platform, target=target)

"""受眾洞察：把站內行為、分潤點擊、興趣調查與各平台指標收斂成同一份報表。

Phase 0（免金鑰）：
- UTM 來源歸因（寫在 page_views）
- 站內興趣調查（audience_survey，只存聚合欄位與不可逆訪客雜湊）
- 分潤點擊 / 熱門頁 / 來源 / 漏斗

Phase 1（有金鑰才啟用）：
- Telegram：Bot API getChatMemberCount
- YouTube：Data API v3 channels.statistics
- LINE 官方帳號：Messaging API insight（好友數 + 人口統計）

金鑰一律由環境變數提供，資料庫只存平台帳號與每日數字，不存 token。
"""
import hashlib
import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta

import requests as http

from ..database import execute, fetch, fetch_one

logger = logging.getLogger(__name__)

SURVEY_TOPICS = {
    "ai-automation": "AI 自動化 / 工作效率",
    "security": "資安 / 雲端維運",
    "novels": "小說 / 故事",
    "side-income": "副業 / 變現",
    "ecommerce": "電商 / 選物",
    "travel": "旅遊 / 票券",
    "career": "職涯 / 接案",
    "tools": "工具 / 軟體",
    "design": "設計 / 內容創作",
    "health": "保健 / 生活",
}
SURVEY_INTENTS = {
    "read": "想看內容",
    "buy": "想買東西",
    "hire": "想找服務",
    "learn": "想學技能",
    "collab": "想合作",
}
MAX_TOPICS = 5

# 平台目錄：用來在儀表板顯示「哪個平台接什麼、還缺什麼」。
PLATFORM_CATALOG = [
    {"id": "website", "label": "網站（站內）", "kind": "internal", "env": []},
    {"id": "telegram", "label": "Telegram", "kind": "api", "env": ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHANNEL_ID"]},
    {"id": "line", "label": "LINE 官方帳號", "kind": "api", "env": ["LINE_CHANNEL_ACCESS_TOKEN"]},
    {"id": "youtube", "label": "YouTube", "kind": "api", "env": ["YOUTUBE_API_KEY", "YOUTUBE_CHANNEL_ID"]},
    {"id": "instagram", "label": "Instagram", "kind": "manual", "env": ["META_ACCESS_TOKEN", "INSTAGRAM_ACCOUNT_ID"]},
    {"id": "facebook", "label": "Facebook 粉專", "kind": "manual", "env": ["META_ACCESS_TOKEN", "FACEBOOK_PAGE_ID"]},
    {"id": "threads", "label": "Threads", "kind": "manual", "env": ["THREADS_ACCESS_TOKEN"]},
    {"id": "x", "label": "X", "kind": "manual", "env": ["TWITTER_BEARER_TOKEN"]},
    {"id": "dcard", "label": "Dcard", "kind": "manual", "env": []},
    {"id": "momoshop", "label": "momo 點點賺", "kind": "manual", "env": []},
    {"id": "coupang", "label": "Coupang Partners", "kind": "manual", "env": ["COUPANG_ACCESS_KEY", "COUPANG_SECRET_KEY"]},
]

_TG_API = "https://api.telegram.org/bot{token}/{method}"
_YT_API = "https://www.googleapis.com/youtube/v3/channels"
_LINE_API = "https://api.line.me/v2/bot/insight/{path}"


# ---------- 共用 ----------

def _today() -> str:
    return datetime.utcnow().strftime("%Y-%m-%d")


def _safe_json(raw, default=None):
    if not raw:
        return default if default is not None else {}
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return default if default is not None else {}


def visitor_hash(ip: str, user_agent: str = "") -> str:
    """不可逆訪客雜湊：只用來去重與看趨勢，不能還原成 IP。"""
    salt = os.environ.get("SURVEY_HASH_SALT", "lewislunora-survey-v1")
    raw = f"{salt}|{_today()}|{(ip or '')[:80]}|{(user_agent or '')[:200]}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def _clamp_days(days: int, default: int = 30, cap: int = 365) -> int:
    try:
        days = int(days)
    except Exception:
        return default
    return max(1, min(days, cap))


# ---------- 興趣調查 ----------

def record_survey(topics, interest="", intent="", source="", page="", visitor="") -> dict:
    if not isinstance(topics, (list, tuple)):
        topics = []
    cleaned = []
    for t in topics:
        t = str(t).strip()
        if t in SURVEY_TOPICS and t not in cleaned:
            cleaned.append(t)
    cleaned = cleaned[:MAX_TOPICS]
    if not cleaned:
        return {"ok": False, "reason": "no_topic"}
    interest = str(interest or "")[:120]
    intent = str(intent or "").strip()
    if intent and intent not in SURVEY_INTENTS:
        intent = ""
    execute(
        "INSERT INTO audience_survey (topics, interest, intent, source, page, visitor) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [json.dumps(cleaned, ensure_ascii=False), interest,
         intent, str(source or "")[:80], str(page or "")[:300], str(visitor or "")[:40]],
    )
    return {"ok": True, "topics": cleaned}


def survey_summary(days: int = 90) -> dict:
    days = _clamp_days(days, 90)
    rows = fetch(
        "SELECT topics, intent, source FROM audience_survey "
        "WHERE created_at >= datetime('now', ?)",
        [f"-{days} days"],
    )
    topic_counts = {}
    intent_counts = {}
    source_counts = {}
    for r in rows:
        for t in _safe_json(r.get("topics"), []) or []:
            topic_counts[t] = topic_counts.get(t, 0) + 1
        intent = r.get("intent") or ""
        if intent:
            intent_counts[intent] = intent_counts.get(intent, 0) + 1
        src = r.get("source") or "(direct)"
        source_counts[src] = source_counts.get(src, 0) + 1

    def _rows(counts, labels):
        return [
            {"key": k, "label": labels.get(k, k), "count": v}
            for k, v in sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
        ]

    return {
        "days": days,
        "total": len(rows),
        "topics": _rows(topic_counts, SURVEY_TOPICS),
        "intents": _rows(intent_counts, SURVEY_INTENTS),
        "sources": _rows(source_counts, {}),
        "available_topics": [{"key": k, "label": v} for k, v in SURVEY_TOPICS.items()],
        "available_intents": [{"key": k, "label": v} for k, v in SURVEY_INTENTS.items()],
    }


# ---------- 平台帳號與每日指標 ----------

def list_accounts() -> list:
    rows = fetch("SELECT * FROM platform_accounts ORDER BY platform, id")
    out = []
    for r in rows:
        d = dict(r)
        d["config"] = _safe_json(d.pop("config_json", "{}"), {})
        out.append(d)
    return out


def upsert_account(platform: str, handle: str = "", label: str = "", config: dict = None) -> dict:
    platform = str(platform or "").strip().lower()[:40]
    if not platform or not platform.replace("_", "").replace("-", "").isalnum():
        raise ValueError("invalid platform")
    handle = str(handle or "").strip()[:120]
    label = str(label or "").strip()[:120]
    cfg = config if isinstance(config, dict) else {}
    execute(
        "INSERT INTO platform_accounts (platform, handle, label, config_json) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(platform, handle) DO UPDATE SET label=excluded.label, config_json=excluded.config_json",
        [platform, handle, label, json.dumps(cfg, ensure_ascii=False)],
    )
    return {"ok": True, "platform": platform, "handle": handle}


def delete_account(account_id: int) -> bool:
    row = fetch_one("SELECT id FROM platform_accounts WHERE id=?", [account_id])
    if not row:
        return False
    execute("DELETE FROM platform_accounts WHERE id=?", [account_id])
    return True


def _set_account_sync(platform: str, ok: bool, error: str = "") -> None:
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    execute(
        "UPDATE platform_accounts SET status=?, last_sync=?, last_error=? WHERE platform=?",
        ["connected" if ok else "error", now, str(error or "")[:300], platform],
    )


def record_metric(platform: str, day: str = "", followers=0, reach=0, engagement=0,
                  clicks=0, revenue_cents=0, extra: dict = None, source: str = "manual") -> dict:
    platform = str(platform or "").strip().lower()[:40]
    if not platform:
        raise ValueError("platform required")
    day = str(day or _today())[:10]
    try:
        datetime.strptime(day, "%Y-%m-%d")
    except Exception:
        day = _today()

    def _int(v):
        try:
            return max(0, int(v or 0))
        except Exception:
            return 0

    execute(
        "INSERT INTO platform_metrics_daily "
        "(platform, day, followers, reach, engagement, clicks, revenue_cents, extra_json, source) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(platform, day) DO UPDATE SET "
        "followers=excluded.followers, reach=excluded.reach, engagement=excluded.engagement, "
        "clicks=excluded.clicks, revenue_cents=excluded.revenue_cents, "
        "extra_json=excluded.extra_json, source=excluded.source",
        [platform, day, _int(followers), _int(reach), _int(engagement),
         _int(clicks), _int(revenue_cents), json.dumps(extra or {}, ensure_ascii=False),
         str(source or "manual")[:30]],
    )
    return {"ok": True, "platform": platform, "day": day}


def latest_metrics() -> list:
    rows = fetch(
        "SELECT m.* FROM platform_metrics_daily m "
        "JOIN (SELECT platform, MAX(day) AS d FROM platform_metrics_daily GROUP BY platform) x "
        "ON m.platform=x.platform AND m.day=x.d ORDER BY m.platform"
    )
    out = []
    for r in rows:
        d = dict(r)
        d["extra"] = _safe_json(d.pop("extra_json", "{}"), {})
        out.append(d)
    return out


def metrics_history(platform: str, days: int = 30) -> list:
    days = _clamp_days(days)
    rows = fetch(
        "SELECT day, followers, reach, engagement, clicks FROM platform_metrics_daily "
        "WHERE platform=? AND day >= date('now', ?) ORDER BY day",
        [platform, f"-{days} days"],
    )
    return [dict(r) for r in rows]


# ---------- 平台連接器 ----------

def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def _first_account(platform: str) -> dict:
    row = fetch_one("SELECT * FROM platform_accounts WHERE platform=? ORDER BY id LIMIT 1", [platform])
    if not row:
        return {}
    d = dict(row)
    d["config"] = _safe_json(d.pop("config_json", "{}"), {})
    return d


def _refresh_telegram() -> dict:
    token = _env("TELEGRAM_BOT_TOKEN")
    account = _first_account("telegram")
    chat_id = (_env("TELEGRAM_CHANNEL_ID")
               or account.get("config", {}).get("chat_id")
               or account.get("handle")
               or "")
    if not token or not chat_id:
        return {"platform": "telegram", "ok": False, "skipped": True, "reason": "not_configured"}
    try:
        r = http.get(_TG_API.format(token=token, method="getChatMemberCount"),
                     params={"chat_id": chat_id}, timeout=8)
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(str(data.get("description") or "telegram error")[:200])
        count = int(data.get("result") or 0)
        record_metric("telegram", followers=count, source="api",
                      extra={"chat_id": chat_id})
        _set_account_sync("telegram", True)
        return {"platform": "telegram", "ok": True, "followers": count}
    except Exception as e:
        logger.warning(f"telegram insights failed: {e}")
        _set_account_sync("telegram", False, str(e))
        return {"platform": "telegram", "ok": False, "error": str(e)[:200]}


def _refresh_youtube() -> dict:
    key = _env("YOUTUBE_API_KEY")
    account = _first_account("youtube")
    channel = (_env("YOUTUBE_CHANNEL_ID")
               or account.get("config", {}).get("channel_id")
               or account.get("handle")
               or "")
    if not key or not channel:
        return {"platform": "youtube", "ok": False, "skipped": True, "reason": "not_configured"}
    try:
        params = {"part": "statistics", "key": key}
        if channel.startswith("@"):
            params["forHandle"] = channel[1:]
        else:
            params["id"] = channel
        r = http.get(_YT_API, params=params, timeout=8)
        data = r.json()
        items = data.get("items") or []
        if not items:
            raise RuntimeError(str(data.get("error", {}).get("message") or "channel not found")[:200])
        stats = items[0].get("statistics", {})
        record_metric(
            "youtube",
            followers=stats.get("subscriberCount", 0),
            reach=stats.get("viewCount", 0),
            engagement=stats.get("videoCount", 0),
            source="api",
            extra={"channel_id": items[0].get("id", ""), "title": items[0].get("snippet", {}).get("title", "")},
        )
        _set_account_sync("youtube", True)
        return {"platform": "youtube", "ok": True,
                "followers": int(stats.get("subscriberCount", 0) or 0),
                "views": int(stats.get("viewCount", 0) or 0)}
    except Exception as e:
        logger.warning(f"youtube insights failed: {e}")
        _set_account_sync("youtube", False, str(e))
        return {"platform": "youtube", "ok": False, "error": str(e)[:200]}


def _refresh_line() -> dict:
    token = _env("LINE_CHANNEL_ACCESS_TOKEN")
    if not token:
        return {"platform": "line", "ok": False, "skipped": True, "reason": "not_configured"}
    headers = {"Authorization": f"Bearer {token}"}
    try:
        followers = 0
        try:
            r = http.get(_LINE_API.format(path="followers"), headers=headers, timeout=8)
            if r.ok:
                followers = int((r.json() or {}).get("followers") or 0)
        except Exception as e:
            logger.info(f"line followers unavailable: {e}")
        extra = {}
        try:
            d = http.get(_LINE_API.format(path="demographic"), headers=headers, timeout=8)
            if d.ok:
                extra["demographic"] = d.json()
        except Exception as e:
            logger.info(f"line demographic unavailable: {e}")
        record_metric("line", followers=followers, source="api", extra=extra)
        _set_account_sync("line", True)
        return {"platform": "line", "ok": True, "followers": followers,
                "demographic": bool(extra.get("demographic"))}
    except Exception as e:
        logger.warning(f"line insights failed: {e}")
        _set_account_sync("line", False, str(e))
        return {"platform": "line", "ok": False, "error": str(e)[:200]}


def snapshot_site_metrics(days: int = 30) -> dict:
    """把站內每日流量／分潤點擊寫進 platform_metrics_daily（platform=website）。

    每次都回補最近 N 天，所以 Render 休眠或錯過排程也不會留下空洞。
    外部平台的歷史數字 API 多半不給，只能從今天開始逐日累積。
    """
    days = _clamp_days(days)
    since = f"-{days} days"
    pv_rows = fetch(
        "SELECT substr(visited_at, 1, 10) AS day, COUNT(*) AS pv, "
        "COUNT(DISTINCT ip) AS visitors FROM page_views "
        "WHERE visited_at >= datetime('now', ?) GROUP BY day ORDER BY day",
        [since],
    )
    aff_rows = fetch(
        "SELECT substr(clicked_at, 1, 10) AS day, COUNT(*) AS clicks, "
        "COUNT(DISTINCT ip) AS visitors FROM affiliate_clicks "
        "WHERE clicked_at >= datetime('now', ?) GROUP BY day",
        [since],
    )
    aff_by_day = {r["day"]: r for r in aff_rows}
    recorded = 0
    seen = set()
    for r in pv_rows:
        day = r["day"]
        a = aff_by_day.get(day, {})
        record_metric(
            "website", day,
            followers=0,
            reach=r["pv"],
            engagement=r["visitors"],
            clicks=a.get("clicks", 0),
            source="internal",
            extra={"affiliate_visitors": a.get("visitors", 0)},
        )
        seen.add(day)
        recorded += 1
    today = _today()
    if today not in seen:
        a = aff_by_day.get(today, {})
        record_metric("website", today, reach=0, engagement=0,
                      clicks=a.get("clicks", 0), source="internal")
        recorded += 1
    return {"days": days, "rows": recorded}


def refresh_all() -> dict:
    """跑一輪站內快照 + 所有已設定的連接器；缺金鑰的平台回 skipped，不視為失敗。"""
    try:
        snap = snapshot_site_metrics(days=30)
        site = {"platform": "website", "ok": True, **snap}
    except Exception as e:
        logger.warning(f"site snapshot failed: {e}")
        site = {"platform": "website", "ok": False, "error": str(e)[:200]}
    results = [site, _refresh_telegram(), _refresh_youtube(), _refresh_line()]
    return {
        "results": results,
        "ok": [r["platform"] for r in results if r.get("ok")],
        "skipped": [r["platform"] for r in results if r.get("skipped")],
        "failed": [r["platform"] for r in results if not r.get("ok") and not r.get("skipped")],
    }


_last_auto_refresh = 0.0
_auto_lock = threading.Lock()


def auto_refresh(min_interval_seconds: int = 6 * 3600) -> dict:
    """排程用：最多每 6 小時跑一次，避免冷啟動或重複 hook 打爆平台 API。"""
    global _last_auto_refresh
    now = time.time()
    with _auto_lock:
        if now - _last_auto_refresh < min_interval_seconds:
            return {"skipped": True, "reason": "recently_refreshed"}
        _last_auto_refresh = now
    return refresh_all()


def auto_refresh_async() -> None:
    threading.Thread(target=auto_refresh, daemon=True, name="platform-insights").start()


def platform_status() -> list:
    """平台清單 + 金鑰是否齊備（只回布林，不外洩值）+ 最新指標。"""
    latest = {m["platform"]: m for m in latest_metrics()}
    accounts = {}
    for a in list_accounts():
        accounts.setdefault(a["platform"], a)
    out = []
    for p in PLATFORM_CATALOG:
        pid = p["id"]
        env_ready = all(bool(_env(e)) for e in p["env"]) if p["env"] else True
        acct = accounts.get(pid)
        metric = latest.get(pid)
        out.append({
            "id": pid,
            "label": p["label"],
            "kind": p["kind"],
            "env_vars": p["env"],
            "env_ready": env_ready,
            "configured": env_ready if p["kind"] == "api" else bool(acct or metric),
            "account": acct,
            "latest": metric,
        })
    return out


# ---------- 受眾總覽 ----------

def _domain(url: str) -> str:
    try:
        from urllib.parse import urlparse
        host = urlparse(url if "://" in url else f"//{url}").hostname or ""
        return host.lower().replace("www.", "")
    except Exception:
        return ""


def audience_overview(days: int = 30) -> dict:
    days = _clamp_days(days)
    since = f"-{days} days"

    site_daily = fetch(
        "SELECT substr(visited_at, 1, 10) AS day, COUNT(*) AS pv, "
        "COUNT(DISTINCT ip) AS visitors FROM page_views "
        "WHERE visited_at >= datetime('now', ?) GROUP BY day ORDER BY day",
        [since],
    )
    totals = fetch_one(
        "SELECT COUNT(*) AS pv, COUNT(DISTINCT ip) AS visitors, "
        "COUNT(DISTINCT substr(visited_at, 1, 10)) AS active_days FROM page_views "
        "WHERE visited_at >= datetime('now', ?)",
        [since],
    ) or {}

    sources = fetch(
        "SELECT CASE WHEN utm_source != '' THEN utm_source ELSE '(direct)' END AS source, "
        "COUNT(*) AS pv, COUNT(DISTINCT ip) AS visitors FROM page_views "
        "WHERE visited_at >= datetime('now', ?) GROUP BY source ORDER BY pv DESC LIMIT 20",
        [since],
    )
    mediums = fetch(
        "SELECT utm_medium AS medium, COUNT(*) AS pv FROM page_views "
        "WHERE visited_at >= datetime('now', ?) AND utm_medium != '' "
        "GROUP BY utm_medium ORDER BY pv DESC LIMIT 15",
        [since],
    )
    campaigns = fetch(
        "SELECT utm_campaign AS campaign, COUNT(*) AS pv FROM page_views "
        "WHERE visited_at >= datetime('now', ?) AND utm_campaign != '' "
        "GROUP BY utm_campaign ORDER BY pv DESC LIMIT 15",
        [since],
    )
    ref_rows = fetch(
        "SELECT referrer, COUNT(*) AS pv FROM page_views "
        "WHERE visited_at >= datetime('now', ?) AND referrer != '' "
        "GROUP BY referrer ORDER BY pv DESC LIMIT 50",
        [since],
    )
    ref_counts = {}
    for r in ref_rows:
        dom = _domain(r["referrer"]) or "(unknown)"
        ref_counts[dom] = ref_counts.get(dom, 0) + int(r["pv"])
    referrers = [{"domain": k, "pv": v}
                 for k, v in sorted(ref_counts.items(), key=lambda kv: kv[1], reverse=True)[:15]]

    top_pages = fetch(
        "SELECT page, COUNT(*) AS pv, COUNT(DISTINCT ip) AS visitors FROM page_views "
        "WHERE visited_at >= datetime('now', ?) GROUP BY page ORDER BY pv DESC LIMIT 15",
        [since],
    )
    countries = fetch(
        "SELECT country, COUNT(*) AS pv FROM page_views "
        "WHERE visited_at >= datetime('now', ?) AND country != '' "
        "GROUP BY country ORDER BY pv DESC LIMIT 10",
        [since],
    )

    aff_by_program = fetch(
        "SELECT program, COUNT(*) AS clicks, COUNT(DISTINCT ip) AS visitors FROM affiliate_clicks "
        "WHERE clicked_at >= datetime('now', ?) GROUP BY program ORDER BY clicks DESC",
        [since],
    )
    aff_by_campaign = fetch(
        "SELECT campaign, COUNT(*) AS clicks FROM affiliate_clicks "
        "WHERE clicked_at >= datetime('now', ?) AND campaign != '' "
        "GROUP BY campaign ORDER BY clicks DESC LIMIT 15",
        [since],
    )
    aff_total = fetch_one(
        "SELECT COUNT(*) AS clicks FROM affiliate_clicks WHERE clicked_at >= datetime('now', ?)",
        [since],
    ) or {}

    survey = survey_summary(days=days)
    platforms = platform_status()

    total_pv = int(totals.get("pv") or 0)
    scores = []
    for s in sources:
        pv = int(s.get("pv") or 0)
        scores.append({
            "source": s.get("source"),
            "pv": pv,
            "visitors": int(s.get("visitors") or 0),
            "share": round((pv / total_pv * 100) if total_pv else 0, 1),
        })

    return {
        "days": days,
        "generated_at": datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"),
        "site": {
            "pv": total_pv,
            "visitors": int(totals.get("visitors") or 0),
            "active_days": int(totals.get("active_days") or 0),
            "daily": [dict(r) for r in site_daily],
        },
        "sources": [dict(r) for r in sources],
        "mediums": [dict(r) for r in mediums],
        "campaigns": [dict(r) for r in campaigns],
        "referrers": referrers,
        "top_pages": [dict(r) for r in top_pages],
        "countries": [dict(r) for r in countries],
        "affiliate": {
            "clicks": int(aff_total.get("clicks") or 0),
            "programs": [dict(r) for r in aff_by_program],
            "campaigns": [dict(r) for r in aff_by_campaign],
        },
        "survey": survey,
        "platforms": platforms,
        "funnel": {
            "page_views": total_pv,
            "affiliate_clicks": int(aff_total.get("clicks") or 0),
            "survey_responses": survey["total"],
        },
        "interest_index": scores,
        "notes": [
            "interest_index 目前只能用站內來源佔比推估；等平台指標（觸及/互動/追蹤）累積後，"
            "再依 0.3×互動率 + 0.3×導流率 + 0.4×轉換率 重新計算。",
            "樣本數小於 100 次瀏覽時，任何比例都只能當方向，不要當結論。",
        ],
    }

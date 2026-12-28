import os
import json
import hashlib
import hmac
import re
import secrets
import threading
import time
import logging
import urllib.parse
from datetime import datetime, timedelta
from fastapi import FastAPI, HTTPException, Request, UploadFile, File, Form
from fastapi.responses import HTMLResponse, JSONResponse, Response, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import Optional

logger = logging.getLogger(__name__)

from ..database import init_db, execute, fetch, fetch_one
from student_platform.database import StudentDatabase
from student_platform.routes import router as student_router
from ..scheduler import ContentScheduler
from ..ai.generator import ai_generator
from ..platforms.telegram_connector import TelegramConnector
from ..platforms.line_connector import LineConnector
from ..platforms.facebook_connector import FacebookConnector
from ..platforms.twitter_connector import TwitterConnector
from ..platforms.instagram_connector import InstagramConnector
from ..platforms.browser_automation import ThreadsConnector, DcardConnector, XiaohongshuConnector
from ..config import (
    PLATFORMS, DATA_DIR, DOCS_DIR, DATABASE_BACKUP_PATH,
    TELEGRAM_BOT_TOKEN, LINE_NOTIFY_TOKEN,
    LINE_CHANNEL_ACCESS_TOKEN, FACEBOOK_PAGE_TOKEN, INSTAGRAM_ACCESS_TOKEN,
    INDEXNOW_KEY,
)
from ..services.email_service import send_contact_email, is_configured as smtp_configured
from ..services.notification_service import notify_owner_async, send_telegram_notification
from ..services import platform_webhooks, content_guard
from ..services.social_auth import (
    is_configured, configured_providers, authorize_url, exchange_and_profile,
    verify_telegram, encode_next, decode_next, PROVIDER_LABELS, TELEGRAM_BOT_USERNAME,
    missing_oauth_env, OAUTH_ENV, oauth_credentials, _allowed_next,
)
from ..services.openclaw_agent import (
    _handle_command as openclaw_handle,
    wants_capabilities as openclaw_wants_capabilities,
    process_voice as openclaw_voice,
    route_natural_language as openclaw_route,
)
from ..services import telegram_policy as tg_policy
from ..services import bot_learning as tg_learning
from ..services import natural_reply
from ..services import chatops
from ..services.knowledge_base import get_kb_reply, get_pending, auto_learn
from ..services.analytics import track_async, summary as analytics_summary
from ..services import platform_insights as insights
from ..services.story_generator import AIStoryGenerator
from ..services.serial_novel import SerialNovelEngine, free_chapter_limit
from ..services import ai_tools, personal_tools as personal
from ..services import phone_auth

app = FastAPI(
    title="翔川 Neo｜曜科技 行銷自動化系統",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://lewislunora.github.io",
        "https://lewislunora.onrender.com",
    ],
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(student_router)


_BACKUP_PATHS = ("/data/db_backup.json", "/data/test_backup.json")


@app.middleware("http")
async def _guard_backup_downloads(request: Request, call_next):
    """備份檔預設不公開。

    設定 BACKUP_PULL_TOKEN 後，只有帶正確 X-Backup-Token 的請求（GitHub
    Actions 備份 job）能下載；未設定時仍允許讀取，但檔案本身已只含公開內容。
    """
    if request.url.path.rstrip("/").lower() in _BACKUP_PATHS:
        expected = os.getenv("BACKUP_PULL_TOKEN", "")
        if expected:
            got = request.headers.get("x-backup-token", "")
            if not hmac.compare_digest(got, expected):
                return JSONResponse({"detail": "Not found"}, status_code=404)
    return await call_next(request)


scheduler = ContentScheduler()

connectors = {}


# 諮詢表單頻率限制：ip -> 上次成功送出的時間戳
_contact_hits = {}
# 公開自然聊天：匿名 IP 每分鐘最多 12 則，避免 LLM 成本被刷爆
_assistant_hits = {}


def _rate_limited(store, key, limit: int, window: int = 60) -> bool:
    """簡易滑動窗口頻率限制；順便清掉過期 key，避免記憶體無限長。"""
    now = time.time()
    hits = [t for t in store.get(key, []) if now - t < window]
    if len(hits) >= limit:
        store[key] = hits
        return True
    hits.append(now)
    store[key] = hits
    if len(store) > 1000:
        for old in list(store)[:500]:
            store.pop(old, None)
    return False


def _is_user_input_spam(text: str) -> bool:
    """統一防垃圾：所有使用者輸入入口共用。
    1) platform_webhooks 規則：俄語字母、裸聊/博彩/個資等垃圾關鍵字
    2) 示範/測試網域字樣（test/example/測試）——開發殘留與 bot 常使用
    """
    if not text:
        return False
    if platform_webhooks._is_spam(text):
        return True
    lowered = text.lower()
    for bad in ("test", "example.com", "test.com", "測試", "试用", "проб", "база"):
        if bad in lowered:
            return True
    return False


def get_connectors(account_id=None):
    if account_id:
        acct = fetch_one("SELECT * FROM accounts WHERE id=?", [account_id])
        if not acct:
            raise HTTPException(404, "Account not found")
        creds = json.loads(acct["credentials"])
        return _build_connector(acct["platform"], creds)
    return connectors


def _build_connector(platform, creds):
    mapping = {
        "telegram": TelegramConnector,
        "line": LineConnector,
        "facebook": FacebookConnector,
        "twitter": TwitterConnector,
        "instagram": InstagramConnector,
        "threads": ThreadsConnector,
        "dcard": DcardConnector,
        "xiaohongshu": XiaohongshuConnector,
    }
    cls = mapping.get(platform)
    if not cls:
        raise HTTPException(400, f"Unsupported platform: {platform}")
    return cls(creds)


def _sync_scheduler_connectors():
    """從環境變數與資料庫帳號建立 connectors，註冊進 scheduler。

    讓排程發佈（scheduler._publish）能真正送到各平台：
    1. 環境變數提供預設（Telegram / Facebook / LINE）
    2. 資料庫 accounts 表中 enabled=1 的帳號覆蓋
    """
    built = {}
    if TELEGRAM_BOT_TOKEN:
        built.setdefault("telegram", TelegramConnector({
            "bot_token": TELEGRAM_BOT_TOKEN,
            "chat_id": os.getenv("TELEGRAM_CHAT_ID", ""),
        }))
    if FACEBOOK_PAGE_TOKEN:
        built.setdefault("facebook", FacebookConnector({"page_token": FACEBOOK_PAGE_TOKEN}))
    if LINE_CHANNEL_ACCESS_TOKEN:
        built.setdefault("line", LineConnector({"access_token": LINE_CHANNEL_ACCESS_TOKEN}))
    if INSTAGRAM_ACCESS_TOKEN:
        built.setdefault("instagram", InstagramConnector({"access_token": INSTAGRAM_ACCESS_TOKEN}))

    try:
        rows = fetch("SELECT * FROM accounts WHERE enabled=1")
        for acct in rows:
            try:
                creds = json.loads(acct["credentials"] or "{}")
                if not isinstance(creds, dict) or not any(str(v).strip() for v in creds.values()):
                    continue
                built[acct["platform"]] = _build_connector(acct["platform"], creds)
            except Exception as e:
                logger.error(f"Connector build failed ({acct['platform']}): {e}")
    except Exception as e:
        logger.error(f"Sync connectors (accounts) failed: {e}")

    scheduler.connectors = built
    connectors.clear()
    connectors.update(built)
    logger.info(f"Connectors synced: {sorted(built)}")
    return built


class ContentCreate(BaseModel):
    title: str
    body: str
    platforms: list
    scheduled_at: Optional[str] = None
    language: str = "zh-TW"
    category: str = ""
    media_urls: list = []


class ScheduleCreate(BaseModel):
    content_id: int
    platforms: list
    scheduled_at: str


class KBEntryCreate(BaseModel):
    keywords: list[str]
    answer: str
    language: str = "zh-TW"


class AIGenerateRequest(BaseModel):
    template: str = "社群貼文"
    variables: dict = {}


class StoryRequest(BaseModel):
    action: str = "short_drama"
    theme: str = ""
    tone: str = "狗血反转"
    char_count: int = 2
    length: str = "60秒"
    style: str = "AI 奇幻"
    script: str = ""


class NovelCreateRequest(BaseModel):
    title: str
    summary: str = ""
    genre: str = "玄幻"


class NovelReadRequest(BaseModel):
    novel_id: int
    chapter_no: int = 0


class NovelListRequest(BaseModel):
    detail: bool = False


class AccountCreate(BaseModel):
    platform: str
    label: str = ""
    credentials: dict = {}


@app.on_event("startup")
def startup():
    init_db()
    # 站內金庫要在建立 connectors 之前套用，讓畫面上改的金鑰立刻生效。
    try:
        from ..services import vault
        if vault.configured():
            vault.hydrate_env()
    except Exception as e:
        logger.warning("vault hydrate skipped: %s", e)
    chatops.init_tables()
    StudentDatabase.init_db()
    _sync_scheduler_connectors()
    # 到期的 Telegram 提醒由既有排程迴圈送出（約每分鐘一次）。
    if not any(name == "reminders" for _, name, _ in scheduler.hooks):
        scheduler.add_hook(1, "reminders", lambda: personal.dispatch_due())
    # 受眾指標自動累積：啟動先抓一次，之後每 6 小時一次（站內每日快照會回補）。
    if not any(name == "platform_metrics" for _, name, _ in scheduler.hooks):
        scheduler.add_hook(360, "platform_metrics", insights.auto_refresh)
    if not os.getenv("DISABLE_INSIGHTS_AUTOREFRESH"):
        insights.auto_refresh_async()
    scheduler.start()
    # Render 磁碟是臨時的：每次重啟 govdata 目錄都會歸零，啟動時自動補回。
    if os.getenv("RENDER") or os.getenv("GOVDATA_AUTOSEED"):
        try:
            from ..services.govdata import ensure_catalog
            ensure_catalog()
        except Exception:
            pass
    try:
        import requests as http
        # 僅在正式部署環境（有 RENDER_EXTERNAL_URL）才設定 Telegram webhook，
        # 避免本機啟動 server / 跑測試時把 bot 的 webhook 搶指到 localhost。
        base = os.getenv("RENDER_EXTERNAL_URL", "")
        webhook_secret = os.getenv("TELEGRAM_WEBHOOK_SECRET", "")
        if base and TELEGRAM_BOT_TOKEN and webhook_secret:
            webhook_url = f"{base}/api/telegram/webhook"
            http.post(
                f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/setWebhook",
                json={
                    "url": webhook_url,
                    "secret_token": webhook_secret,
                    "allowed_updates": ["message", "channel_post"],
                },
                timeout=10,
            )
        elif base and TELEGRAM_BOT_TOKEN:
            logger.warning("TELEGRAM_WEBHOOK_SECRET 未設定，略過 setWebhook（webhook 端點將拒絕所有請求）")
    except Exception:
        pass


@app.on_event("shutdown")
def shutdown():
    scheduler.stop()


@app.get("/api/status")
def status():
    from ..services.email_service import channel_summary
    return {
        "ai_available": ai_generator.is_available(),
        "smtp_configured": smtp_configured(),
        "email_channel": channel_summary(),
        "telegram_bot_token_set": bool(TELEGRAM_BOT_TOKEN),
        "line_notify_configured": bool(LINE_NOTIFY_TOKEN),
        "platform_webhooks": platform_webhooks.status(),
        "database_type": "sqlite",
        "scheduler": scheduler.get_status_summary(),
        "auto_engine": scheduler.auto_status(),
        "platforms": {k: (k in scheduler.connectors) for k in PLATFORMS},
        "build_fingerprint": "natural-chat-2026-11-28e",
    }


@app.get("/api/health")
@app.get("/healthz")
def health():
    """輕量保活端點：不查 DB、不觸發排程，供外部 keep-alive ping 使用。"""
    return {"status": "ok", "ts": int(time.time())}


@app.get("/api/notify/test")
def notify_test(request: Request):
    """Synchronously test all notification channels and report results."""
    _require_admin(request)
    from ..services import notification_service
    from ..services.email_service import channel_summary
    results = {
        "telegram": notification_service._send_telegram(
            "✅ [測試] 翔川 Neo 即時通知測試 — Telegram 管道正常"
        ),
        "line": notification_service._send_line_notify(
            "✅ [測試] 翔川 Neo 即時通知測試 — LINE 管道正常"
        ),
        "email": notification_service._send_email(
            "✅ [測試] 翔川 Neo 即時通知",
            "這是翔川 Neo 即時通知系統的測試信件。收到代表 Email 管道正常。"
        ),
    }
    return {
        "results": results,
        "email_channel": channel_summary(),
        "line_notify_configured": bool(LINE_NOTIFY_TOKEN),
        "smtp_configured": smtp_configured(),
    }


@app.get("/api/openclaw")
def openclaw_info():
    import requests as http
    info = {"bot_username": "ailunora_bot", "bot_link": "https://t.me/ailunora_bot"}
    try:
        r = http.get(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getMe", timeout=5)
        if r.ok:
            d = r.json()
            if d.get("ok") and d.get("result", {}).get("username"):
                info["bot_username"] = d["result"]["username"]
                info["bot_link"] = f"https://t.me/{d['result']['username']}"
    except Exception:
        pass
    return {"status": "ok", "data": info}


@app.post("/api/analytics/track")
async def analytics_track(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    page = str(body.get("page", "/"))[:500]
    ref = str(body.get("ref", ""))[:500]
    utm = body.get("utm") if isinstance(body.get("utm"), dict) else None
    ua = request.headers.get("user-agent", "")
    ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "") or ""
    ip = ip.split(",")[0].strip()
    track_async(page, ref, ua, ip, utm)
    return {"ok": True}


@app.get("/api/analytics/summary")
def analytics_summary_endpoint(since: int = 24):
    return analytics_summary(since_hours=since)


@app.get("/api/analytics/daily")
def analytics_daily(days: int = 7):
    """每日 PV 序列：近 N 天的每日總計，供儀表板與 AI tuner 用。"""
    days = max(1, min(days, 90))
    rows = fetch(
        "SELECT substr(visited_at, 1, 10) AS day, COUNT(*) AS c FROM page_views "
        "WHERE visited_at >= datetime('now', ?) GROUP BY day ORDER BY day DESC LIMIT ?",
        [f"-{days} days", days],
    )
    days_list = [{"day": r["day"], "pv": r["c"]} for r in rows]
    return {
        "days": list(reversed(days_list)),
        "total": sum(r["pv"] for r in days_list),
        "days_requested": days,
        "since_hours": days * 24,
    }


@app.get("/api/analytics/top-pages")
def analytics_top_pages(days: int = 30):
    """熱門頁排名：近 N 天的訪客最多的頁面。"""
    rows = fetch(
        "SELECT page, COUNT(*) AS c FROM page_views "
        "WHERE visited_at >= datetime('now', ?) GROUP BY page ORDER BY c DESC LIMIT 10",
        [f"-{days} days"],
    )
    return {"pages": [{"page": r["page"], "pv": r["c"]} for r in rows], "days_requested": days}


# ---------- 分潤追蹤 ----------
@app.post("/api/analytics/affiliate-click")
async def analytics_affiliate_click(request: Request):
    """記錄一次聯盟連結點擊。前端 affiliate-beacon.js 跨域送回。"""
    try:
        body = await request.json()
    except Exception:
        body = {}
    program = str(body.get("program", ""))[:60]
    if not program or not re.match(r"^[a-z0-9_-]+$", program, re.I):
        return {"ok": False}
    page = str(body.get("page", "/"))[:300]
    ref = str(body.get("ref", ""))[:500]
    campaign = str(body.get("campaign", ""))[:60]
    ua = request.headers.get("user-agent", "")
    ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "") or ""
    ip = ip.split(",")[0].strip()
    try:
        execute(
            "INSERT INTO affiliate_clicks (program, campaign, page, referrer, user_agent, ip) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [program, campaign, page, ref, ua[:500], ip],
        )
    except Exception as e:
        logger.warning(f"affiliate_click insert failed: {e}")
    return {"ok": True}


@app.get("/api/analytics/affiliate-summary")
def analytics_affiliate_summary(since: int = 24 * 30):
    """分潤報表：各程式點擊數、獨立 IP、最近點擊時間。管理員用。"""
    cutoff = (datetime.utcnow() - timedelta(hours=since)).strftime("%Y-%m-%d %H:%M:%S")
    try:
        rows = fetch(
            "SELECT program, COUNT(*) AS clicks, COUNT(DISTINCT ip) AS unique_ips, "
            "MAX(clicked_at) AS last_click "
            "FROM affiliate_clicks WHERE clicked_at >= ? "
            "GROUP BY program ORDER BY clicks DESC",
            [cutoff],
        )
        return {"since_hours": since, "items": rows or []}
    except Exception as e:
        logger.warning(f"affiliate summary failed: {e}")
        return {"since_hours": since, "items": []}


# ---------- 分潤選物（全球電商聯盟） ----------
_AFFILIATE_CATALOG_PATH = DOCS_DIR / "data" / "affiliate-programs.json"
_AFFILIATE_PROGRAM_RE = re.compile(r"^[a-z0-9_-]{1,60}$")


def _load_affiliate_shop() -> dict:
    row = fetch_one("SELECT value FROM site_settings WHERE key='affiliate_shop'")
    if row and row.get("value"):
        try:
            data = json.loads(row["value"])
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _load_affiliate_catalog() -> dict:
    try:
        data = json.loads(_AFFILIATE_CATALOG_PATH.read_text("utf-8"))
        return data if isinstance(data, dict) else {"programs": []}
    except Exception as e:
        logger.warning(f"affiliate catalog unavailable: {e}")
        return {"programs": []}


def _valid_affiliate_url(url: str) -> bool:
    from urllib.parse import urlparse
    url = (url or "").strip()
    if not url or "_FILL_" in url or url.startswith("_FILL"):
        return False
    try:
        p = urlparse(url)
    except Exception:
        return False
    return p.scheme in ("http", "https") and bool(p.netloc)


def _affiliate_program_config(program_id: str) -> dict:
    programs = _load_affiliate_shop().get("programs") or {}
    if not isinstance(programs, dict):
        return {}
    cfg = programs.get(program_id)
    return cfg if isinstance(cfg, dict) else {}


def _is_partnered(cfg: dict) -> bool:
    return bool(cfg.get("enabled", True)) and _valid_affiliate_url(str(cfg.get("link") or ""))


@app.get("/api/affiliate/shop")
def affiliate_shop():
    """公開的分潤選物資料：平台目錄 + 已合作的追蹤連結 + 精選商品。"""
    catalog = _load_affiliate_catalog()
    shop = _load_affiliate_shop()
    items = []
    partnered = 0
    for p in catalog.get("programs", []):
        if not isinstance(p, dict) or not p.get("id"):
            continue
        pid = p["id"]
        cfg = _affiliate_program_config(pid)
        ok = _is_partnered(cfg)
        partnered += 1 if ok else 0
        item = dict(p)
        item["partnered"] = ok
        item["href"] = f"/go/{pid}" if ok else str(p.get("homepage") or "")
        item["note"] = str(cfg.get("note") or "")[:200]
        items.append(item)

    featured = []
    for f in shop.get("featured") or []:
        if not isinstance(f, dict) or not f.get("enabled", True):
            continue
        if not _is_partnered(_affiliate_program_config(str(f.get("program") or ""))):
            continue
        if not _valid_affiliate_url(str(f.get("url") or "")):
            continue
        featured.append({
            "program": f.get("program"),
            "title": str(f.get("title") or "")[:120],
            "price": str(f.get("price") or "")[:40],
            "note": str(f.get("note") or "")[:160],
            "image": str(f.get("image") or "")[:500],
            "href": str(f["url"]).strip(),
        })

    return {
        "programs": items,
        "featured": featured[:24],
        "partnered_count": partnered,
        "updated_at": shop.get("updated_at", ""),
        "disclosure": "部分連結為聯盟連結：你透過連結購買時，本站可能獲得小額回饋，價格不變。",
    }


@app.get("/go/{program}")
def affiliate_go(program: str, request: Request, c: str = ""):
    """把 /go/<平台> 導到後台設定的聯盟網址，並在伺服器端記錄點擊。

    只會轉向由管理員設定的 http(s) 網址，沒有開放轉址風險。
    """
    from urllib.parse import urlparse
    if not _AFFILIATE_PROGRAM_RE.match(program):
        raise HTTPException(404, "找不到此推廣連結")
    cfg = _affiliate_program_config(program)
    url = str(cfg.get("link") or "").strip()
    if not _is_partnered(cfg) or not _valid_affiliate_url(url):
        catalog = {p.get("id"): p for p in _load_affiliate_catalog().get("programs", []) if isinstance(p, dict)}
        fallback = str((catalog.get(program) or {}).get("homepage") or "").strip()
        if not _valid_affiliate_url(fallback):
            raise HTTPException(404, "此推廣連結尚未設定")
        return RedirectResponse(fallback, status_code=302, headers={"X-Robots-Tag": "noindex"})

    ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "") or ""
    ip = ip.split(",")[0].strip()
    referer = request.headers.get("referer", "")
    page = ""
    try:
        parsed = urlparse(referer)
        page = (parsed.path or "/") + (("?" + parsed.query) if parsed.query else "")
    except Exception:
        page = ""
    try:
        execute(
            "INSERT INTO affiliate_clicks (program, campaign, page, referrer, user_agent, ip) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [program, c[:60], page[:300], referer[:500],
             request.headers.get("user-agent", "")[:500], ip],
        )
    except Exception as e:
        logger.warning(f"affiliate_go insert failed: {e}")
    return RedirectResponse(url, status_code=302, headers={"X-Robots-Tag": "noindex"})


@app.get("/api/affiliate/stats")
def affiliate_stats(request: Request, days: int = 30):
    """分潤報表（管理員）：各平台／活動點擊、來源頁與最近點擊。"""
    _require_admin(request)
    days = max(1, min(days, 365))
    since = f"-{days} days"
    try:
        by_program = fetch(
            "SELECT program, COUNT(*) AS clicks, COUNT(DISTINCT ip) AS visitors, "
            "MAX(clicked_at) AS last_click FROM affiliate_clicks "
            "WHERE clicked_at >= datetime('now', ?) GROUP BY program ORDER BY clicks DESC",
            [since],
        )
        by_campaign = fetch(
            "SELECT campaign, COUNT(*) AS clicks FROM affiliate_clicks "
            "WHERE clicked_at >= datetime('now', ?) AND campaign != '' "
            "GROUP BY campaign ORDER BY clicks DESC LIMIT 20",
            [since],
        )
        top_pages = fetch(
            "SELECT page, COUNT(*) AS clicks FROM affiliate_clicks "
            "WHERE clicked_at >= datetime('now', ?) AND page != '' "
            "GROUP BY page ORDER BY clicks DESC LIMIT 10",
            [since],
        )
        recent = fetch(
            "SELECT program, campaign, page, clicked_at FROM affiliate_clicks "
            "WHERE clicked_at >= datetime('now', ?) ORDER BY id DESC LIMIT 20",
            [since],
        )
    except Exception as e:
        logger.warning(f"affiliate stats failed: {e}")
        by_program, by_campaign, top_pages, recent = [], [], [], []
    return {
        "days": days,
        "total_clicks": sum(int(r["clicks"]) for r in by_program),
        "programs": by_program,
        "campaigns": by_campaign,
        "pages": top_pages,
        "recent": recent,
    }


# ---------- 受眾洞察（Phase 0：UTM／興趣調查；Phase 1：平台指標） ----------
_survey_hits = {}
_survey_hits_lock = threading.Lock()


class SurveyBody(BaseModel):
    topics: list = []
    interest: str = ""
    intent: str = ""
    source: str = ""
    page: str = ""


class PlatformAccountBody(BaseModel):
    platform: str
    handle: str = ""
    label: str = ""
    config: dict = {}


class ManualMetricBody(BaseModel):
    platform: str
    day: str = ""
    followers: int = 0
    reach: int = 0
    engagement: int = 0
    clicks: int = 0
    revenue_cents: int = 0


@app.post("/api/survey")
def submit_survey(request: Request, body: SurveyBody):
    """公開的 3 題興趣調查；只存主題/意圖與不可逆訪客雜湊。"""
    ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "") or ""
    ip = ip.split(",")[0].strip()
    ua = request.headers.get("user-agent", "")
    now = time.time()
    with _survey_hits_lock:
        hits = [t for t in _survey_hits.get(ip, []) if now - t < 3600]
        if len(hits) >= 10:
            raise HTTPException(429, "送出次數過多，請稍後再試")
        hits.append(now)
        _survey_hits[ip] = hits
    ref = request.headers.get("referer", "")
    source = (body.source or "").strip() or (insights._domain(ref) if ref else "")
    res = insights.record_survey(
        body.topics, body.interest, body.intent,
        source, body.page, insights.visitor_hash(ip, ua),
    )
    if not res.get("ok"):
        raise HTTPException(400, "請至少選擇一個主題")
    return res


@app.get("/api/insights/audience")
def insights_audience(request: Request, days: int = 30):
    """受眾總覽（管理員）：站內來源、熱門頁、分潤、調查、平台指標。"""
    _require_admin(request)
    return insights.audience_overview(days)


@app.get("/api/insights/survey")
def insights_survey(request: Request, days: int = 90):
    _require_admin(request)
    return insights.survey_summary(days)


@app.get("/api/insights/platforms")
def insights_platforms(request: Request):
    _require_admin(request)
    return {
        "platforms": insights.platform_status(),
        "catalog": insights.PLATFORM_CATALOG,
        "topics": insights.SURVEY_TOPICS,
        "intents": insights.SURVEY_INTENTS,
    }


@app.post("/api/insights/platforms")
def insights_add_account(request: Request, body: PlatformAccountBody):
    _require_admin(request)
    try:
        return insights.upsert_account(body.platform, body.handle, body.label, body.config)
    except ValueError:
        raise HTTPException(400, "平台代號不合法")


@app.delete("/api/insights/platforms/{account_id}")
def insights_delete_account(request: Request, account_id: int):
    _require_admin(request)
    if not insights.delete_account(account_id):
        raise HTTPException(404, "找不到這個平台帳號")
    return {"ok": True}


@app.post("/api/insights/manual")
def insights_manual_metric(request: Request, body: ManualMetricBody):
    """手動輸入平台數字（Dcard、momo、IG 等尚未接 API 的平台）。"""
    _require_admin(request)
    try:
        return insights.record_metric(
            body.platform, body.day, body.followers, body.reach,
            body.engagement, body.clicks, body.revenue_cents, source="manual",
        )
    except ValueError:
        raise HTTPException(400, "平台代號不合法")


@app.post("/api/insights/refresh")
def insights_refresh(request: Request):
    """管理員手動觸發一輪平台指標更新（Telegram／YouTube／LINE）。"""
    _require_admin(request)
    return insights.refresh_all()


def _notify_contact(data: dict):
    try:
        notify_owner_async("contact", data, url="https://lewislunora.onrender.com/")
    except Exception as e:
        logger.error(f"Contact notification failed: {e}")

    # LINE Messaging API direct push
    try:
        line_token = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "")
        line_chat_id = os.getenv("LINE_CHAT_ID", "")
        if line_token and line_chat_id:
            msg = "🔔 新預約諮詢\n"
            for k, v in [("姓名", "姓名"), ("聯絡方式", "聯絡方式"),
                         ("公司", "公司"), ("行業別", "行業別"),
                         ("需求", "需求"), ("備註", "備註")]:
                val = data.get(k, "").strip()
                if val:
                    msg += f"・{v}：{val}\n"
            import requests as _r
            _r.post(
                "https://api.line.me/v2/bot/message/push",
                headers={"Authorization": f"Bearer {line_token}"},
                json={"to": line_chat_id, "messages": [{"type": "text", "text": msg}]},
                timeout=10,
            )
    except Exception as e:
        logger.error(f"LINE push failed: {e}")

@app.post("/api/contact")
async def contact_form(request: Request):
    data = await request.json()

    # ── 防垃圾：機器人/測試表單過濾 + 頻率限制 ──
    # 1) 明顯的測試/無效/俄語垃圾聯絡人
    global _contact_hits
    name = (data.get("姓名") or "").strip()
    email = (data.get("Email") or "").strip()
    contact = (data.get("聯絡方式") or "").strip()
    if _is_user_input_spam(name + " " + email + " " + contact):
        return JSONResponse(status_code=200, content={"status": "ok", "id": None, "filtered": True})
    if email and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        return JSONResponse(status_code=400, content={"status": "error", "message": "Email 格式不正確"})

    # 2) 頻率限制：同 IP 10 分鐘內「成功送出」超過 3 筆才擋（bot 狂刷才觸發）
    ip = (request.headers.get("x-forwarded-for", request.client.host if request.client else "") or "").split(",")[0].strip()
    now = time.time()
    recent = [t for t in _contact_hits.get(ip, []) if now - t < 600]
    if len(recent) >= 3:
        return JSONResponse(status_code=200, content={"status": "ok", "id": None, "filtered": True, "message": "頻率限制"})
    _contact_hits[ip] = recent
    # 清理老紀錄，避免記憶體長大
    if len(_contact_hits) > 500:
        _contact_hits.clear()

    required = ["姓名", "聯絡方式"]
    for field in required:
        if not data.get(field, "").strip():
            return JSONResponse(
                status_code=400,
                content={"status": "error", "message": f"缺少必填欄位：{field}"},
            )
    cid = execute(
        "INSERT INTO contacts (name, company, contact, email, industry, message) VALUES (?, ?, ?, ?, ?, ?)",
        [
            data.get("姓名", ""),
            data.get("公司", ""),
            data.get("聯絡方式", ""),
            data.get("Email", ""),
            data.get("行業別", ""),
            data.get("備註", ""),
        ],
    )
    _contact_hits[ip] = recent + [now]
    threading.Thread(target=_notify_contact, args=[data], daemon=True).start()
    return {"status": "ok", "id": cid}


@app.get("/api/contacts")
def list_contacts(request: Request, page: int = 1, per_page: int = 50):
    """聯絡表單名單：含個資，僅限管理員。"""
    _require_admin(request)
    page = max(1, int(page))
    per_page = max(1, min(int(per_page), 200))
    offset = (page - 1) * per_page
    items = fetch(
        "SELECT * FROM contacts ORDER BY created_at DESC LIMIT ? OFFSET ?",
        [per_page, offset],
    )
    total = fetch("SELECT COUNT(*) as c FROM contacts")[0]["c"]
    return {"items": items, "total": total, "page": page, "per_page": per_page}


@app.delete("/api/contacts/{cid}")
def delete_contact(request: Request, cid: int):
    _require_admin(request)
    execute("DELETE FROM contacts WHERE id=?", [cid])
    return {"status": "ok"}


@app.post("/api/content")
def create_content(request: Request, data: ContentCreate):
    _require_admin(request)
    cid = execute(
        "INSERT INTO contents (title, body, platforms, scheduled_at, status, language, category, media_urls) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [data.title, data.body, json.dumps(data.platforms), data.scheduled_at or datetime.now().strftime("%Y-%m-%d %H:%M"), "scheduled" if data.scheduled_at else "draft", data.language, data.category, json.dumps(data.media_urls)]
    )
    if data.scheduled_at and data.platforms:
        scheduler.schedule_content(cid, data.platforms, data.scheduled_at)
    return {"id": cid, "status": "created"}


@app.get("/api/content")
def list_contents(status: str = None, page: int = 1, per_page: int = 20):
    where = ""
    params = []
    if status:
        where = "WHERE status=?"
        params.append(status)
    offset = (page - 1) * per_page
    items = fetch(f"SELECT * FROM contents {where} ORDER BY created_at DESC LIMIT ? OFFSET ?", params + [per_page, offset])
    total = fetch(f"SELECT COUNT(*) as c FROM contents {where}", params)[0]["c"]
    return {"items": items, "total": total, "page": page}


@app.get("/api/content/{content_id}")
def get_content(content_id: int):
    item = fetch_one("SELECT * FROM contents WHERE id=?", [content_id])
    if not item:
        raise HTTPException(404, "Content not found")
    item["schedules"] = fetch("SELECT * FROM schedules WHERE content_id=?", [content_id])
    return item


@app.delete("/api/content/{content_id}")
def delete_content(request: Request, content_id: int):
    _require_admin(request)
    execute("DELETE FROM schedules WHERE content_id=?", [content_id])
    execute("DELETE FROM analytics WHERE content_id=?", [content_id])
    execute("DELETE FROM contents WHERE id=?", [content_id])
    return {"status": "deleted"}


@app.put("/api/content/{content_id}")
def update_content(request: Request, content_id: int, data: ContentCreate):
    _require_admin(request)
    existing = fetch_one("SELECT id FROM contents WHERE id=?", [content_id])
    if not existing:
        raise HTTPException(404, "Content not found")
    execute(
        "UPDATE contents SET title=?, body=?, platforms=?, scheduled_at=?, status=?, language=?, category=?, media_urls=? WHERE id=?",
        [data.title, data.body, json.dumps(data.platforms), data.scheduled_at or None,
         "scheduled" if data.scheduled_at else "draft", data.language, data.category,
         json.dumps(data.media_urls), content_id]
    )
    return {"status": "updated", "id": content_id}


@app.post("/api/content/{content_id}/publish")
def publish_now(request: Request, content_id: int):
    _require_admin(request)
    item = fetch_one("SELECT * FROM contents WHERE id=?", [content_id])
    if not item:
        raise HTTPException(404, "Content not found")
    platforms = json.loads(item["platforms"])
    results = {}
    for platform in platforms:
        review = content_guard.review(
            item["body"], source="api.content.publish", platform=platform,
            target=str(content_id),
        )
        if review["blocked"]:
            detail = f"content guard: {content_guard.detail(review)}"
            results[platform] = {"blocked": True, "review": review}
            execute(
                "INSERT INTO schedules (content_id, platform, scheduled_at, status, error) "
                "VALUES (?, ?, datetime('now'), 'blocked', ?)",
                [content_id, platform, detail],
            )
            continue
        connector = _build_connector(platform, {})
        try:
            result = connector.post(item["body"], media_urls=json.loads(item.get("media_urls", "[]")))
            results[platform] = result
            execute("INSERT INTO schedules (content_id, platform, scheduled_at, status) VALUES (?, ?, datetime('now'), 'done')", [content_id, platform])
        except Exception as e:
            results[platform] = {"error": str(e)}
            execute("INSERT INTO schedules (content_id, platform, scheduled_at, status, error) VALUES (?, ?, datetime('now'), 'failed', ?)", [content_id, platform, str(e)])
    sent_any = any(
        isinstance(r, dict) and not r.get("blocked") and "error" not in r
        for r in results.values()
    )
    if sent_any:
        execute("UPDATE contents SET status='published', published_at=datetime('now') WHERE id=?", [content_id])
    return {"results": results, "blocked": any(
        isinstance(r, dict) and r.get("blocked") for r in results.values()
    )}


@app.post("/api/content/ai-generate")
def ai_generate(data: AIGenerateRequest):
    if not ai_generator.is_available():
        return {"text": "⚠️ Groq API 未設定，請設定 GROQ_API_KEY 環境變數。", "fallback": True}
    result = ai_generator.generate(data.template, data.variables)
    return {"text": result}


@app.post("/api/ai/story")
def ai_story(data: StoryRequest, request: Request):
    u = _current_user(request)
    if not u:
        raise HTTPException(401, "請先登入再使用 AI 創作（免費可登入即用）")
    _check_quota(u["id"], "ai_story")
    story = AIStoryGenerator()
    if not story.is_available():
        return {"text": "⚠️ GROQ_API_KEY 未設定，請在 Render 設定環境變數。", "fallback": True}
    if data.action == "short_drama":
        result = story.generate_short_drama(data.theme, data.char_count, data.length, data.tone)
    elif data.action == "anime":
        result = story.generate_anime_synopsis(data.theme, data.style)
    elif data.action == "storyboard":
        result = story.generate_storyboard_prompts(data.script)
    elif data.action == "package":
        result = story.package_publish(data.theme, data.tone)
    else:
        return {"text": f"❌ 未知 action: {data.action}（可用：short_drama / anime / storyboard / package）"}
    action = data.action
    _bump_usage(u["id"], "ai_story", action)
    return {"text": result}


class AITranslateRequest(BaseModel):
    text: str = ""
    target: str = "en"
    source: str = "auto"


class AIImageRequest(BaseModel):
    prompt: str = ""
    size: str = "1024x1024"


class AISearchRequest(BaseModel):
    q: str = ""
    scope: str = "all"
    limit: int = 5


@app.post("/api/ai/translate")
def ai_translate(data: AITranslateRequest, request: Request):
    """忠實翻譯（用既有 Groq 文字模型）。"""
    u = _current_user(request)
    if not u:
        raise HTTPException(401, "請先登入再使用翻譯（免費每日 20 次）")
    _check_quota(u["id"], "ai_translate")
    try:
        text = ai_tools.translate(data.text, data.target, data.source)
    except Exception as e:
        code = 503 if "需要設定" in str(e) else 400
        raise HTTPException(code, str(e))
    _bump_usage(u["id"], "ai_translate")
    return {"text": text}


@app.post("/api/ai/image")
def ai_image(data: AIImageRequest, request: Request):
    """AI 生圖；需 OPENAI_API_KEY，回傳可直接放進 <img src> 的 data URL。"""
    u = _current_user(request)
    if not u:
        raise HTTPException(401, "請先登入再使用生圖（免費每日 3 次）")
    _check_quota(u["id"], "ai_image")
    try:
        png, revised = ai_tools.generate_image(data.prompt, data.size)
    except Exception as e:
        code = 503 if "需要設定" in str(e) else 400
        raise HTTPException(code, str(e))
    _bump_usage(u["id"], "ai_image")
    import base64 as _b64
    return {
        "image": "data:image/png;base64," + _b64.b64encode(png).decode("ascii"),
        "revised_prompt": revised,
    }


@app.post("/api/ai/search")
def ai_search(data: AISearchRequest):
    """整合搜尋：政府開放資料 + 知識庫，或 web（需 Playwright）。"""
    return {"items": ai_tools.search(data.q, data.scope, data.limit)}


# ── 個人工具：計算 / 筆記 / 提醒 / 語音辨識 ─────────────────────────
class CalcRequest(BaseModel):
    expression: str = ""


class NoteRequest(BaseModel):
    content: str = ""
    tags: str = ""


class ReminderRequest(BaseModel):
    text: str = ""
    due_at: str = ""


def _my_owner(request: Request):
    u = _require_user(request)
    return u, personal.owner_for_user(u["id"])


@app.post("/api/tools/calculate")
def tools_calculate(data: CalcRequest):
    """公開、免登入：白名單 AST 計算，不使用 eval。"""
    try:
        return {"result": personal.calculate(data.expression)}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/tools/notes")
def tools_notes_list(request: Request, q: str = "", limit: int = 20):
    _, owner = _my_owner(request)
    return {"items": personal.list_notes(owner, q, limit)}


@app.post("/api/tools/notes")
def tools_notes_add(request: Request, data: NoteRequest):
    _, owner = _my_owner(request)
    try:
        return {"item": personal.add_note(owner, data.content, data.tags)}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/tools/notes/{note_id}")
def tools_notes_delete(request: Request, note_id: int):
    _, owner = _my_owner(request)
    if not personal.delete_note(owner, note_id):
        raise HTTPException(404, "找不到該筆記")
    return {"ok": True}


@app.get("/api/tools/reminders/due")
def tools_reminders_due(request: Request):
    """前端輪詢：取出已到期的網站提醒並標為已通知。"""
    _, owner = _my_owner(request)
    return {"items": personal.take_due(owner)}


@app.get("/api/tools/reminders")
def tools_reminders_list(request: Request, limit: int = 20):
    _, owner = _my_owner(request)
    return {"items": personal.list_reminders(owner, limit)}


@app.post("/api/tools/reminders")
def tools_reminders_add(request: Request, data: ReminderRequest):
    _, owner = _my_owner(request)
    try:
        # 網站提醒由前端輪詢通知；只有 Telegram 提醒需要 chat_id 讓背景排程推送。
        return {"item": personal.add_reminder(owner, data.text, data.due_at)}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/tools/reminders/{reminder_id}")
def tools_reminders_cancel(request: Request, reminder_id: int):
    _, owner = _my_owner(request)
    if not personal.cancel_reminder(owner, reminder_id):
        raise HTTPException(404, "找不到待觸發的提醒")
    return {"ok": True}


@app.post("/api/tools/transcribe")
async def tools_transcribe(
    request: Request,
    file: UploadFile = File(...),
    language: str = Form(""),
):
    """語音轉文字；需登入與 GROQ_API_KEY（或 OPENAI_API_KEY）。"""
    u = _require_user(request)
    _check_quota(u["id"], "ai_transcribe")
    raw = await file.read()
    try:
        text = ai_tools.transcribe(raw, file.filename or "voice.ogg", language)
    except Exception as e:
        code = 503 if "需要設定" in str(e) else 400
        raise HTTPException(code, str(e))
    _bump_usage(u["id"], "ai_transcribe")
    return {"text": text}


@app.post("/api/accounts")
def create_account(request: Request, data: AccountCreate):
    _require_admin(request)
    cid = execute(
        "INSERT INTO accounts (platform, label, credentials) VALUES (?, ?, ?)",
        [data.platform, data.label, json.dumps(data.credentials)]
    )
    _sync_scheduler_connectors()
    return {"id": cid, "status": "created"}


@app.get("/api/accounts")
def list_accounts(request: Request):
    # 憑證只在管理員後台使用；一般會員不需要看到有哪些平台帳號。
    _require_admin(request)
    rows = fetch("SELECT * FROM accounts ORDER BY created_at DESC")
    return {"items": rows}


@app.delete("/api/accounts/{account_id}")
def delete_account(request: Request, account_id: int):
    _require_admin(request)
    execute("DELETE FROM accounts WHERE id=?", [account_id])
    _sync_scheduler_connectors()
    return {"status": "deleted"}


@app.put("/api/accounts/{account_id}")
def update_account(request: Request, account_id: int, data: AccountCreate):
    _require_admin(request)
    existing = fetch_one("SELECT id FROM accounts WHERE id=?", [account_id])
    if not existing:
        raise HTTPException(404, "Account not found")
    execute(
        "UPDATE accounts SET platform=?, label=?, credentials=? WHERE id=?",
        [data.platform, data.label, json.dumps(data.credentials), account_id]
    )
    _sync_scheduler_connectors()
    return {"status": "updated", "id": account_id}


@app.post("/api/accounts/{account_id}/verify")
def verify_account(request: Request, account_id: int):
    _require_admin(request)
    connector = get_connectors(account_id)
    ok = connector.verify()
    return {"verified": ok}


@app.get("/api/schedules")
def list_schedules(status: str = None, page: int = 1, per_page: int = 50):
    where = ""
    params = []
    if status:
        where = "WHERE s.status=?"
        params.append(status)
    offset = (page - 1) * per_page
    items = fetch(
        f"SELECT s.*, c.title, c.body FROM schedules s JOIN contents c ON s.content_id = c.id {where} ORDER BY s.scheduled_at DESC LIMIT ? OFFSET ?",
        params + [per_page, offset]
    )
    total = fetch(f"SELECT COUNT(*) as c FROM schedules s {where}", params)[0]["c"]
    return {"items": items, "total": total, "page": page}


@app.get("/api/analytics")
def get_analytics(days: int = 7):
    items = fetch(
        "SELECT platform, COUNT(*) as posts, SUM(views) as total_views, SUM(likes) as total_likes FROM analytics WHERE recorded_at >= datetime('now', ?) GROUP BY platform",
        [f"-{days} days"]
    )
    return {"items": items}


@app.get("/api/kb")
def list_kb(language: str = None):
    if language:
        items = fetch("SELECT * FROM kb_entries WHERE language=? ORDER BY id", [language])
    else:
        items = fetch("SELECT * FROM kb_entries ORDER BY language, id")
    for i in items:
        i["keywords"] = json.loads(i["keywords"])
    return {"items": items}


@app.post("/api/kb")
def create_kb(request: Request, data: KBEntryCreate):
    _require_admin(request)
    cid = execute(
        "INSERT INTO kb_entries (keywords, answer, language) VALUES (?, ?, ?)",
        [json.dumps(data.keywords, ensure_ascii=False), data.answer, data.language],
    )
    return {"id": cid, "status": "created"}


@app.put("/api/kb/{kid}")
def update_kb(request: Request, kid: int, data: KBEntryCreate):
    _require_admin(request)
    execute(
        "UPDATE kb_entries SET keywords=?, answer=?, language=?, updated_at=datetime('now') WHERE id=?",
        [json.dumps(data.keywords, ensure_ascii=False), data.answer, data.language, kid],
    )
    return {"status": "updated"}


@app.delete("/api/kb/{kid}")
def delete_kb(request: Request, kid: int):
    _require_admin(request)
    execute("DELETE FROM kb_entries WHERE id=?", [kid])
    return {"status": "deleted"}


@app.get("/api/kb/pending")
def list_pending(page: int = 1):
    return get_pending(page)


@app.post("/api/kb/pending/auto-learn")
def trigger_auto_learn(request: Request):
    _require_admin(request)
    from ..services.knowledge_base import auto_learn
    auto_learn()
    return {"status": "ok"}


@app.post("/api/kb/pending/{pid}/suggest")
def suggest_pending(request: Request, pid: int):
    _require_admin(request)
    row = fetch_one("SELECT * FROM kb_pending WHERE id=?", [pid])
    if not row:
        raise HTTPException(404, "Not found")
    from ..ai.generator import AIContentGenerator
    gen = AIContentGenerator()
    suggest = ""
    if gen.is_available():
        try:
            resp = gen.generate("custom", {"prompt": f"根據以下問題，用{row['language']}產生一個簡短回答（50字內）：{row['question']}"})
            if resp and not resp.startswith("❌"):
                suggest = resp
        except Exception:
            pass
    return {"question": row["question"], "language": row["language"], "ai_suggest": suggest}


@app.post("/api/kb/query")
async def kb_query(request: Request):
    body = await request.json()
    text = body.get("text", "")
    if not text:
        raise HTTPException(400, "Missing text")
    from ..services.knowledge_base import get_kb_reply
    reply = get_kb_reply(text)
    return {"reply": reply}


@app.post("/api/assistant/chat")
async def assistant_chat(request: Request):
    """公開自然對話：網站精靈與 Telegram bot 共用同一套語氣／字數引擎。"""
    try:
        body = await request.json()
    except Exception:
        body = {}
    text = str(body.get("text") or "").strip()[:500]
    if not text:
        raise HTTPException(400, "Missing text")
    if _is_user_input_spam(text):
        return {"reply": "這則訊息我沒辦法處理，換個說法試試？", "filtered": True}
    ip = request.client.host if request.client else "unknown"
    if _rate_limited(_assistant_hits, ip, 12):
        return {"reply": "我現在有點忙，稍等一下再來找我好嗎？", "limited": True}

    history = body.get("history")
    history = [h for h in history[-6:] if isinstance(h, dict)] if isinstance(history, list) else []
    u = _current_user(request)
    name = (u["name"] or u["username"]) if u else ""
    persona = f"你是翔川 Neo 的助理，用繁體中文像朋友一樣和 {name} 聊天。" if name else ""
    kb = get_kb_reply(text) or ""
    return {"reply": natural_reply.reply(text, history=history, kb_answer=kb, persona=persona)}


@app.post("/api/kb/pending/{pid}/reject")
def reject_pending(request: Request, pid: int):
    _require_admin(request)
    execute("UPDATE kb_pending SET status='rejected' WHERE id=?", [pid])
    return {"status": "rejected"}


@app.post("/api/telegram/broadcast")
def telegram_broadcast(request: Request, text: str = None):
    _require_admin(request)
    if not text:
        raise HTTPException(400, "Missing text")
    review = content_guard.review(
        text, source="api.telegram.broadcast", platform="telegram", target="accounts",
    )
    if review["blocked"]:
        return {"broadcast": [], "total": 0, "blocked": True,
                "detail": content_guard.detail(review), "review": review}
    groups = fetch("SELECT * FROM accounts WHERE platform='telegram_chat'")
    token = TELEGRAM_BOT_TOKEN
    results = []
    for g in groups:
        try:
            creds = json.loads(g["credentials"])
            cid = creds.get("chat_id")
            if cid:
                import requests as req
                r = req.post(f"https://api.telegram.org/bot{token}/sendMessage",
                    json={"chat_id": cid, "text": text, "parse_mode": "HTML"}, timeout=10)
                results.append({"chat": g["label"], "ok": r.json().get("ok", False)})
        except Exception as e:
            results.append({"chat": g["label"], "error": str(e)})
    return {"broadcast": results, "total": len(results)}


class ContentCheckRequest(BaseModel):
    text: str = ""
    platform: str = ""
    target: str = ""


@app.get("/api/security/content-reviews")
def security_content_reviews(request: Request, limit: int = 50):
    """最近的外送內容審核紀錄（admin）。只回摘要，不回完整貼文。"""
    _require_admin(request)
    limit = max(1, min(int(limit), 200))
    return {
        "mode": content_guard.mode(),
        "allowed_domains": sorted(content_guard.allowed_domains()),
        "items": fetch(
            "SELECT id, source, platform, target, preview, allowed, blocked, "
            "score, categories, reasons, mode, created_at "
            "FROM content_reviews ORDER BY id DESC LIMIT ?",
            [limit],
        ),
    }


@app.post("/api/security/content-check")
def security_content_check(request: Request, data: ContentCheckRequest):
    """手動測試一段文字會不會被擋（admin，仍會寫入審核紀錄）。"""
    _require_admin(request)
    return content_guard.check(
        data.text, source="api.security.content_check",
        platform=data.platform, target=data.target,
    )


TELEGRAM_SAFE_BLOCKED = (
    "⚠️ 這則回覆未通過內容安全檢查，已停止送出。\n"
    "請改用 /help 查看可用功能，或稍後再試。"
)

TELEGRAM_PUBLIC_WELCOME = (
    "🤖 歡迎使用 @ailunora_bot！\n\n"
    "你可以問我：\n"
    "• 方案與價格\n"
    "• 功能介紹\n"
    "• 平台支援\n"
    "• 如何開始\n"
    "• 其他行銷相關問題\n\n"
    "💡 *OpenClaw 指令*\n"
    "• /靈感 [主題] — 產生內容靈感\n"
    "• /幫助 — 顯示可用指令\n\n"
    "或在群組中 @ailunora_bot 你的問題"
)


@app.post("/api/telegram/webhook")
async def telegram_webhook(request: Request):
    # Telegram 只會帶這個 header；缺少或不符一律拒絕，
    # 避免任何人偽造 chat.id（例如冒充站長私聊）觸發控制指令。
    expected_secret = os.getenv("TELEGRAM_WEBHOOK_SECRET", "")
    provided_secret = request.headers.get("x-telegram-bot-api-secret-token", "")
    if not expected_secret or not hmac.compare_digest(provided_secret, expected_secret):
        raise HTTPException(403, "Invalid webhook secret")

    body = await request.json()
    msg = body.get("message") or body.get("channel_post") or {}
    chat = msg.get("chat", {})
    cid = chat.get("id")
    text = (msg.get("text") or "").strip()
    chat_type = chat.get("type", "private")
    voice = msg.get("voice")

    if not cid or (not text and not voice):
        return {"ok": True}

    # 先記錄群組/頻道資訊（即使稍後因政策不回覆）
    if chat_type in tg_policy.GROUP_TYPES:
        execute(
            "INSERT OR IGNORE INTO accounts (platform, label, credentials) VALUES (?, ?, ?)",
            ["telegram_chat", chat.get("title", str(cid)), json.dumps({"chat_id": cid, "type": chat_type})],
        )
        if text:
            # 自我學習：只記統計，不記原文；用來調整該群的回覆長度。
            tg_learning.observe(
                cid, text,
                is_question=tg_policy.looks_like_question(text),
                is_mention=f"@{tg_policy.BOT_USERNAME.lower()}" in text.lower(),
            )

    is_ai_reply = False
    if voice:
        # 語音僅對內處理，避免外部群組產生 API 費用；對外靜默忽略。
        if not tg_policy.is_internal(cid):
            return {"ok": True}
        reply = openclaw_voice(msg) or "⚠️ 語音處理失敗。"
        is_ai_reply = True
    else:
        # 對外群組未 @bot / 未 opt-in → 靜默忽略
        if not tg_policy.should_respond(msg):
            return {"ok": True}

        clean = tg_policy.clean_text(text, chat_type)
        if openclaw_wants_capabilities(clean):
            # 「列出功能」走白名單，不讓 AI 自由編造不存在的服務。
            reply = openclaw_handle(cid, "help", "")
        elif clean.startswith("/"):
            parts = clean[1:].split(maxsplit=1)
            cmd = parts[0].lower()
            cmd_args = parts[1] if len(parts) > 1 else ""
            if tg_policy.command_internal_only(cmd) and not tg_policy.is_internal(cid):
                reply = "🔒 此指令僅供對內群組使用。"
            elif cmd in ("start", "help") and not tg_policy.is_internal(cid):
                reply = TELEGRAM_PUBLIC_WELCOME
            elif tg_policy.is_internal(cid) and cmd in (
                "audit", "seo", "waf_request", "waf", "waf_list",
                "waf_allow", "waf_block", "status", "狀態", "deploy", "部署",
            ):
                reply = chatops.handle(cid, cmd, cmd_args, is_internal=True)
            elif cmd in tg_policy.allowed_commands(cid):
                reply = openclaw_handle(cid, cmd, cmd_args)
                is_ai_reply = cmd not in ("start", "help")
            else:
                return {"ok": True}
        else:
            # 自然語言統一走意圖引擎：AI 只選代號，功能範圍照白名單。
            reply = openclaw_route(clean, cid)
            is_ai_reply = True

    msg_id = msg.get("message_id")
    # 對外回覆也過資安／防詐審核：避免 prompt injection 讓 bot 貼出詐騙連結或憑證
    reply_text = reply.get("caption", "") if isinstance(reply, dict) else str(reply or "")
    guard = content_guard.review(
        reply_text, source="telegram.webhook.reply", platform="telegram", target=str(cid),
    )
    if guard["blocked"]:
        reply = TELEGRAM_SAFE_BLOCKED
        is_ai_reply = False
    token = TELEGRAM_BOT_TOKEN
    try:
        import requests as req
        if isinstance(reply, dict) and reply.get("photo"):
            # /生圖 直接回圖片，而不是純文字
            photo_payload = {
                "chat_id": cid,
                "caption": (reply.get("caption") or "")[:1000],
            }
            if msg_id:
                photo_payload["reply_to_message_id"] = msg_id
            req.post(
                f"https://api.telegram.org/bot{token}/sendPhoto",
                data=photo_payload,
                files={"photo": ("ai-image.png", reply["photo"], "image/png")},
                timeout=90,
            )
        else:
            payload = {
                "chat_id": cid,
                "text": reply,
                "parse_mode": "Markdown" if is_ai_reply else "HTML",
            }
            if msg_id:
                payload["reply_to_message_id"] = msg_id
            req.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json=payload,
                timeout=10,
            )
    except Exception:
        logger.exception("telegram webhook send failed")

    return {"ok": True}


# ── Platform webhooks (FB / IG / Threads / X 即時接收) ────────────────
def _webhook_platform(request):
    path = request.url.path
    for p in ("facebook", "instagram", "threads", "x"):
        if f"/{p}" in path:
            return p
    return "facebook"


@app.post("/api/line/webhook")
async def line_webhook(request: Request):
    """LINE Messaging API webhook：驗簽後只處理管理員固定指令。"""
    secret = os.getenv("LINE_CHANNEL_SECRET", "")
    signature = request.headers.get("x-line-signature", "")
    body = await request.body()
    if not secret or not signature:
        raise HTTPException(403, "Invalid LINE signature")
    digest = hmac.new(secret.encode(), body, hashlib.sha256).digest()
    import base64 as _base64
    if not hmac.compare_digest(signature, _base64.b64encode(digest).decode()):
        raise HTTPException(403, "Invalid LINE signature")

    try:
        payload = json.loads(body or b"{}")
    except Exception:
        return {"ok": True}

    line_user = os.getenv("LINE_ADMIN_USER_ID", "").strip()
    if not line_user:
        return {"ok": True, "processed": 0, "note": "LINE_ADMIN_USER_ID not set"}

    replies = []
    for event in payload.get("events", []):
        if event.get("type") != "message":
            continue
        msg = event.get("message") or {}
        text = (msg.get("text") or "").strip()
        if not text.startswith("/"):
            continue
        if line_user and str((event.get("source") or {}).get("userId", "")) != line_user:
            continue
        parts = text[1:].split(maxsplit=1)
        cmd, args = parts[0].lower(), (parts[1] if len(parts) > 1 else "")
        answer = chatops.handle(
            line_user or "line-admin", cmd, args, is_internal=True, admin_ok=True
        )
        if answer:
            replies.append({"type": "text", "text": answer[:4000]})

    token = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "")
    if replies and token:
        import requests as _req
        for reply in replies:
            _req.post(
                "https://api.line.me/v2/bot/message/push",
                headers={"Authorization": f"Bearer {token}"},
                json={"to": line_user, "messages": [reply]},
                timeout=10,
            )
    return {"ok": True, "processed": len(replies)}


@app.api_route("/api/webhooks/facebook", methods=["GET", "POST"])
@app.api_route("/api/webhooks/instagram", methods=["GET", "POST"])
@app.api_route("/api/webhooks/threads", methods=["GET", "POST"])
@app.api_route("/api/webhooks/x", methods=["GET", "POST"])
async def platform_webhook_endpoint(request: Request):
    platform = _webhook_platform(request)

    if request.method == "GET":
        if platform == "x":
            resp = platform_webhooks.verify_x(dict(request.query_params))
            if resp:
                return JSONResponse(resp)
            return JSONResponse({"status": "error", "message": "Invalid CRC token"}, status_code=403)
        challenge = platform_webhooks.verify_meta(dict(request.query_params))
        if challenge:
            return Response(content=challenge, media_type="text/plain")
        return JSONResponse({"status": "error", "message": "Invalid verify token"}, status_code=403)

    try:
        body = await request.json()
    except Exception:
        body = {}
    if platform == "x":
        count = platform_webhooks.process_x_payload(body)
    else:
        count = platform_webhooks.process_meta_payload(body, platform)
    return {"status": "ok", "received": count}


@app.get("/api/incoming-messages")
def incoming_messages(limit: int = 50, platform: str = ""):
    return {"items": platform_webhooks.list_incoming(limit, platform)}


@app.get("/api/backup")
def backup_database(request: Request):
    # 備份會寫出資料庫內容，只能由管理員觸發；帳號憑證一律不寫進檔案。
    _require_admin(request)
    tables = ["contents", "schedules", "analytics", "contacts", "ai_templates"]
    data = {}
    for t in tables:
        try:
            data[t] = fetch(f"SELECT * FROM {t}")
        except Exception:
            data[t] = []
    from datetime import datetime
    now = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    backup_path = DATA_DIR / f"backup_{now}.json"
    backup_path.write_text(json.dumps(data, ensure_ascii=False, default=str), encoding="utf-8")
    return {"status": "ok", "file": backup_path.name, "tables": {t: len(data[t]) for t in tables}}


@app.get("/api/config")
def client_config():
    oauth_providers = {}
    for p in ("google", "line", "github", "discord", "microsoft"):
        oauth_providers[p] = {
            "enabled": is_configured(p),
            "login": f"/api/auth/{p}/login",
            "callback": f"/api/auth/{p}/callback",
            "missing_env": missing_oauth_env(p),
        }
    return {
        "google_client_id": oauth_credentials("google")[0],
        "google_login_enabled": oauth_providers["google"]["enabled"],
        "line_login_enabled": oauth_providers["line"]["enabled"],
        "oauth_providers": oauth_providers,
        "general_login_excluded": [
            {"provider": "instagram", "reason": "Basic Display 不適合作通用會員登入"},
            {"provider": "facebook", "reason": "非主登入平台，僅保留舊版 API 相容"},
        ],
    }


@app.get("/api/templates")
def list_templates():
    return {"items": fetch("SELECT * FROM ai_templates")}


class AuthRegister(BaseModel):
    email: str
    password: str


class AuthLogin(BaseModel):
    email: str
    password: str


class PhoneSend(BaseModel):
    phone: str


class PhoneVerify(BaseModel):
    phone: str
    code: str


class LicenseGenerateRequest(BaseModel):
    plan: str = "pro"
    count: int = 1
    duration_days: int = 30
    note: str = ""


class LicenseRedeemRequest(BaseModel):
    code: str


class LicenseReturnRequest(BaseModel):
    code: str


def _ensure_session(user_id, token: str, provider: str = "email"):
    """把 token 記入跨平台統一 sessions 表（冪等，保留既有 token 以相容既有用戶）。"""
    execute("INSERT OR IGNORE INTO sessions (token, user_id, provider) VALUES (?,?,?)",
            (token, user_id, provider))


def _register_user(email: str, password: str):
    email = (email or "").strip().lower()
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        raise HTTPException(400, "Email 格式不正確")
    if len(password or "") < 4:
        raise HTTPException(400, "密碼至少需要 4 個字元")
    existing = fetch_one("SELECT id FROM users WHERE email=? OR username=?", (email, email))
    if existing:
        raise HTTPException(409, "此 Email 已經註冊過")
    salt = secrets.token_hex(8)
    pw_hash = hashlib.sha256((password + salt).encode()).hexdigest()
    token = secrets.token_hex(24)
    try:
        user_id = execute("INSERT INTO users (username, email, password_hash, salt, token) VALUES (?,?,?,?,?)",
                          (email, email, pw_hash, salt, token))
    except Exception as exc:
        if "UNIQUE" in str(exc).upper():
            raise HTTPException(409, "此 Email 已經註冊過")
        logger.warning("auth_register failed: %s", type(exc).__name__)
        raise HTTPException(500, "註冊暫時失敗，請稍後再試")
    _ensure_session(user_id, token, "email")
    return {"token": token, "email": email, "name": email.split("@")[0]}


@app.post("/api/auth/register")
def auth_register(body: AuthRegister):
    return _register_user(body.email, body.password)


@app.post("/api/auth/login")
def auth_login(body: AuthLogin):
    email = (body.email or "").strip().lower()
    row = fetch_one("SELECT id,password_hash,salt,token FROM users WHERE email=? OR username=?", (email, email))
    if not row:
        raise HTTPException(401, "Email 或密碼錯誤")
    pw_hash = hashlib.sha256(((body.password or "") + row["salt"]).encode()).hexdigest()
    if pw_hash != row["password_hash"]:
        raise HTTPException(401, "Email 或密碼錯誤")
    token = row["token"] or secrets.token_hex(24)
    if not row["token"]:
        execute("UPDATE users SET token=? WHERE id=?", (token, row["id"]))
    _ensure_session(row["id"], token, "email")
    return {"token": token, "email": email, "name": email.split("@")[0]}


@app.get("/api/auth/me")
def auth_me(request: Request, token: str = ""):
    u = _current_user(request, token)
    if not u:
        raise HTTPException(401, "未登入")
    return _user_dict(u)


@app.get("/api/auth/phone/config")
def phone_config():
    """讓前台決定是否顯示手機登入，避免在用戶端硬編碼。"""
    return {
        "enabled": phone_auth.is_configured(),
        "provider": phone_auth.SMS_PROVIDER,
        "default_country": phone_auth.PHONE_DEFAULT_COUNTRY,
    }


@app.post("/api/auth/phone/send")
def phone_send(body: PhoneSend, request: Request):
    if not phone_auth.is_configured():
        raise HTTPException(503, "手機登入尚未開放")
    try:
        phone = phone_auth.normalize_phone(body.phone)
    except ValueError as e:
        raise HTTPException(400, str(e))
    ip = (request.headers.get("x-forwarded-for")
          or (request.client.host if request.client else "")).split(",")[0].strip()
    if not phone_auth.can_send(phone, ip):
        raise HTTPException(429, "請稍後再索取驗證碼")
    code = phone_auth.issue(phone, ip)
    try:
        phone_auth.send_sms(phone, code)
    except Exception as e:
        execute("DELETE FROM phone_otps WHERE phone=? AND consumed=0", (phone,))
        logger.warning(f"phone sms failed: {e}")
        raise HTTPException(502, f"簡訊寄送失敗: {e}")
    return {"ok": True, "phone": phone_auth.masked(phone), "expires_in": phone_auth.OTP_TTL_SECONDS}


@app.post("/api/auth/phone/verify")
def phone_verify(body: PhoneVerify, request: Request):
    if not phone_auth.is_configured():
        raise HTTPException(503, "手機登入尚未開放")
    try:
        phone = phone_auth.normalize_phone(body.phone)
    except ValueError as e:
        raise HTTPException(400, str(e))
    ok, err = phone_auth.verify(phone, body.code)
    if not ok:
        raise HTTPException(400, err)

    owner = fetch_one("SELECT id FROM users WHERE phone_e164=?", (phone,))
    if owner:
        user = fetch_one("SELECT id, token, is_active FROM users WHERE id=?", (owner["id"],))
        if not user or not user["is_active"]:
            raise HTTPException(403, "此帳號已停用")
        execute("INSERT OR IGNORE INTO social_identities (user_id, provider, provider_id) VALUES (?,?,?)",
                (owner["id"], "phone", phone))
    else:
        profile = {"provider_id": phone, "name": "用戶" + phone[-4:], "email": "", "avatar": ""}
        try:
            user = _login_or_register("phone", profile)
            execute("UPDATE users SET phone_e164=?, phone_verified=1 WHERE id=? AND phone_e164=''",
                    (phone, user["id"]))
        except Exception as e:
            if "UNIQUE" in str(e).upper():
                raise HTTPException(400, "此手機已綁定其他帳號")
            raise
    resp = JSONResponse({"ok": True, "token": user["token"], "phone": phone_auth.masked(phone)})
    _set_token_cookie(resp, user["token"], request)
    return resp


@app.post("/api/auth/phone/link")
def phone_link(body: PhoneVerify, request: Request):
    """已登入使用者把手機綁到同一個帳號（不建立新帳號）。"""
    user = _require_user(request)
    try:
        phone = phone_auth.normalize_phone(body.phone)
    except ValueError as e:
        raise HTTPException(400, str(e))
    ok, err = phone_auth.verify(phone, body.code)
    if not ok:
        raise HTTPException(400, err)
    owner = fetch_one("SELECT id FROM users WHERE phone_e164=?", (phone,))
    if owner and owner["id"] != user["id"]:
        raise HTTPException(400, "此手機已綁定其他帳號")
    execute("UPDATE users SET phone_e164=?, phone_verified=1 WHERE id=?", (phone, user["id"]))
    execute("INSERT OR IGNORE INTO social_identities (user_id, provider, provider_id) VALUES (?,?,?)",
            (user["id"], "phone", phone))
    return {"ok": True, "phone": phone_auth.masked(phone)}


PLAN_LIMITS = {
    "free": {"ai_story": 3, "ai_generate": 10, "ai_translate": 20, "ai_image": 3, "ai_transcribe": 10},
    "pro": {"ai_story": 100, "ai_generate": 500, "ai_translate": 500, "ai_image": 200, "ai_transcribe": 200},
    "enterprise": {"ai_story": 100000, "ai_generate": 1000000, "ai_translate": 100000, "ai_image": 100000, "ai_transcribe": 100000},
}


def _plan_of(u) -> str:
    if not u:
        return "free"
    return (u.get("plan") or "free").lower()


def _bump_usage(user_id: int, tool: str, action: str = ""):
    day = time.strftime("%Y-%m-%d")
    row = fetch_one("SELECT id, count FROM ai_usage WHERE user_id=? AND tool=? AND day=?",
                    (user_id, tool, day))
    if row:
        execute("UPDATE ai_usage SET count=count+1, updated_at=datetime('now') WHERE id=?", (row["id"],))
        return row["count"] + 1
    execute("INSERT INTO ai_usage (user_id, tool, action, count, day) VALUES (?,?,?,1,?)",
            (user_id, tool, action, day))
    return 1


def _usage_today(user_id: int, tool: str) -> int:
    day = time.strftime("%Y-%m-%d")
    row = fetch_one("SELECT count FROM ai_usage WHERE user_id=? AND tool=? AND day=?", (user_id, tool, day))
    return (row["count"] if row else 0)


def _check_quota(user_id: int, tool: str) -> None:
    u = fetch_one("SELECT plan FROM users WHERE id=?", (user_id,))
    plan = _plan_of(u)
    limit = PLAN_LIMITS.get(plan, PLAN_LIMITS["free"]).get(tool, 0)
    used = _usage_today(user_id, tool)
    if used >= limit:
        raise HTTPException(402, "今日免費額度已用完，請兌換開通碼升級，或明日再試")
    return None


def _license_code(plan: str, duration_days: int) -> str:
    prefix = {"pro": "PRO", "enterprise": "ENT"}.get(plan, "LNC")
    return f"{prefix}-{secrets.token_hex(3).upper()}-{secrets.token_hex(3).upper()}"


@app.post("/api/license/generate")
def license_generate(body: LicenseGenerateRequest, request: Request):
    _require_admin(request)
    if body.plan not in PLAN_LIMITS:
        raise HTTPException(400, f"未知方案: {body.plan}，可用：{list(PLAN_LIMITS)}")
    codes = []
    for _ in range(max(1, min(body.count, 200))):
        while True:
            code = _license_code(body.plan, body.duration_days)
            try:
                execute("INSERT INTO licenses (code, plan, duration_days, note) VALUES (?,?,?,?)",
                        (code, body.plan, body.duration_days, body.note))
                codes.append(code)
                break
            except Exception:
                continue
    return {"status": "ok", "codes": codes}


@app.post("/api/license/redeem")
def license_redeem(body: LicenseRedeemRequest, request: Request):
    u = _require_user(request)
    code = body.code.strip().upper()
    lic = fetch_one("SELECT id, plan, duration_days, redeemed_by, redeemed_at, expires_at FROM licenses WHERE code=?",
                    (code,))
    if not lic:
        raise HTTPException(404, "開通碼不存在，請檢查是否輸入錯誤")
    if lic.get("redeemed_by"):
        raise HTTPException(400, "此開通碼已被使用")
    expires = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() + lic["duration_days"] * 86400))
    execute("UPDATE licenses SET redeemed_by=?, redeemed_at=datetime('now'), expires_at=? WHERE id=?",
            (u["email"], expires, lic["id"]))
    execute("UPDATE users SET plan=? WHERE id=?", (lic["plan"], u["id"]))
    return {"status": "ok", "plan": lic["plan"], "expires_at": expires}


@app.post("/api/license/revoke")
def license_revoke(body: LicenseReturnRequest, request: Request):
    _require_admin(request)
    code = body.code.strip().upper()
    lic = fetch_one("SELECT id, redeemed_by FROM licenses WHERE code=?", (code,))
    if not lic:
        raise HTTPException(404, "找不到此開通碼")
    if lic.get("redeemed_by"):
        execute("UPDATE users SET plan='free' WHERE email=?", (lic["redeemed_by"],))
    execute("UPDATE licenses SET redeemed_by='', redeemed_at=NULL, expires_at=NULL WHERE id=?", (lic["id"],))
    return {"status": "ok", "revoked": True}


@app.get("/api/license/list")
def license_list(request: Request):
    _require_admin(request)
    rows = fetch("SELECT id, code, plan, duration_days, note, redeemed_by, redeemed_at, expires_at FROM licenses ORDER BY redeemed_at IS NULL DESC, redeemed_at DESC, id DESC LIMIT 100")
    return {"codes": rows}


@app.get("/api/license/status")
def license_status(request: Request, token: str = ""):
    u = _current_user(request, token)
    if not u:
        return {"logged_in": False, "plan": "free"}
    lic = fetch_one("SELECT plan, expires_at, redeemed_by FROM licenses WHERE redeemed_by=? ORDER BY redeemed_at DESC LIMIT 1",
                    (u["email"],))
    plan = _plan_of(u)
    expires = (lic or {}).get("expires_at") or ""
    if plan != "free" and expires and expires < time.strftime("%Y-%m-%d %H:%M:%S"):
        execute("UPDATE users SET plan='free' WHERE id=?", (u["id"],))
        plan = "free"
        expires = ""
    today = time.strftime("%Y-%m-%d")
    return {
        "logged_in": True,
        "email": u["email"],
        "name": _user_dict(u)["name"],
        "plan": plan,
        "expires_at": expires,
        "usage": {
            "tool": {
                t: {
                    "used": _usage_today(u["id"], t),
                    "limit": PLAN_LIMITS.get(plan, PLAN_LIMITS["free"]).get(t),
                }
                for t in ("ai_story", "ai_translate", "ai_image", "ai_transcribe")
            },
            # 向後相容：既有 ai-story.html 讀這兩個欄位
            "ai_story": _usage_today(u["id"], "ai_story"),
            "ai_story_limit": PLAN_LIMITS.get(plan, PLAN_LIMITS["free"]).get("ai_story"),
        },
        "day": today,
    }


# ---------- AI 連載小說 ----------
_novel_engine = SerialNovelEngine()


@app.get("/api/novels")
def novels_list():
    """列出所有連載中的小說（含最新章節標題）。"""
    try:
        items = _novel_engine.list_novels()
        return {"items": items}
    except Exception as e:
        import traceback
        tb = traceback.format_exc().splitlines()
        return {"items": [], "error": str(e), "trace": tb[-8:]}


@app.get("/api/novels/{novel_id}")
def novel_detail(novel_id: int, request: Request):
    """小說目錄＋系列資訊。gates 判斷讀者資格。"""
    n = _novel_engine.get_novel(novel_id)
    if not n:
        raise HTTPException(404, "小說不存在")
    u = _current_user(request)
    plan = _plan_of(u)
    total = n["chapter_count"]
    free = free_chapter_limit()
    n["free_chapters"] = free
    n["total_chapters"] = total
    n["reader_plan"] = plan
    n["reader_limit"] = total if plan != "free" else min(total, free)
    return {"novel": n}


@app.post("/api/novels/read")
def novel_read(data: NovelReadRequest, request: Request):
    """讀取指定章節；若是免費章節後的第 N 章，需 Pro 會員。

    若 chapter_no==0 表示要求「最新一章」（並觸發今天若無新章則續寫）。
    """
    n = fetch_one("SELECT * FROM novels WHERE id=?", (data.novel_id,))
    if not n:
        raise HTTPException(404, "小說不存在")

    u = _current_user(request)
    plan = _plan_of(u)
    free = free_chapter_limit()

    target = data.chapter_no or 0
    if target == 0:
        # 觸發續寫（若當天沒有新章就產生）再回最新章
        chap, is_new = _novel_engine.ensure_chapter(data.novel_id)
        if not chap:
            chap = fetch_one("SELECT * FROM novel_chapters WHERE novel_id=? ORDER BY chapter_number DESC LIMIT 1", (data.novel_id,))
        if chap:
            target = chap["chapter_number"]
    else:
        # 讀指定章：確保它存在（若超過既有章節數，視為要求續寫那一章，限一天一章）
        existing = _novel_engine.get_chapter(data.novel_id, target)
        if existing:
            chap = existing
            target = existing["chapter_number"]
        else:
            prev = fetch_one("SELECT MAX(chapter_number) m FROM novel_chapters WHERE novel_id=?", (data.novel_id,))
            maxno = prev["m"] or 0
            if target > maxno + 1:
                raise HTTPException(404, "章節尚未開放（一次只能要求下一章）")
            chap, _ = _novel_engine.ensure_chapter(data.novel_id, target)
            if not chap:
                chap = fetch_one("SELECT * FROM novel_chapters WHERE novel_id=? ORDER BY chapter_number DESC LIMIT 1", (data.novel_id,))
            target = chap["chapter_number"]

    if not chap or not (chap["content"] or "").strip():
        # 空章（AI 失敗留下的佔位）不要回給讀者，也不要顯示空白頁
        return {"novel_id": data.novel_id, "chapter": None, "error": "本章還在生成中，請稍後再試"}

    # 門檻：免費讀前 free 章；超過需 Pro
    locked = target > free and plan == "free"
    body_out = ""
    if not locked:
        body_out = chap["content"] or ""

    # 記錄瀏覽（級聯 page 計數，未來可在 analytics 統計）
    try:
        from ..services.analytics import track_async
        track_async(page_path=f"/novels/{data.novel_id}/ch-{target}", device="novel")
    except Exception:
        pass

    return {
        "novel_id": data.novel_id,
        "novel_title": n["title"],
        "chapter": {
            "id": chap["id"],
            "chapter_no": target,
            "title": chap["title"],
            "body": body_out,
            "created_at": chap["created_at"],
        },
        "locked": locked,
        "reader_plan": plan,
        "free_chapters": free,
        "is_new": bool(is_new if "is_new" in dir() else False),
        "next_chapter_no": target + 1,
    }


@app.post("/api/novels/create")
def novel_create(data: NovelCreateRequest, request: Request):
    """開啟一部新連載（僅 admin）。"""
    _require_admin(request)
    if not data.title.strip():
        raise HTTPException(400, "請輸入書名")
    cid = _novel_engine.create_novel(data.title.strip(), data.summary.strip(), data.genre.strip() or "玄幻")
    if not cid:
        raise HTTPException(400, "書名重複或建立失敗")
    return {"status": "ok", "novel_id": cid, "title": data.title}


def _public_base(request: Request) -> str:
    """OAuth callback / 跨站 Cookie 使用的對外基底網址。

    Render 反向代理有時讓 uvicorn 只看到 http；以 BASE_URL 覆蓋正式網域，
    確保平台登記的 redirect_uri 與 SameSite=None; Secure Cookie 一致。
    """
    base = str(request.base_url).rstrip("/")
    configured = (os.getenv("BASE_URL") or "").strip().rstrip("/")
    host = (request.headers.get("host") or "").split(":")[0].lower()
    if configured.startswith("https://") and host in ("lewislunora.onrender.com", "lewislunora.github.io"):
        if urllib.parse.urlsplit(configured).hostname == host:
            return configured
    return base


def _secure_request(request: Request) -> bool:
    return _public_base(request).startswith("https://") or str(request.base_url).startswith("https://")


def _safe_next(next_path: str, request: Request) -> str:
    """允許站內路徑或本站 / GH Pages 完整網址，避免開放轉址。"""
    if not next_path or not _allowed_next(next_path):
        return ""
    if next_path.startswith("/"):
        return "" if next_path.startswith("//") else next_path
    base_host = urllib.parse.urlsplit(str(request.base_url)).hostname or ""
    parts = urllib.parse.urlsplit(next_path)
    if parts.hostname == base_host or parts.hostname in ("lewislunora.github.io", "lewislunora.onrender.com"):
        return next_path
    return ""


# 通用登入主平台（不含 Instagram / Facebook；舊版 /api/auth/oauth/* 仍保留相容）
PRIMARY_LOGIN_PROVIDERS = ("google", "line", "telegram", "github", "discord", "microsoft")
PRIMARY_LOGIN_PATHS = {
    "google": ("/api/auth/google/login", "/api/auth/google/callback"),
    "line": ("/api/auth/line/login", "/api/auth/line/callback"),
    "telegram": ("/api/auth/telegram/start", "/api/auth/telegram/callback"),
    "github": ("/api/auth/github/login", "/api/auth/github/callback"),
    "discord": ("/api/auth/discord/login", "/api/auth/discord/callback"),
    "microsoft": ("/api/auth/microsoft/login", "/api/auth/microsoft/callback"),
}
PRIMARY_LOGIN_LABELS = {
    "google": "Google Identity Services",
    "line": "LINE Login",
    "telegram": "Telegram Login Widget",
    "github": "GitHub OAuth App",
    "discord": "Discord Developer Application",
    "microsoft": "Microsoft Entra ID",
    "email_password": "Email / Password",
}
PRIMARY_LOGIN_NOTES = {
    "google": "免費；需於 Google Cloud Console 建立 OAuth Client 並登記回呼 URI",
    "line": "免費；需建立 LINE Login Channel",
    "telegram": "免費；需設定 Bot 與網域",
    "github": "免費；需建立 OAuth App",
    "discord": "免費；需建立 Developer Application",
    "microsoft": "免費；需建立 App Registration（個人與組織帳號可用 common tenant）",
    "email_password": "無第三方憑證需求",
}
GENERAL_LOGIN_EXCLUDED = (
    {"provider": "instagram", "reason": "Basic Display 不適合作通用會員登入"},
    {"provider": "facebook", "reason": "非主登入平台，僅保留舊版 API 相容"},
)

# 最近錯誤只存固定 generic 訊息，絕不存原始 exception / token / secret
_OAUTH_ALLOWED_ERRORS = {
    "NOT_CONFIGURED": "平台憑證尚未設定",
    "DENIED": "使用者取消授權或平台拒絕",
    "INVALID_STATE": "登入失敗或授權逾時，請重試",
    "EXCHANGE_FAILED": "取得帳號資料失敗，請稍後再試",
    "LINK_CONFLICT": "此社群身分已綁定其他帳號，無法重複綁定",
    "LOGIN_REQUIRED": "請先登入後再綁定社群帳號",
}
_oauth_last_errors = {}


def _redact_secrets(text: str) -> str:
    """縱深防禦：把任何目前設定中的憑證值從字串中遮罩掉。"""
    out = text or ""
    for provider in OAUTH_ENV:
        for value in oauth_credentials(provider):
            if value and len(value) >= 4:
                out = out.replace(value, "[REDACTED]")
    from ..services.social_auth import _cred, TELEGRAM_BOT_TOKEN
    value = _cred("TELEGRAM_BOT_TOKEN", TELEGRAM_BOT_TOKEN)
    if value and len(value) >= 4:
        out = out.replace(value, "[REDACTED]")
    return out


def _record_oauth_error(provider: str, code: str):
    message = _OAUTH_ALLOWED_ERRORS.get(code)
    if not message:
        return
    _oauth_last_errors[provider] = {
        "code": code,
        "message": _redact_secrets(message),
        "at": datetime.now().isoformat(timespec="seconds"),
    }


def _auth_status_inventory(request: Request) -> list:
    """唯讀登入平台盤點：支援 / 已設定 / 缺漏憑證名稱 / 最近錯誤。

    只回環境變數名稱與去識別化狀態，永不回傳 Client Secret / Access Token / Session Token。
    """
    from ..services.social_auth import _cred, TELEGRAM_BOT_TOKEN, TELEGRAM_BOT_USERNAME
    base = _public_base(request)
    items = []
    for p in (*PRIMARY_LOGIN_PROVIDERS, "email_password"):
        login_path, callback_path = PRIMARY_LOGIN_PATHS.get(p, ("/api/auth/register", ""))
        if p == "email_password":
            missing = []
        elif p == "telegram":
            missing = [name for name, val in (
                ("TELEGRAM_BOT_TOKEN", _cred("TELEGRAM_BOT_TOKEN", TELEGRAM_BOT_TOKEN)),
                ("TELEGRAM_BOT_USERNAME", _cred("TELEGRAM_BOT_USERNAME", TELEGRAM_BOT_USERNAME)),
            ) if not val]
        else:
            missing = missing_oauth_env(p)
        ready = not missing
        err = _oauth_last_errors.get(p, {})
        item = {
            "provider": p,
            "official_name": PRIMARY_LOGIN_LABELS[p],
            "supported": True,
            "free_status": "FREE",
            "enabled": ready,
            "configured": ready,
            "callback_status": f"{base}{callback_path}" if callback_path else "",
            "test_status": "CREDENTIALS_CONFIGURED" if ready and p != "email_password" else "CODE_COMPLETE",
            "missing_credentials": missing,
            "login_url": f"{base}{login_path}",
            "usage_limit": "依各平台免費方案政策，無本站額外收費" if p != "email_password" else "無",
            "restrictions": PRIMARY_LOGIN_NOTES[p],
            "last_error": err.get("message", ""),
            "last_error_at": err.get("at", ""),
        }
        items.append({k: (_redact_secrets(v) if isinstance(v, str) else v) for k, v in item.items()})
    return items


@app.get("/api/auth/providers")
def auth_providers(request: Request):
    base = _public_base(request)
    providers = []
    for p in configured_providers():
        if p not in PRIMARY_LOGIN_PATHS:
            continue
        login_path, callback_path = PRIMARY_LOGIN_PATHS[p]
        providers.append({
            "id": p,
            "name": PROVIDER_LABELS[p],
            "authorize_url": f"{base}{login_path}",
            "login_url": f"{base}{login_path}",
            "callback_url": f"{base}{callback_path}",
        })
    return {
        "providers": providers,
        "status": _auth_status_inventory(request),
        "general_login_excluded": list(GENERAL_LOGIN_EXCLUDED),
        "email_password": True,
        "phone": {
            "enabled": phone_auth.is_configured(),
            "default_country": phone_auth.PHONE_DEFAULT_COUNTRY,
        },
    }


def _find_identity(provider, provider_user_id):
    """只依 (provider, provider_user_id) 查身分，絕不因 Email 相同而自動合併帳號。"""
    return (fetch_one("SELECT user_id FROM user_identities WHERE provider=? AND provider_user_id=?",
                      (provider, provider_user_id))
            or fetch_one("SELECT user_id FROM social_identities WHERE provider=? AND provider_id=?",
                         (provider, provider_user_id)))


def _bind_identity(user_id, provider, provider_user_id):
    """明確綁定 OAuth/Telegram 身分到指定使用者（需已完成所有權驗證）。"""
    execute("INSERT OR IGNORE INTO user_identities (user_id, provider, provider_user_id) VALUES (?,?,?)",
            (user_id, provider, provider_user_id))
    execute("INSERT OR IGNORE INTO social_identities (user_id, provider, provider_id) VALUES (?,?,?)",
            (user_id, provider, provider_user_id))


def _login_or_register(provider, profile):
    """依 (provider, provider_user_id) 找尋或建立獨立使用者，回傳含 token 的 dict。"""
    row = _find_identity(provider, profile["provider_id"])
    user = None
    if row:
        user = fetch_one("SELECT id, token FROM users WHERE id=? AND is_active=1", (row["user_id"],))
    if not user:
        base = (profile.get("name") or (profile.get("email") or "").split("@")[0] or f"{provider}_user")[:24]
        username = base
        suffix = 1
        while fetch_one("SELECT id FROM users WHERE username=?", (username,)):
            username = f"{base}_{suffix}"
            suffix += 1
        user_id = execute(
            "INSERT INTO users (username, email, password_hash, salt, token, name, avatar) VALUES (?,?,?,?,?,?,?)",
            (username, profile.get("email", ""), "", "", "",
             profile.get("name", ""), profile.get("avatar", "")))
        user = {"id": user_id, "token": ""}
    else:
        if profile.get("avatar"):
            execute("UPDATE users SET avatar=? WHERE id=? AND avatar=''", (profile["avatar"], user["id"]))
        if profile.get("name"):
            execute("UPDATE users SET name=? WHERE id=? AND name=''", (profile["name"], user["id"]))
    # 每次社群登入建立統一 session，並同步更新 users.token 供既有流程使用。
    token = secrets.token_hex(24)
    execute("UPDATE users SET token=? WHERE id=?", (token, user["id"]))
    _ensure_session(user["id"], token, provider)
    user["token"] = token
    if not row:
        _bind_identity(user["id"], provider, profile["provider_id"])
    return user


def _set_token_cookie(resp, token, request, max_age=86400 * 90):
    secure = _secure_request(request)
    resp.set_cookie("token", token, httponly=True,
                    samesite="none" if secure else "lax",
                    secure=secure, max_age=max_age, path="/")
    return resp


OAUTH_PROVIDERS = ("google", "line", "github", "discord", "microsoft", "facebook", "instagram")
OAUTH_LABELS = {
    "google": "Google", "line": "LINE", "github": "GitHub",
    "discord": "Discord", "microsoft": "Microsoft",
    "facebook": "Facebook", "instagram": "Instagram",
}


def _oauth_unavailable(provider: str):
    """缺少 env / 金庫設定時回 503 與友善提示，不回 500 或原始設定值。"""
    _record_oauth_error(provider, "NOT_CONFIGURED")
    missing = "、".join(missing_oauth_env(provider)) or "OAuth 設定"
    label = OAUTH_LABELS.get(provider, provider)
    return HTTPException(503, f"{label} 登入尚未啟用（缺少 {missing}），請改用 Email 註冊或登入")


def _oauth_authorize_impl(provider: str, request: Request, next: str = "",
                          callback_path: str = "", link: bool = False, require_env_503: bool = False):
    if provider not in OAUTH_PROVIDERS:
        raise HTTPException(404, "此登入方式尚未設定")
    if not is_configured(provider):
        raise _oauth_unavailable(provider) if require_env_503 else HTTPException(404, "此登入方式尚未設定")
    base = _public_base(request)
    redirect_uri = f"{base}{callback_path}" if callback_path else f"{base}/api/auth/oauth/{provider}/callback"
    url, state = authorize_url(provider, _safe_next(next, request), redirect_uri=redirect_uri)
    resp = RedirectResponse(url)
    secure = _secure_request(request)
    resp.set_cookie("oauth_state", state["state"], httponly=True, samesite="lax", secure=secure, max_age=600, path="/")
    resp.set_cookie("oauth_next", encode_next(state["next"]), httponly=True, samesite="lax", secure=secure, max_age=600, path="/")
    if link:
        resp.set_cookie("oauth_link", "1", httponly=True, samesite="lax", secure=secure, max_age=600, path="/")
    return resp


def _oauth_callback_impl(provider: str, request: Request, code: str = "", state: str = "",
                         error: str = "", callback_path: str = "", require_env_503: bool = False):
    if provider not in OAUTH_PROVIDERS:
        raise HTTPException(404, "此登入方式尚未設定")
    if require_env_503 and not is_configured(provider):
        raise _oauth_unavailable(provider)
    saved_state = request.cookies.get("oauth_state", "")
    next_path = _safe_next(decode_next(request.cookies.get("oauth_next", "")), request)
    is_link = request.cookies.get("oauth_link", "") == "1"
    if error or not code or not saved_state or not hmac.compare_digest(saved_state, state):
        _record_oauth_error(provider, "DENIED" if error else "INVALID_STATE")
        raise HTTPException(400, "登入失敗或授權逾時，請重試")
    base = _public_base(request)
    redirect_uri = f"{base}{callback_path}" if callback_path else f"{base}/api/auth/oauth/{provider}/callback"
    try:
        profile = exchange_and_profile(provider, code, redirect_uri=redirect_uri)
    except Exception:
        _record_oauth_error(provider, "EXCHANGE_FAILED")
        logger.warning("oauth callback failed: provider=%s", provider)
        raise HTTPException(502, "取得帳號資料失敗，請稍後再試")
    if is_link:
        user = _current_user(request)
        if not user:
            _record_oauth_error(provider, "LOGIN_REQUIRED")
            raise HTTPException(401, "請先登入後再綁定社群帳號")
        bound = _find_identity(provider, profile["provider_id"])
        if bound and bound["user_id"] != user["id"]:
            _record_oauth_error(provider, "LINK_CONFLICT")
            raise HTTPException(409, "此社群身分已綁定其他帳號，無法重複綁定")
        _bind_identity(user["id"], provider, profile["provider_id"])
        session_token = request.cookies.get("token", "")
        target = f"{next_path}{'&' if '?' in next_path else '?'}linked=1" if next_path else "/login.html?linked=1"
    else:
        user = _login_or_register(provider, profile)
        session_token = user["token"]
        target = f"{next_path}{'&' if '?' in next_path else '?'}ok=1" if next_path else "/login.html?ok=1"
        # 同 Email 在别的平台已存在時不自動合併，只提示可另行明確綁定。
        if profile.get("email") and fetch_one("SELECT id FROM users WHERE email=? AND id!=?",
                                              (profile["email"], user["id"])):
            target += "&link_candidate=1"
    resp = RedirectResponse(target)
    secure = _secure_request(request)
    resp.delete_cookie("oauth_state", path="/", samesite="lax", secure=secure)
    resp.delete_cookie("oauth_next", path="/", samesite="lax", secure=secure)
    resp.delete_cookie("oauth_link", path="/", samesite="lax", secure=secure)
    if session_token:
        _set_token_cookie(resp, session_token, request)
    return resp


@app.get("/api/auth/google/login")
def google_login(request: Request, next: str = ""):
    return _oauth_authorize_impl("google", request, next,
                                 callback_path="/api/auth/google/callback", require_env_503=True)


@app.get("/api/auth/google/callback")
def google_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    return _oauth_callback_impl("google", request, code, state, error,
                                callback_path="/api/auth/google/callback", require_env_503=True)


@app.get("/api/auth/line/login")
def line_login(request: Request, next: str = ""):
    return _oauth_authorize_impl("line", request, next,
                                 callback_path="/api/auth/line/callback", require_env_503=True)


@app.get("/api/auth/line/callback")
def line_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    return _oauth_callback_impl("line", request, code, state, error,
                                callback_path="/api/auth/line/callback", require_env_503=True)


OAUTH_LINKABLE = ("google", "line", "github", "discord", "microsoft")


@app.get("/api/auth/{provider}/login")
def oauth_provider_login(provider: str, request: Request, next: str = ""):
    """GitHub / Discord / Microsoft 等免費 OAuth2 登入入口。"""
    if provider not in OAUTH_LINKABLE:
        raise HTTPException(404, "此登入方式尚未設定")
    return _oauth_authorize_impl(provider, request, next,
                                 callback_path=f"/api/auth/{provider}/callback", require_env_503=True)


@app.get("/api/auth/{provider}/callback")
def oauth_provider_callback(provider: str, request: Request, code: str = "",
                            state: str = "", error: str = ""):
    if provider not in OAUTH_LINKABLE:
        raise HTTPException(404, "此登入方式尚未設定")
    return _oauth_callback_impl(provider, request, code, state, error,
                                callback_path=f"/api/auth/{provider}/callback", require_env_503=True)


@app.get("/api/auth/{provider}/link")
def oauth_link_start(provider: str, request: Request, next: str = ""):
    """已登入使用者明確綁定社群身分（OAuth 所有權驗證）。"""
    if provider not in OAUTH_LINKABLE:
        raise HTTPException(404, "此登入方式不支援綁定")
    if not _current_user(request):
        raise HTTPException(401, "請先登入後再綁定社群帳號")
    return _oauth_authorize_impl(provider, request, next,
                                 callback_path=f"/api/auth/{provider}/callback",
                                 link=True, require_env_503=True)


@app.get("/api/auth/identities")
def auth_identities(request: Request, token: str = ""):
    """回傳目前登入帳號已綁定的社群身分（只回 provider 與去識別化 ID）。"""
    user = _current_user(request, token)
    if not user:
        raise HTTPException(401, "未登入")
    rows = fetch("SELECT provider, provider_user_id FROM user_identities WHERE user_id=? ORDER BY provider",
                 [user["id"]])
    return {"user_id": user["id"], "identities": [
        {"provider": r["provider"], "provider_user_id": r["provider_user_id"]} for r in rows
    ]}


@app.get("/api/auth/oauth/{provider}/authorize")
def oauth_authorize(provider: str, request: Request, next: str = ""):
    return _oauth_authorize_impl(provider, request, next)


@app.get("/api/auth/oauth/{provider}/callback")
def oauth_callback(provider: str, request: Request, code: str = "", state: str = "", error: str = ""):
    return _oauth_callback_impl(provider, request, code, state, error)


@app.get("/api/auth/telegram/start")
def telegram_start(request: Request, next: str = ""):
    if not is_configured("telegram"):
        raise HTTPException(404, "Telegram 登入尚未設定")
    widget = f"""
<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Telegram 登入</title>
<style>
body{{margin:0;min-height:100vh;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:24px;
background:#0f172a;color:#e2e8f0;font-family:system-ui,sans-serif}}
h2{{font-weight:600;margin:0}}
p{{color:#94a3b8;margin:0;font-size:14px}}
#tg-widget{{display:flex;justify-content:center}}
a{{color:#38bdf8;font-size:13px}}
</style></head><body>
<h2>使用 Telegram 登入</h2>
<p>點下方按鈕，在 Telegram 中授權後自動登入</p>
<div id="tg-widget"></div>
<a href="/login.html">← 返回登入頁</a>
<script src="https://telegram.org/js/telegram-widget.js?22"></script>
<script>
new TelegramLoginWidget({{"data-telegram-login":"{TELEGRAM_BOT_USERNAME}",
"data-auth-url":"/api/auth/telegram/callback","data-size":"large","data-request-access":"write"}});
</script>
</body></html>"""
    resp = HTMLResponse(widget)
    safe_next = _safe_next(next, request)
    if safe_next:
        resp.set_cookie("oauth_next", encode_next(safe_next), httponly=True,
                        samesite="lax", secure=_secure_request(request), max_age=600, path="/")
    return resp


@app.post("/api/auth/telegram/callback")
async def telegram_callback(request: Request):
    if not is_configured("telegram"):
        raise HTTPException(404, "Telegram 登入尚未設定")
    form = await request.form()
    try:
        profile = verify_telegram(dict(form))
    except ValueError as e:
        raise HTTPException(400, str(e))
    user = _login_or_register("telegram", profile)
    next_path = _safe_next(decode_next(request.cookies.get("oauth_next", "")), request)
    resp = RedirectResponse(next_path or "/login.html?ok=1")
    _set_token_cookie(resp, user["token"], request)
    resp.delete_cookie("oauth_next", path="/", samesite="lax", secure=_secure_request(request))
    return resp


@app.get("/api/auth/set-cookie")
def auth_set_cookie(request: Request, token: str = "", next: str = ""):
    row = fetch_one("SELECT id FROM users WHERE token=?", (token,)) if token else None
    if not row:
        raise HTTPException(401, "Token 無效")
    _ensure_session(row["id"], token, "token")
    resp = RedirectResponse(_safe_next(next, request) or "/login.html?ok=1")
    _set_token_cookie(resp, token, request)
    return resp


@app.get("/api/auth/logout")
def auth_logout(request: Request, next: str = ""):
    old_token = request.cookies.get("token", "")
    if old_token:
        execute("DELETE FROM sessions WHERE token=?", [old_token])
    secure = _secure_request(request)
    resp = RedirectResponse(_safe_next(next, request) or "/login.html")
    resp.delete_cookie("token", path="/",
                       samesite="none" if secure else "lax", secure=secure)
    return resp


@app.get("/dashboard")
async def dashboard():
    html_path = DATA_DIR.parent / "frontend" / "dashboard.html"
    html = html_path.read_text(encoding="utf-8")
    guard = '<script src="/auth-guard.js"></script>'
    wcss = '<link rel="stylesheet" href="/widget.css">'
    wjs = '<script src="/widget.js"></script>'
    sjs = '<script defer src="/spirit.js?v=20261127"></script>'
    if guard not in html:
        html = html.replace("<head>", "<head>\n" + guard + "\n" + wcss + "\n" + wjs)
    if 'spirit.js' not in html:
        html = html.replace("<head>", "<head>\n" + sjs)
    return HTMLResponse(html)



@app.get("/")
async def root():
    landing = DOCS_DIR / "index.html"
    if landing.exists():
        return HTMLResponse(landing.read_text(encoding="utf-8"))
    return {"name": "翔川 Neo｜曜科技 行銷自動化系統", "version": "1.0"}


async def _serve_sub(path: str):
    fp = DOCS_DIR / path / "index.html"
    if fp.exists():
        return HTMLResponse(fp.read_text(encoding="utf-8"))
    raise HTTPException(404, "Not found")


@app.get("/99u")
@app.get("/99u/")
async def serve_99u(): return await _serve_sub("99u")


@app.get("/ai-brand")
@app.get("/ai-brand/")
async def serve_ai_brand(): return await _serve_sub("ai-brand")


@app.get("/guides")
@app.get("/guides/")
async def serve_guides(): return await _serve_sub("guides")


@app.get("/solopreneur")
@app.get("/solopreneur/")
async def serve_solopreneur(): return await _serve_sub("solopreneur")


@app.get("/games")
@app.get("/games/")
async def serve_games(): return await _serve_sub("games")


@app.get("/links")
@app.get("/links/")
@app.get("/links.html")
async def serve_links():
    fp = DOCS_DIR / "links.html"
    if fp.exists():
        return HTMLResponse(fp.read_text(encoding="utf-8"))
    raise HTTPException(404, "Not found")


@app.get("/admin/audience")
@app.get("/admin/audience/")
async def serve_admin_audience():
    fp = DOCS_DIR / "admin" / "audience.html"
    if fp.exists():
        return HTMLResponse(fp.read_text(encoding="utf-8"))
    raise HTTPException(404, "Not found")


@app.get("/admin/master")
@app.get("/admin/master/")
async def serve_admin_master():
    fp = DOCS_DIR / "admin" / "master.html"
    if fp.exists():
        return HTMLResponse(fp.read_text(encoding="utf-8"))
    raise HTTPException(404, "Not found")


@app.get("/admin/keys")
@app.get("/admin/keys/")
@app.get("/admin/keys.html")
async def serve_admin_keys():
    fp = DOCS_DIR / "admin" / "keys.html"
    if fp.exists():
        return HTMLResponse(fp.read_text(encoding="utf-8"))
    raise HTTPException(404, "Not found")


@app.get("/admin/config")
@app.get("/admin/config/")
@app.get("/admin/config.html")
async def serve_admin_config():
    fp = DOCS_DIR / "admin" / "config.html"
    if fp.exists():
        return HTMLResponse(fp.read_text(encoding="utf-8"))
    raise HTTPException(404, "Not found")


@app.get("/admin/analytics")
@app.get("/admin/analytics/")
async def serve_admin_analytics():
    fp = DOCS_DIR / "admin" / "analytics.html"
    if fp.exists():
        return HTMLResponse(fp.read_text(encoding="utf-8"))
    raise HTTPException(404, "Not found")


@app.get("/admin")
@app.get("/admin/")
@app.get("/admin/panel")
@app.get("/admin/panel/")
async def serve_admin_panel():
    fp = DOCS_DIR / "admin" / "panel.html"
    if fp.exists():
        return HTMLResponse(fp.read_text(encoding="utf-8"))
    raise HTTPException(404, "Not found")


@app.get("/admin/monetize")
@app.get("/admin/monetize/")
async def serve_admin_monetize():
    fp = DOCS_DIR / "admin" / "monetize.html"
    if fp.exists():
        return HTMLResponse(fp.read_text(encoding="utf-8"))
    raise HTTPException(404, "Not found")


@app.get("/govdata")
@app.get("/govdata/")
async def serve_govdata():
    fp = DOCS_DIR / "govdata.html"
    if fp.exists():
        return HTMLResponse(fp.read_text(encoding="utf-8"))
    raise HTTPException(404, "Not found")


@app.get("/admin/govdata")
@app.get("/admin/govdata/")
async def serve_admin_govdata():
    fp = DOCS_DIR / "admin" / "govdata.html"
    if fp.exists():
        return HTMLResponse(fp.read_text(encoding="utf-8"))
    raise HTTPException(404, "Not found")


@app.get("/student")
@app.get("/student/")
async def serve_student():
    from fastapi.responses import FileResponse
    path = DOCS_DIR / "student" / "index.html"
    if path.exists():
        return FileResponse(str(path))
    return HTMLResponse("<h1>學生平台</h1><p>敬請期待</p>")

def _make_student_route(page):
    @app.get(f"/student/{page}")
    @app.get(f"/student/{page}/")
    async def _handler():
        from fastapi.responses import FileResponse
        p = DOCS_DIR / "student" / f"{page}.html"
        if p.exists():
            return FileResponse(str(p))
        return HTMLResponse("<h1>頁面不存在</h1>")
    _handler.__name__ = f"serve_student_{page}"
    return _handler

for _sp in ["dashboard", "tasks", "rewards", "history", "profile", "admin"]:
    _make_student_route(_sp)


# ── SEO 長尾文章（自動量產、進 sitemap，Google 收錄引流）──
@app.get("/thoughts")
@app.get("/thoughts/")
async def serve_thoughts():
    from ..services.seo_articles import list_articles
    arts = list_articles(50)
    cards = "".join(
        f'<a class="card" href="/thoughts/{a["slug"]}">'
        f'<div class="tag">{a["category"]}</div>'
        f"<h3>{a['title']}</h3>"
        f"<p>{a['summary']}</p>"
        f"<div class='meta'>🔖 {a['keyword']} · 👁 {a['view_count']}</div>"
        "</a>"
        for a in arts
    ) or "<p style='opacity:.6'>文章生成中，第一個小時後自動出現…</p>"
    return HTMLResponse(f"""<!DOCTYPE html><html lang="zh-Hant"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>職人筆記｜維運實戰長文</title>
<meta name="description" content="伺服器維運、資料庫備份、雲端帳單自保——認真做過的人寫的實戰文章。">
<style>
 body{{font-family:-apple-system,'PingFang TC',sans-serif;max-width:820px;margin:0 auto;padding:24px;color:#222;background:#fafafa}}
 h1{{font-size:1.6rem}} nav a{{margin-right:12px;color:#2563eb;text-decoration:none;font-size:.9rem}}
 .card{{display:block;background:#fff;border:1px solid #e5e7eb;border-radius:12px;padding:18px;margin:14px 0;text-decoration:none;color:inherit;transition:.15s}}
 .card:hover{{border-color:#2563eb;box-shadow:0 4px 14px rgba(37,99,235,.12)}}
 .card h3{{margin:6px 0;font-size:1.05rem}}
 .card p{{margin:4px 0;font-size:.9rem;opacity:.75}}
 .tag{{display:inline-block;background:#eef2ff;color:#4338ca;font-size:.72rem;padding:2px 8px;border-radius:999px}}
 .meta{{font-size:.75rem;opacity:.55;margin-top:6px}}
</style></head><body>
<nav><a href="/">← 回首頁</a><a href="/novels.html">📖 追小說</a><a href="/community/">按讚聊聊</a></nav>
<h1>🧰 職人筆記</h1>
<p style="opacity:.7">伺服器維運、備份、雲端帳單、工程職涯——真實做過的人寫的實戰文。每天更新。</p>
{cards}
</body></html>""")


@app.get("/thoughts/{slug}")
async def serve_thought(slug: str):
    from ..services.seo_articles import get_article
    execute("UPDATE seo_articles SET view_count=view_count+1 WHERE slug=?", [slug])
    a = get_article(slug)
    if not a:
        raise HTTPException(404, "文章不存在")
    return HTMLResponse(f"""<!DOCTYPE html><html lang="zh-Hant"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{a['title']}｜翔川 Neo</title>
<meta name="description" content="{a['summary'][:140]}">
<link rel="canonical" href="https://lewislunora.onrender.com/thoughts/{a['slug']}">
<style>
 body{{font-family:-apple-system,'PingFang TC',serif;max-width:720px;margin:0 auto;padding:24px;color:#2b2b2b;line-height:1.75}}
 h1{{font-size:1.5rem;line-height:1.35}} h2{{margin-top:1.6em;font-size:1.2rem}}
 nav a{{color:#2563eb;text-decoration:none;font-size:.85rem;margin-right:14px}}
 ul{{padding-left:20px}} pre{{background:#f5f5f4;padding:12px;border-radius:8px;overflow-x:auto}}
 .footer{{margin-top:3em;padding-top:1em;border-top:1px solid #eee;font-size:.8rem;opacity:.6}}
 .cta{{background:#eef2ff;border-radius:12px;padding:14px 18px;margin-top:2em;font-size:.95rem}}
 .cta a{{color:#4338ca;font-weight:600}}
 .aff{{background:#fffbeb;border:1px solid #fde68a;border-radius:10px;padding:10px 14px;font-size:.78rem;color:#78350f;margin-top:1.4em}}
 .aff a{{color:#b45309;font-weight:600}}
</style></head><body>
<nav><a href="/">← 首頁</a><a href="/thoughts/">🧰 職人筆記</a><a href="/affiliate.html">🛠 夥伴</a><a href="/support.html">☕ 支持</a><a href="/contacts.html">諮詢</a></nav>
<article>{a['content_html']}</article>
<div class="aff">⚡ 本文若有<b>聯盟連結</b>（工具推薦）——你一樣價錢、我拿小額回饋，透明說明見<a href="/affiliate.html">夥伴計畫</a>。</div>
<div class="footer">翔川 Neo｜曜科技 · 由 AI 協助整理的實戰筆記 · 若內容有誤歡迎指正</div>
<div class="cta">💡 這類工程疑難，歡迎<a href="/contacts.html">找我聊聊</a>——維運顧問與 AI 客服方案。</div>
</body></html>""")


@app.get("/api/thoughts")
@app.get("/api/seo-articles")
def api_list_seo():
    from ..services.seo_articles import list_articles
    return {"items": list_articles()}


@app.get("/sitemap.xml")
def serve_sitemap():
    from ..services.seo_articles import build_sitemap_entries
    base = "https://lewislunora.onrender.com"
    static_pages = [
        ("/", "1.0"), ("/pricing.html", "0.9"), ("/novels.html", "0.8"),
        ("/proposals/ops-managed.html", "0.9"), ("/proposals/ai-customer-service.html", "0.9"),
        ("/index.html", "0.8"), ("/ai-story.html", "0.7"), ("/ai-chat.html", "0.7"),
        ("/ai-tools.html", "0.7"), ("/personal-tools.html", "0.7"),
        ("/thoughts/", "0.8"), ("/guides/", "0.7"), ("/community/", "0.7"),
        ("/affiliate.html", "0.6"), ("/shop.html", "0.7"), ("/links.html", "0.6"),
        ("/support.html", "0.6"),
        ("/govdata", "0.8"), ("/product/", "0.9"), ("/social/", "0.7"),
        ("/ai-code-review/", "0.7"), ("/ai-brand/", "0.6"), ("/99u/", "0.6"),
        ("/matching.html", "0.6"), ("/app.html", "0.6"), ("/security-portfolio.html", "0.7"),
        ("/seo-setup.html", "0.5"),
    ]
    # 自動帶入內容目錄下的頁面，避免新增文章卻忘了加進 sitemap（索引漏掉的常見原因）
    try:
        seen = {p for p, _ in static_pages}
        for folder in ("guides", "proposals", "operations", "ai-brand", "product", "social"):
            d = DOCS_DIR / folder
            if not d.is_dir():
                continue
            for fp in sorted(d.glob("*.html")):
                url = f"/{folder}/{fp.name}"
                if url not in seen:
                    seen.add(url)
                    static_pages.append((url, "0.6"))
    except Exception as e:
        logger.warning(f"sitemap scan failed: {e}")
    urls = "".join(
        f"<url><loc>{base}{p}</loc><priority>{pr}</priority></url>"
        for p, pr in static_pages
    )
    for a in build_sitemap_entries():
        urls += (
            f'<url><loc>{base}/thoughts/{a["slug"]}</loc>'
            "<lastmod>" + (a.get("updated_at") or "")[:10] + "</lastmod>"
            f'<priority>0.7</priority></url>'
        )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"{urls}</urlset>"
    )
    return Response(content=xml, media_type="application/xml")


@app.get("/llms.txt")
def serve_llms_txt():
    """GEO：給 AI 爬蟲的精簡索引。DB 新文章即時帶入，不必等 commit。"""
    from ..services.seo_geo import load_manifest, render_llms
    from ..services.seo_articles import list_articles

    try:
        articles = list_articles()
    except Exception as e:
        logger.warning(f"llms.txt articles failed: {e}")
        articles = []
    text = render_llms(load_manifest(), articles)
    return Response(content=text, media_type="text/plain; charset=utf-8")


@app.get("/llms-full.txt")
def serve_llms_full():
    """GEO：完整索引，含 FAQ 問答與文章摘要，供 AI 引用。"""
    from ..services.seo_geo import load_manifest, render_llms
    from ..services.seo_articles import list_articles

    try:
        articles = list_articles()
    except Exception as e:
        logger.warning(f"llms-full.txt articles failed: {e}")
        articles = []
    text = render_llms(load_manifest(), articles, full=True)
    return Response(content=text, media_type="text/plain; charset=utf-8")


@app.get("/indexnow-{key}.txt")
def serve_indexnow_key(key: str):
    """IndexNow 驗證檔；key 不符時不干擾其他靜態 .txt。"""
    suffix = INDEXNOW_KEY.removeprefix("indexnow-") if INDEXNOW_KEY else ""
    if not suffix or key != suffix:
        raise HTTPException(404)
    return Response(content=INDEXNOW_KEY, media_type="text/plain; charset=utf-8")


class SeoSubmitRequest(BaseModel):
    urls: list[str] | None = None


@app.post("/api/seo/submit")
def api_seo_submit(request: Request, body: SeoSubmitRequest | None = None):
    """管理員手動通知所有搜尋引擎（IndexNow + sitemap ping）。"""
    _require_admin(request)
    from ..services.search_ping import indexnow_submit, ping_sitemap, sitemap_urls

    urls = body.urls if body and body.urls else sitemap_urls()[:100]
    return {"indexnow": indexnow_submit(urls), "ping": ping_sitemap()}


@app.get("/api/seo/config-status")
def api_seo_config_status():
    """設定精靈用：只回是否已設定，不回傳任何驗證碼內容。"""
    from ..services.seo_geo import VERIFICATION_META

    try:
        html = (DOCS_DIR / "index.html").read_text(encoding="utf-8")
    except OSError:
        html = ""
    verifications = {
        engine: bool(
            re.search(
                r'<meta\b[^>]*\bname=["\']' + re.escape(meta_name) + r'["\']',
                html,
                re.I,
            )
        )
        for engine, meta_name in VERIFICATION_META.items()
    }
    key_files = sorted(p.name for p in DOCS_DIR.glob("indexnow-*.txt") if p.is_file())
    return {
        "origin": "https://lewislunora.onrender.com",
        "verifications": verifications,
        "indexnow": {
            "configured": bool(key_files),
            "key_file": f"/{key_files[0]}" if key_files else None,
        },
        "endpoints": {
            "sitemap": "/sitemap.xml",
            "llms": "/llms.txt",
            "llms_full": "/llms-full.txt",
        },
    }


class SEOGenerateRequest(BaseModel):
    pass


@app.post("/api/seo-articles/generate")
def api_generate_seo(request: Request, body: SEOGenerateRequest):
    _require_admin(request)
    from ..services.seo_articles import generate_seo_article
    art = generate_seo_article()
    if not art:
        return JSONResponse({"status": "error", "message": "生成失敗或無可用主題"}, status_code=429)
    return {"status": "ok", "article": art}


class GameQuestion(BaseModel):
    topic: str
    question: str


@app.post("/api/game/questions")
async def game_20questions(body: GameQuestion):
    from ..ai.generator import AIContentGenerator
    gen = AIContentGenerator()
    if not gen.is_available():
        return JSONResponse({"answer": "不確定", "hint_level": 0, "fallback": True})
    prompt = (
        f"你正在玩 20 問遊戲。你心裡想的是「{body.topic}」。\n"
        f"玩家問：{body.question}\n\n"
        f"請用「是」「否」「不確定」其中一個詞回答。\n"
        f"如果問題與「{body.topic}」直接相關，回答「是」或「否」。\n"
        f"如果問題模糊或無法確定，回答「不確定」。\n"
        f"只回答一個詞，不要加任何解釋。"
    )
    try:
        resp = gen.generate("custom", {"prompt": prompt})
        answer = resp.strip() if resp else "不確定"
        if answer not in ("是", "否"):
            answer = "不確定"
        return JSONResponse({"answer": answer, "hint_level": 0})
    except Exception:
        return JSONResponse({"answer": "不確定", "hint_level": 0})


class CommentCreate(BaseModel):
    page_path: str
    author_name: str = "匿名"
    content: str
    parent_id: Optional[int] = None


class ReactionToggle(BaseModel):
    page_path: str
    emoji: str


class FeedPostCreate(BaseModel):
    content: str
    post_type: str = "tip"
    author: str = "翔川 Neo"


class ThreadCreate(BaseModel):
    title: str
    content: str
    author_name: str = "匿名"
    is_anonymous: bool = True


class ThreadReplyCreate(BaseModel):
    content: str
    author_name: str = "匿名"
    is_anonymous: bool = True


class ChatOpen(BaseModel):
    user_id: int


class MessageSend(BaseModel):
    conversation_id: Optional[int] = None
    to_user_id: Optional[int] = None
    body: str


class FollowToggle(BaseModel):
    user_id: int


class ProfileUpdate(BaseModel):
    name: Optional[str] = None
    bio: Optional[str] = None
    avatar: Optional[str] = None


class FeedCommentCreate(BaseModel):
    content: str


@app.post("/api/comments")
def create_comment(data: CommentCreate):
    if _is_user_input_spam(data.content) or _is_user_input_spam(data.author_name):
        return JSONResponse(status_code=200, content={"status": "ok", "comment": None, "filtered": True})
    cid = execute(
        "INSERT INTO comments (page_path, author_name, content, parent_id) VALUES (?, ?, ?, ?)",
        [data.page_path, data.author_name.strip() or "匿名", data.content, data.parent_id],
    )
    row = fetch_one("SELECT * FROM comments WHERE id=?", [cid])
    try:
        notify_owner_async("comment", {
            "author_name": data.author_name.strip() or "匿名",
            "content": data.content,
            "page_path": data.page_path,
        }, url=f"https://lewislunora.onrender.com{data.page_path}")
    except Exception:
        pass
    return {"status": "ok", "comment": row}


@app.get("/api/comments")
def list_comments(path: str = ""):
    if not path:
        return {"items": []}
    rows = fetch(
        "SELECT * FROM comments WHERE page_path=? ORDER BY created_at ASC",
        [path],
    )
    tree = {}
    top = []
    for r in rows:
        r["replies"] = []
        tree[r["id"]] = r
    for r in rows:
        if r["parent_id"] and r["parent_id"] in tree:
            tree[r["parent_id"]]["replies"].append(r)
        else:
            top.append(r)
    return {"items": top}


@app.delete("/api/comments/{comment_id}")
def delete_comment(request: Request, comment_id: int):
    _require_admin(request)
    execute("DELETE FROM comments WHERE id=?", [comment_id])
    return {"status": "deleted"}


@app.post("/api/reactions/toggle")
def toggle_reaction(data: ReactionToggle):
    existing = fetch_one(
        "SELECT id FROM reactions WHERE page_path=? AND emoji=?",
        [data.page_path, data.emoji],
    )
    if existing:
        execute("DELETE FROM reactions WHERE id=?", [existing["id"]])
        return {"status": "removed"}
    execute(
        "INSERT INTO reactions (page_path, emoji) VALUES (?, ?)",
        [data.page_path, data.emoji],
    )
    return {"status": "added"}


@app.get("/api/reactions")
def get_reactions(path: str = ""):
    if not path:
        return {"items": []}
    rows = fetch(
        "SELECT emoji, COUNT(*) as count FROM reactions WHERE page_path=? GROUP BY emoji ORDER BY count DESC",
        [path],
    )
    return {"items": rows}


@app.post("/api/community/threads")
def create_thread(data: ThreadCreate):
    if _is_user_input_spam(data.title) or _is_user_input_spam(data.content):
        return JSONResponse(status_code=200, content={"status": "ok", "thread": None, "filtered": True})
    tid = execute(
        "INSERT INTO community_threads (title, content, author_name, is_anonymous) VALUES (?, ?, ?, ?)",
        [data.title, data.content, data.author_name.strip() or "匿名", int(data.is_anonymous)],
    )
    row = fetch_one("SELECT * FROM community_threads WHERE id=?", [tid])
    try:
        notify_owner_async("thread", {
            "title": data.title,
            "content": data.content,
            "author_name": data.author_name.strip() or "匿名",
        }, url=f"https://lewislunora.onrender.com/community/?thread={tid}")
    except Exception:
        pass
    return {"status": "ok", "thread": row}


@app.get("/api/community/threads")
def list_threads(sort: str = "latest", page: int = 1, per_page: int = 20):
    offset = (page - 1) * per_page
    order = "created_at DESC"
    if sort == "hot":
        order = "(view_count + reply_count * 2) DESC, created_at DESC"
    items = fetch(
        f"SELECT * FROM community_threads ORDER BY {order} LIMIT ? OFFSET ?",
        [per_page, offset],
    )
    total = fetch("SELECT COUNT(*) as c FROM community_threads")[0]["c"]
    return {"items": items, "total": total, "page": page}


@app.get("/api/community/threads/{thread_id}")
def get_thread(thread_id: int):
    thread = fetch_one("SELECT * FROM community_threads WHERE id=?", [thread_id])
    if not thread:
        raise HTTPException(404, "Thread not found")
    execute("UPDATE community_threads SET view_count = view_count + 1 WHERE id=?", [thread_id])
    thread["view_count"] += 1
    replies = fetch(
        "SELECT * FROM community_replies WHERE thread_id=? ORDER BY created_at ASC",
        [thread_id],
    )
    thread["replies"] = replies
    return thread


@app.post("/api/community/threads/{thread_id}/reply")
def reply_to_thread(thread_id: int, data: ThreadReplyCreate):
    thread = fetch_one("SELECT id FROM community_threads WHERE id=?", [thread_id])
    if not thread:
        raise HTTPException(404, "Thread not found")
    if _is_user_input_spam(data.content) or _is_user_input_spam(data.author_name):
        return JSONResponse(status_code=200, content={"status": "ok", "id": None, "filtered": True})
    rid = execute(
        "INSERT INTO community_replies (thread_id, content, author_name, is_anonymous) VALUES (?, ?, ?, ?)",
        [thread_id, data.content, data.author_name.strip() or "匿名", int(data.is_anonymous)],
    )
    execute("UPDATE community_threads SET reply_count = reply_count + 1 WHERE id=?", [thread_id])
    try:
        notify_owner_async("reply", {
            "content": data.content,
            "author_name": data.author_name.strip() or "匿名",
        }, url=f"https://lewislunora.onrender.com/community/?thread={thread_id}")
    except Exception:
        pass
    return {"status": "ok", "id": rid}


@app.post("/api/community/threads/{thread_id}/upvote")
def upvote_thread(thread_id: int):
    thread = fetch_one("SELECT id FROM community_threads WHERE id=?", [thread_id])
    if not thread:
        raise HTTPException(404, "Thread not found")
    execute("UPDATE community_threads SET view_count = view_count + 1 WHERE id=?", [thread_id])
    return {"status": "ok"}


def _current_user(request: Request, token: str = ""):
    """從 Bearer header、cookie 或 query token 取得登入使用者。

    Bearer 是給 GH Pages 靜態後台用的：跨站第三方 Cookie 常被瀏覽器擋，
    但 localStorage 的 token 可以透過 header 穩定帶過來。
    """
    if not token:
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
    if not token:
        token = request.cookies.get("token", "")
    if not token:
        return None
    return fetch_one("SELECT id, username, email, name, avatar, bio, plan FROM users WHERE token=? AND is_active=1", (token,))


def _user_dict(u):
    if not u:
        return None
    email_prefix = u["email"].split("@")[0] if u["email"] else ""
    name = u["name"] or email_prefix or u["username"] or "使用者"
    return {"id": u["id"], "name": name,
            "username": u["username"], "email": u["email"] or "", "avatar": u["avatar"] or "", "bio": u["bio"] or "",
            "plan": u.get("plan") or "free", "is_bot": bool(u.get("is_bot"))}


def _require_user(request: Request):
    u = _current_user(request)
    if not u:
        raise HTTPException(401, "請先登入")
    return u


def _require_admin(request: Request):
    u = _require_user(request)
    full = fetch_one("SELECT is_admin FROM users WHERE id=?", (u["id"],))
    if not full or not full.get("is_admin"):
        raise HTTPException(403, "需要管理員權限")
    return u


def _get_or_create_conversation(me_id, other_id):
    row = fetch_one(
        "SELECT id FROM conversations WHERE (user_a=? AND user_b=?) OR (user_a=? AND user_b=?)",
        (me_id, other_id, other_id, me_id),
    )
    if row:
        return row["id"]
    return execute("INSERT INTO conversations (user_a, user_b) VALUES (?, ?)",
                   (min(me_id, other_id), max(me_id, other_id)))


def _ai_bot_dm_reply(bot: dict, cid: int, history: list) -> None:
    """背景執行：讓 AI 夥伴回覆私訊。"""
    try:
        from ..services.ai_social import bot_reply_to_dm
        bot_reply_to_dm(bot, cid, history)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"ai bot dm reply failed: {exc}")


# ---------- 私訊聊天 ----------
@app.get("/api/chat/conversations")
def chat_conversations(request: Request):
    me = _require_user(request)
    rows = fetch(
        "SELECT c.id, c.last_message_at, "
        "u.id AS other_id, COALESCE(NULLIF(u.name,''), u.username) AS other_name, u.username AS other_username, u.avatar AS other_avatar, "
        "(SELECT m.body FROM messages m WHERE m.conversation_id=c.id ORDER BY m.id DESC LIMIT 1) AS last_body, "
        "(SELECT m.created_at FROM messages m WHERE m.conversation_id=c.id ORDER BY m.id DESC LIMIT 1) AS last_at, "
        "(SELECT COUNT(*) FROM messages m WHERE m.conversation_id=c.id AND m.sender_id<>? AND m.read_at IS NULL) AS unread "
        "FROM conversations c JOIN users u ON u.id = CASE WHEN c.user_a=? THEN c.user_b ELSE c.user_a END "
        "WHERE c.user_a=? OR c.user_b=? ORDER BY c.last_message_at DESC",
        (me["id"], me["id"], me["id"], me["id"]),
    )
    return {"items": rows}


@app.get("/api/chat/conversations/{cid}/messages")
def chat_messages(cid: int, request: Request, before_id: int = 0, limit: int = 50):
    me = _require_user(request)
    conv = fetch_one("SELECT * FROM conversations WHERE id=?", (cid,))
    if not conv or (conv["user_a"] != me["id"] and conv["user_b"] != me["id"]):
        raise HTTPException(404, "對話不存在")
    if before_id:
        rows = fetch(
            "SELECT m.*, COALESCE(NULLIF(u.name,''), u.username) AS sender_name, u.avatar AS sender_avatar FROM messages m "
            "JOIN users u ON u.id=m.sender_id WHERE m.conversation_id=? AND m.id<? "
            "ORDER BY m.id DESC LIMIT ?",
            (cid, before_id, limit),
        )
        rows.reverse()
    else:
        rows = fetch(
            "SELECT m.*, COALESCE(NULLIF(u.name,''), u.username) AS sender_name, u.avatar AS sender_avatar FROM messages m "
            "JOIN users u ON u.id=m.sender_id WHERE m.conversation_id=? "
            "ORDER BY m.id DESC LIMIT ?",
            (cid, limit),
        )
        rows.reverse()
    execute("UPDATE messages SET read_at=datetime('now') WHERE conversation_id=? AND sender_id<>? AND read_at IS NULL",
            (cid, me["id"]))
    return {"items": rows}


@app.post("/api/chat/send")
def chat_send(data: MessageSend, request: Request):
    me = _require_user(request)
    if not data.body.strip():
        raise HTTPException(400, "訊息不能為空")
    if _is_user_input_spam(data.body):
        return JSONResponse(status_code=200, content={"status": "ok", "message": None, "filtered": True})
    body = data.body.strip()[:2000]
    if data.conversation_id:
        conv = fetch_one("SELECT * FROM conversations WHERE id=?", (data.conversation_id,))
        if not conv or (conv["user_a"] != me["id"] and conv["user_b"] != me["id"]):
            raise HTTPException(404, "對話不存在")
        cid = conv["id"]
    else:
        if not data.to_user_id:
            raise HTTPException(400, "缺少接收者")
        if data.to_user_id == me["id"]:
            raise HTTPException(400, "不能傳訊息給自己")
        other = fetch_one("SELECT id FROM users WHERE id=? AND is_active=1", (data.to_user_id,))
        if not other:
            raise HTTPException(404, "使用者不存在")
        cid = _get_or_create_conversation(me["id"], data.to_user_id)
    mid = execute(
        "INSERT INTO messages (conversation_id, sender_id, body) VALUES (?, ?, ?)",
        (cid, me["id"], body),
    )
    execute("UPDATE conversations SET last_message_at=datetime('now') WHERE id=?", (cid,))
    row = fetch_one(
        "SELECT m.*, u.name AS sender_name, u.avatar AS sender_avatar FROM messages m "
        "JOIN users u ON u.id=m.sender_id WHERE m.id=?", (mid,))
    # 對方若是 AI 夥伴，背景生成一則回覆（不阻塞送出）
    try:
        conv = fetch_one("SELECT * FROM conversations WHERE id=?", (cid,))
        other_id = conv["user_b"] if conv["user_a"] == me["id"] else conv["user_a"]
        bot = fetch_one("SELECT * FROM users WHERE id=? AND is_bot=1", (other_id,))
        if bot:
            hist = fetch(
                "SELECT sender_id, body FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT 8",
                (cid,),
            )
            threading.Thread(
                target=_ai_bot_dm_reply,
                args=(dict(bot), cid, [dict(h) for h in reversed(hist)]),
                daemon=True,
            ).start()
    except Exception as exc:  # noqa: BLE001 - 回覆失敗不影響訊息送出
        logger.warning(f"bot dm scheduling failed: {exc}")
    return {"status": "ok", "message": row}


@app.post("/api/chat/open")
def chat_open(data: ChatOpen, request: Request):
    me = _require_user(request)
    if data.user_id == me["id"]:
        raise HTTPException(400, "不能與自己對話")
    other = fetch_one("SELECT id FROM users WHERE id=? AND is_active=1", (data.user_id,))
    if not other:
        raise HTTPException(404, "使用者不存在")
    cid = _get_or_create_conversation(me["id"], data.user_id)
    return {"conversation_id": cid}


@app.get("/api/chat/unread")
def chat_unread(request: Request):
    me = _current_user(request)
    if not me:
        return {"unread": 0}
    row = fetch_one(
        "SELECT COUNT(*) AS c FROM messages m JOIN conversations c ON c.id=m.conversation_id "
        "WHERE (c.user_a=? OR c.user_b=?) AND m.sender_id<>? AND m.read_at IS NULL",
        (me["id"], me["id"], me["id"]),
    )
    return {"unread": row["c"] if row else 0}


@app.post("/api/chat/suggest")
def chat_suggest(data: MessageSend, request: Request):
    me = _require_user(request)
    context = ""
    if data.conversation_id:
        conv = fetch_one("SELECT * FROM conversations WHERE id=?", (data.conversation_id,))
        if conv and (conv["user_a"] == me["id"] or conv["user_b"] == me["id"]):
            last = fetch(
                "SELECT m.body, u.name AS n FROM messages m JOIN users u ON u.id=m.sender_id "
                "WHERE m.conversation_id=? ORDER BY m.id DESC LIMIT 5", (data.conversation_id,))
            context = " | ".join(f"{r['n']}: {r['body'][:120]}" for r in reversed(last))
    if not ai_generator.is_available():
        return {"suggestion": "", "fallback": True}
    prompt = ("你是親切友善的交友聊天助手。根據以下對話脈絡，幫我寫一句自然的回覆建議（繁體中文，20-60 字，口語、真誠、不要罐頭話）：\n\n"
              f"對話：{context}\n\n回覆建議：")
    try:
        suggestion = ai_generator.generate("custom", {"prompt": prompt}).strip()
        return {"suggestion": suggestion, "fallback": False}
    except Exception:
        return {"suggestion": "", "fallback": True}


# ---------- 交友 / 追蹤 ----------
@app.get("/api/users")
def list_users(request: Request, q: str = "", page: int = 1, per_page: int = 30):
    me = _current_user(request)
    cond = "is_active=1"
    params = []
    if me:
        cond += " AND id<>?"
        params.append(me["id"])
    if q:
        cond += " AND (name LIKE ? OR username LIKE ? OR email LIKE ?)"
        like = f"%{q}%"
        params += [like, like, like]
    offset = (page - 1) * per_page
    rows = fetch(f"SELECT id, username, email, name, avatar, bio, plan, is_bot FROM users WHERE {cond} ORDER BY is_bot DESC, id DESC LIMIT ? OFFSET ?",
                 params + [per_page, offset])
    items = []
    for r in rows:
        item = _user_dict(r)
        if me:
            item["is_following"] = bool(fetch_one("SELECT id FROM follows WHERE follower_id=? AND following_id=?",
                                                  (me["id"], r["id"])))
        else:
            item["is_following"] = False
        items.append(item)
    total = fetch(f"SELECT COUNT(*) AS c FROM users WHERE {cond}", params)[0]["c"]
    return {"items": items, "total": total, "page": page}


@app.get("/api/users/{uid}")
def get_user_profile(uid: int, request: Request):
    me = _current_user(request)
    row = fetch_one("SELECT id, username, email, name, avatar, bio, plan, is_bot FROM users WHERE id=? AND is_active=1", (uid,))
    if not row:
        raise HTTPException(404, "使用者不存在")
    profile = _user_dict(row)
    profile["followers"] = fetch_one("SELECT COUNT(*) AS c FROM follows WHERE following_id=?", (uid,))["c"]
    profile["following"] = fetch_one("SELECT COUNT(*) AS c FROM follows WHERE follower_id=?", (uid,))["c"]
    profile["post_count"] = fetch_one("SELECT COUNT(*) AS c FROM feed_posts WHERE user_id=?", (uid,))["c"]
    profile["is_following"] = bool(me and fetch_one(
        "SELECT id FROM follows WHERE follower_id=? AND following_id=?", (me["id"], uid)))
    profile["is_me"] = bool(me and me["id"] == uid)
    return profile


@app.post("/api/users/{uid}/follow")
def follow_user(uid: int, request: Request):
    me = _require_user(request)
    if uid == me["id"]:
        raise HTTPException(400, "不能追蹤自己")
    other = fetch_one("SELECT id FROM users WHERE id=? AND is_active=1", (uid,))
    if not other:
        raise HTTPException(404, "使用者不存在")
    execute("INSERT OR IGNORE INTO follows (follower_id, following_id) VALUES (?, ?)", (me["id"], uid))
    return {"status": "following"}


@app.delete("/api/users/{uid}/follow")
def unfollow_user(uid: int, request: Request):
    me = _require_user(request)
    execute("DELETE FROM follows WHERE follower_id=? AND following_id=?", (me["id"], uid))
    return {"status": "unfollowed"}


@app.get("/api/me/following")
def my_following(request: Request):
    me = _require_user(request)
    rows = fetch(
        "SELECT u.id, u.name, u.username, u.avatar FROM follows f JOIN users u ON u.id=f.following_id "
        "WHERE f.follower_id=? ORDER BY f.created_at DESC", (me["id"],))
    return {"items": rows}


@app.put("/api/me/profile")
def update_my_profile(data: ProfileUpdate, request: Request):
    me = _require_user(request)
    name = (data.name or "").strip()[:40]
    bio = (data.bio or "").strip()[:200]
    if name:
        execute("UPDATE users SET name=?, bio=? WHERE id=?", (name, bio, me["id"]))
    else:
        execute("UPDATE users SET bio=? WHERE id=?", (bio, me["id"]))
    return {"status": "ok"}


# ---------- 動態牆 (Threads 風) ----------
def _feed_item(p, me):
    author_id = p["user_id"]
    author = None
    if author_id:
        u = fetch_one("SELECT id, name, username, email, avatar, bio, plan, is_bot FROM users WHERE id=?", (author_id,))
        if u:
            author = _user_dict(u)
    if not author:
        author = {"id": None, "name": p["author"], "username": "", "avatar": "", "bio": "",
                  "plan": "free", "is_bot": False}
    likes = fetch("SELECT COUNT(*) AS c FROM reactions WHERE page_path=? AND emoji='❤'",
                  (f"feed:{p['id']}",))
    like_count = likes[0]["c"] if likes else 0
    liked = bool(me and fetch_one(
        "SELECT id FROM reactions WHERE page_path=? AND emoji='❤' AND user_id=?", (f"feed:{p['id']}", me["id"])))
    comment_count = fetch_one("SELECT COUNT(*) AS c FROM comments WHERE page_path=?", (f"feed:{p['id']}",))["c"]
    return {
        "id": p["id"], "content": p["content"], "post_type": p["post_type"],
        "author": author, "created_at": p["created_at"],
        "like_count": like_count, "liked": liked, "comment_count": comment_count,
    }


@app.post("/api/feed")
def create_feed_post(data: FeedPostCreate, request: Request):
    me = _current_user(request)
    if not data.content.strip():
        raise HTTPException(400, "內容不能為空")
    content = data.content.strip()[:2000]
    if _is_user_input_spam(content):
        return JSONResponse(status_code=200, content={"status": "ok", "post": None, "filtered": True})
    post_type = data.post_type if data.post_type in ("life", "tech", "idea", "auto", "tip", "note", "chat") else "life"
    user_id = me["id"] if me else None
    author = (me["name"] or me["username"] or data.author) if me else data.author
    pid = execute(
        "INSERT INTO feed_posts (user_id, content, post_type, author) VALUES (?, ?, ?, ?)",
        [user_id, content, post_type, author],
    )
    row = fetch_one("SELECT * FROM feed_posts WHERE id=?", (pid,))
    return {"status": "ok", "post": _feed_item(row, me)}


@app.get("/api/feed")
def list_feed_posts(request: Request, page: int = 1, per_page: int = 20, type: str = ""):
    me = _current_user(request)
    offset = (page - 1) * per_page
    allowed = {"life", "tech", "idea", "auto", "tip", "note", "chat"}
    if type in allowed:
        rows = fetch(
            "SELECT * FROM feed_posts WHERE post_type=? ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            [type, per_page, offset],
        )
        total = fetch_one("SELECT COUNT(*) AS c FROM feed_posts WHERE post_type=?", [type])["c"]
    else:
        rows = fetch("SELECT * FROM feed_posts ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?", [per_page, offset])
        total = fetch_one("SELECT COUNT(*) AS c FROM feed_posts")["c"]
    return {"items": [_feed_item(p, me) for p in rows], "total": total, "page": page}


@app.post("/api/feed/{pid}/like")
def toggle_feed_like(pid: int, request: Request):
    me = _require_user(request)
    post = fetch_one("SELECT id FROM feed_posts WHERE id=?", (pid,))
    if not post:
        raise HTTPException(404, "貼文不存在")
    path = f"feed:{pid}"
    existing = fetch_one("SELECT id FROM reactions WHERE page_path=? AND emoji='❤' AND user_id=?", (path, me["id"]))
    if existing:
        execute("DELETE FROM reactions WHERE id=?", (existing["id"],))
        return {"status": "removed", "liked": False}
    execute("INSERT INTO reactions (page_path, emoji, user_id) VALUES (?, '❤', ?)", (path, me["id"]))
    return {"status": "added", "liked": True}


@app.post("/api/feed/{pid}/comment")
def comment_feed_post(pid: int, data: FeedCommentCreate, request: Request):
    me = _require_user(request)
    post = fetch_one("SELECT id FROM feed_posts WHERE id=?", (pid,))
    if not post:
        raise HTTPException(404, "貼文不存在")
    content = (data.content or "").strip()[:500]
    if not content:
        raise HTTPException(400, "留言不能為空")
    if _is_user_input_spam(content):
        return JSONResponse(status_code=200, content={"status": "ok", "filtered": True})
    cid = execute(
        "INSERT INTO comments (page_path, author_name, content, user_id) VALUES (?, ?, ?, ?)",
        (f"feed:{pid}", me["name"] or me["username"] or "匿名", content, me["id"]),
    )
    return {"status": "ok", "comment_id": cid}


@app.get("/api/feed/{pid}/comments")
def feed_comments(pid: int, request: Request):
    rows = fetch(
        "SELECT c.*, u.avatar AS user_avatar FROM comments c "
        "LEFT JOIN users u ON u.id=c.user_id WHERE c.page_path=? ORDER BY c.id ASC",
        (f"feed:{pid}",),
    )
    return {"items": rows}


# ---------- AI 社交夥伴 ----------
class BotChatOpen(BaseModel):
    username: str = ""


@app.get("/api/social/bots")
def social_bots():
    from ..services.ai_social import list_bots
    return {"items": list_bots()}


@app.post("/api/social/chat-with-bot")
def chat_with_bot(data: BotChatOpen, request: Request):
    me = _require_user(request)
    from ..services.ai_social import get_bot, greeting_for
    bot = get_bot(data.username)
    if not bot:
        raise HTTPException(404, "找不到 AI 夥伴")
    cid = _get_or_create_conversation(me["id"], bot["id"])
    has_msg = fetch_one("SELECT id FROM messages WHERE conversation_id=? LIMIT 1", (cid,))
    if not has_msg:
        execute(
            "INSERT INTO messages (conversation_id, sender_id, body) VALUES (?, ?, ?)",
            (cid, bot["id"], greeting_for(dict(bot))),
        )
    return {
        "conversation_id": cid,
        "bot": {"id": bot["id"], "name": bot["name"], "avatar": bot["avatar"], "bio": bot["bio"]},
    }


# ---------- 名單收集（Email 訂閱） ----------
class SubscribeRequest(BaseModel):
    email: str
    source: str = "direct"


@app.post("/api/subscribe")
def subscribe(data: SubscribeRequest):
    email = (data.email or "").strip().lower()
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        raise HTTPException(400, "Email 格式不正確")
    existing = fetch_one("SELECT id FROM subscribers WHERE email=?", [email])
    if not existing:
        execute("INSERT INTO subscribers (email, source) VALUES (?, ?)", [email, data.source or "direct"])
        # 新訂閱者：立即寄歡迎信（SMTP 未設好就只記錄，不影響訂閱本身）
        from ..services.promo import welcome_email as _welcome
        from ..services.email_service import send_generic_email as _send
        try:
            _w = _welcome()
            _send(_w["subject"], _w["text"])
        except Exception:
            pass
    return {"status": "ok", "subscribed": True, "email": email}


@app.get("/api/subscribers/count")
def subscriber_count():
    total = fetch_one("SELECT COUNT(*) AS c FROM subscribers")["c"]
    return {"total": total}


@app.get("/api/admin/subscribers")
def admin_subscribers(request: Request):
    _require_admin(request)
    items = fetch(
        "SELECT id, email, source, unsubscribed_at, created_at FROM subscribers "
        "ORDER BY created_at DESC LIMIT 200"
    )
    total = fetch_one("SELECT COUNT(*) AS c FROM subscribers")["c"]
    return {"items": items, "total": total}


@app.post("/api/ai/summarize")
async def ai_summarize(request: Request):
    body = await request.json()
    text = body.get("text", "")
    lang = body.get("language", "zh-TW")
    if not text.strip():
        return {"summary": "", "fallback": True}
    if not ai_generator.is_available():
        lang_label = {"zh-TW": "繁體中文", "zh-CN": "簡體中文", "en": "英文"}.get(lang, lang)
        return {"summary": f"（AI 摘要功能需要設定 GROQ_API_KEY）", "fallback": True}
    prompt = f"請用{lang}用 3 句話簡短總結以下內容：\n\n{text[:3000]}"
    try:
        summary = ai_generator.generate("custom", {"prompt": prompt})
        return {"summary": summary.strip(), "fallback": False}
    except Exception as e:
        return {"summary": "", "fallback": True, "error": str(e)}


@app.post("/api/ai/recommend")
async def ai_recommend(request: Request):
    body = await request.json()
    path = body.get("path", "")
    lang = body.get("language", "zh-TW")
    if not path:
        return {"items": []}
    exclude = [path]
    rows = fetch(
        "SELECT page_path, COUNT(*) as score FROM article_views WHERE page_path != ? GROUP BY page_path ORDER BY score DESC LIMIT 5",
        [path],
    )
    items = []
    for r in rows:
        items.append({"path": r["page_path"], "reason": f"其他讀者也閱覽了此內容"})
    return {"items": items}


@app.post("/api/analytics/article-view")
async def track_article_view(request: Request):
    body = await request.json()
    path = body.get("path", "/")
    execute("INSERT INTO article_views (page_path) VALUES (?)", [path])
    return {"ok": True}


# ── AI Code Review ──────────────────────────────────────────────────────
class AIReviewRequest(BaseModel):
    diff: str
    description: str = ""
    project: str = ""
    mr_iid: str = ""
    language: str = ""

@app.post("/api/ai-review")
async def ai_code_review(req: AIReviewRequest):
    from ..config import GROQ_API_KEY, GROQ_MODEL
    if not GROQ_API_KEY:
        return {"review": "⚠️ AI Code Review 未啟用（需要設定 GROQ_API_KEY）", "fallback": True}
    try:
        from groq import Groq
        client = Groq(api_key=GROQ_API_KEY)

        prompt = f"""你是一個專業的 Senior Code Reviewer。請針對以下 Merge Request 進行程式碼審查。

MR 描述：
{req.description or "(無描述)"}

Diff 變更：
{req.diff[:8000]}

請輸出以下結構（繁體中文）：

## 🔍 審查結果

### ✅ 優點
- （列出 1-2 個優點）

### ⚠️ 需要改善
- （列出問題，含檔案與行號）
- 每個問題附上風險等級：🟢 建議 / 🟡 注意 / 🔴 嚴重

### 💡 建議改善範例
- （如果發現問題，給出 diff 格式的建議寫法）

### 📊 總結
- 總變更檔案數、建議數量、主要風險領域

如果沒有重大問題，回覆「✅ 程式碼品質良好，無重大問題。」"""

        resp = client.chat.completions.create(
            model=GROQ_MODEL,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=2048,
            temperature=0.3,
        )
        review = resp.choices[0].message.content or "（AI 無法生成審查）"
        return {"review": review, "fallback": False}

    except Exception as e:
        logger.warning("ai-review failed: %s (rate_limit=%s)", type(e).__name__,
                       "429" in str(e))
        return {"review": "⚠️ AI Review 目前忙碌或額度已滿，請稍後再試。", "fallback": True}


# ── Auto Promote ────────────────────────────────────────────────────────
PROMO_TOPICS = [
    "一人公司的 AI 自動化——每天省 4 小時的 3 個系統",
    "Code Review 太慢？用 AI 把 30 分鐘變成 10 分鐘",
    "為什麼你的 AI 客服沒有效？90% 的人少了這一步",
    "一人公司不需要工程團隊——你只需要這套 AI 系統",
    "工程師如何用 Threads 接到第一個付費客戶？",
    "AI 自動化導入失敗的 3 個常見原因",
    "從接案到 SaaS：一人工程師的獲利路徑",
    "資料庫報表整理太花時間？把這個交給 AI",
    "一人公司最該外包的不是會計，是客服",
    "寫了 10 年 Code，我學到最重要的事：別自己扛全部",
    "中小企業的備份真的能還原嗎？9 成的人沒試過",
    "半夜系統當機，為什麼 MTTR 30 分鐘能做到？",
    "發版還要拜拜？Blue/Green 部署讓上線無痛",
    "SLA 99.95% 是什麼概念？你的系統離它多遠",
    "維運總監級健檢：你最該先修的 3 個系統地雷",
    "傳產上雲/上 ERP，最容易踩的 5 個維運坑",
    "從帶 12 人團隊到自己創業：維運直覺教會我的事",
    "監控裝了一堆但沒人看告警？問題出在這裡",
    "遊戲/電商上線前，最貴的坑都在系統維運",
    "為什麼我不賣技術，賣「你的生意半夜不當機」",
    "我讓 AI 每天寫一章小說，七天後它開始自己埋伏筆",
    "追 AI 寫的連載小說是什麼體驗？每天一章，還真的會上癮",
    "一台會說話的伺服器！AI 連載小說開局神器",
    "用 GROQ 寫作，AI 連續劇般的章節每天都在更新",
    "重生之我在維運部打雜的日子——AI 寫出了最懂工程師的梗",
    "不只寫程式，AI 現在連小說都能每天連載不間斷",
]
PROMO_LANDING = {
    "reference": "https://lewislunora.onrender.com/",
    "ai": "https://lewislunora.onrender.com/proposals/ai-customer-service.html",
    "ops": "https://lewislunora.onrender.com/proposals/ops-managed.html",
    "novel": "https://lewislunora.onrender.com/novels.html",
}


def _promo_landing(topic):
    """Pick the right landing page for a generated promo topic."""
    if any(k in topic for k in ("維運", "備份", "當機", "發版", "SLA", "MTTR", "上線", "告警", "ERP", "監控", "地雷", "雲")):
        return PROMO_LANDING["ops"]
    if any(k in topic for k in ("AI 客服", "客服")):
        return PROMO_LANDING["ai"]
    if any(k in topic for k in ("小說", "連載", "寫作", "小說開局", "重生", "伺服器")):
        return PROMO_LANDING["novel"]
    return PROMO_LANDING["reference"]

@app.get("/api/auto-promote")
def auto_promote(request: Request):
    _require_admin(request)
    from ..config import GROQ_API_KEY, GROQ_MODEL
    import random
    topic = random.choice(PROMO_TOPICS)
    landing = _promo_landing(topic)
    if not GROQ_API_KEY:
        return {"ok": False, "error": "GROQ_API_KEY not set", "body": "", "topic": topic}

    try:
        from groq import Groq
        client = Groq(api_key=GROQ_API_KEY)
        prompt = f"""你是一個擅長在 Threads 上推廣 AI 自動化與系統維運服務的文案高手。
請根據主題寫一篇 Threads 貼文（繁體中文，200 字內）。

主題：{topic}

風格：專業但有溫度，像在分享經驗，而不是廣告。
結構：開頭一句話抓住注意 → 2-3 句說明痛點或方法 → 結尾引導到免費諮詢。
不用 hashtag，不要 emoji 過多。
結尾固定加這行：
「👇 免費 30 分鐘諮詢/健檢 👉 {landing}」"""

        resp = client.chat.completions.create(
            model=GROQ_MODEL,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=500,
            temperature=0.7,
        )
        body = resp.choices[0].message.content or ""

        review = content_guard.review(
            body, source="api.auto_promote.generate", platform="threads", target="queue",
        )
        if review["blocked"]:
            return {"ok": False, "body": body, "topic": topic,
                    "blocked": True, "detail": content_guard.detail(review),
                    "review": review}

        execute(
            "INSERT INTO promo_queue (platform, body, status) VALUES ('threads', ?, 'pending')",
            [body]
        )
        return {"ok": True, "body": body, "topic": topic}

    except Exception as e:
        return {"ok": False, "error": str(e), "body": "", "topic": topic}


@app.get("/api/auto-promote/queue")
def promo_queue(page: int = 1, per_page: int = 20):
    rows = fetch(
        "SELECT * FROM promo_queue ORDER BY created_at DESC LIMIT ? OFFSET ?",
        [per_page, (page - 1) * per_page]
    )
    total = fetch("SELECT COUNT(*) as c FROM promo_queue")[0]["c"]
    return {"items": rows, "total": total, "page": page}


@app.post("/api/auto-promote/post/{promo_id}")
def post_promo(request: Request, promo_id: int):
    """Post a generated promo to Threads (if credentials configured)."""
    _require_admin(request)
    from ..config import GROQ_API_KEY
    row = fetch_one("SELECT * FROM promo_queue WHERE id=?", [promo_id])
    if not row:
        raise HTTPException(404, "Promo not found")
    if row["status"] == "done":
        return {"ok": False, "error": "Already posted"}

    review = content_guard.review(
        row["body"], source="api.auto_promote.post", platform="threads",
        target=str(promo_id),
    )
    if review["blocked"]:
        execute(
            "UPDATE promo_queue SET status='blocked', error=? WHERE id=?",
            [f"content guard: {content_guard.detail(review)}", promo_id],
        )
        return {"ok": False, "blocked": True,
                "detail": content_guard.detail(review), "review": review}

    from ..platforms.browser_automation import ThreadsConnector
    from ..config import DATA_DIR
    config_path = DATA_DIR / "threads_config.json"
    if not config_path.exists():
        return {"ok": False, "error": "Threads credentials not configured. Set up at /admin/promo"}

    config = json.loads(config_path.read_text())
    connector = ThreadsConnector(config)
    try:
        result = connector.post(row["body"])
        execute(
            "UPDATE promo_queue SET status='done', posted_at=datetime('now') WHERE id=?",
            [promo_id]
        )
        return {"ok": True, "result": result}
    except Exception as e:
        execute(
            "UPDATE promo_queue SET status='failed', error=? WHERE id=?",
            [str(e), promo_id]
        )
        return {"ok": False, "error": str(e)}


@app.post("/api/short-content/generate")
def short_content_generate(request: Request):
    """產一篇 IG/Threads 風格短文 → 進網站 feed → 同步發布外部平台（admin）。"""
    _require_admin(request)
    from ..services.short_content import generate_and_publish
    result = generate_and_publish()
    if not result.get("ok"):
        raise HTTPException(502, result.get("error", "產生失敗"))
    return result


@app.post("/api/short-content/publish/{post_id}")
def short_content_publish(post_id: int, request: Request):
    """把一篇 feed 短文同步發布到外部平台（admin）。"""
    _require_admin(request)
    from ..services.short_content import _publish_to_platforms
    row = fetch_one("SELECT id, content FROM feed_posts WHERE id=?", (post_id,))
    if not row:
        raise HTTPException(404, "貼文不存在")
    review = content_guard.review(
        row["content"], source="api.short_content.publish", platform="external",
        target=str(post_id),
    )
    if review["blocked"]:
        return {"ok": False, "published": [], "blocked": True,
                "detail": content_guard.detail(review), "review": review}
    published = _publish_to_platforms(row["content"])
    return {"ok": True, "published": published}


# ── Scheduler auto-promote task ─────────────────────────────────────────
def _register_promo_task():
    """把內容引擎（短文／SEO／小說日更／促銷）註冊成 scheduler 鉤子。

    舊實作是 monkey-patch scheduler._loop，結果把 _loop 裡的 _keep_alive()
    （Render 免費層保活）與其他鉤子一起覆蓋掉，導致排程睡著、內容停產。
    現在改用 add_hook，_loop 本體保持單一來源。
    """
    if not scheduler:
        return

    def daily_promo():
        from ..config import GROQ_API_KEY
        if not GROQ_API_KEY:
            return
        try:
            today = fetch(
                "SELECT COUNT(*) as c FROM promo_queue WHERE date(created_at) = date('now')"
            )[0]["c"]
            if today > 0:
                return
            resp = auto_promote()
            from ..config import DATA_DIR
            config_path = DATA_DIR / "threads_config.json"
            if config_path.exists():
                row = fetch_one("SELECT id FROM promo_queue ORDER BY id DESC LIMIT 1")
                if row:
                    post_promo(row["id"])
        except Exception as e:
            logger.warning(f"tick promo failed: {e}")

    def short_feed_tick():
        """短文：清晨／中午／傍晚各一篇（台灣時段）。"""
        from ..config import GROQ_API_KEY
        if not GROQ_API_KEY:
            return
        try:
            from ..services.dayparts import mark_slot, should_run
            gate = should_run("short")
            if not gate["run"]:
                return
            from ..services.short_content import auto_short_daily
            r = auto_short_daily(max_per_day=4)
            if r.get("skipped"):
                return
            if not r.get("ok"):
                logger.warning(f"tick short_feed: {r.get('error')}")
                return
            mark_slot("short", gate["slot"])
            logger.info(f"tick short_feed: 產出完成（{gate['reason']}）")
        except Exception as e:
            logger.warning(f"tick short_feed failed: {e}")

    def seo_article_tick():
        """長文：每天上午一篇（台灣時段）。"""
        from ..config import GROQ_API_KEY
        if not GROQ_API_KEY:
            return
        try:
            from ..services.dayparts import mark_slot, should_run
            gate = should_run("seo")
            if not gate["run"]:
                return
            from ..services.seo_articles import auto_seo_daily
            r = auto_seo_daily(max_per_day=3)
            if r.get("skipped"):
                return
            if not r.get("ok"):
                logger.warning(f"tick seo_article: {r.get('error')}")
                return
            mark_slot("seo", gate["slot"])
            logger.info(f"tick seo_article: 產出完成（{gate['reason']}）")
        except Exception as e:
            logger.warning(f"tick seo_article failed: {e}")

    def novel_daily_tick():
        from ..config import GROQ_API_KEY
        if not GROQ_API_KEY:
            return
        try:
            from ..services.dayparts import mark_slot, should_run
            gate = should_run("novel")
            if not gate["run"]:
                return
            from ..services.serial_novel import SerialNovelEngine, repair_novel_state
            eng = SerialNovelEngine()
            repair_novel_state()
            novels = fetch("SELECT id FROM novels WHERE status='serializing'")
            wrote = 0
            for n in novels:
                try:
                    _ch, is_new = eng.ensure_chapter(n["id"])
                    wrote += 1 if is_new else 0
                except Exception as e:
                    logger.warning(f"tick novel {n['id']} failed: {e}")
            if wrote:
                mark_slot("novel", gate["slot"])
                logger.info(f"tick novel_chapter: {wrote} 部有新章（{gate['reason']}）")
        except Exception as e:
            logger.warning(f"tick novel_daily failed: {e}")

    # 每 15 分鐘一輪：短內容／SEO／小說日更（各自服務內有每日上限守門）
    scheduler.add_hook(15, "short_feed", short_feed_tick)
    scheduler.add_hook(15, "seo_article", seo_article_tick)
    scheduler.add_hook(15, "novel_chapter", novel_daily_tick)
    # 促銷文案：每天一輪（daily_promo 內部有「當天已有就不重複」守門）
    scheduler.add_hook(1440, "promo", daily_promo)

    def channel_push_tick():
        """免費社群管道自動發佈（Telegram／Bluesky）。沒憑證就跳過。"""
        try:
            from ..services.channels import auto_push
            r = auto_push()
            if not r.get("ok") and not r.get("channels"):
                logger.info(f"tick channel_push: {r.get('detail')}")
        except Exception as e:
            logger.warning(f"tick channel_push failed: {e}")

    # 每 30 分鐘檢查一次是否有新內容可推到已設定的免費管道
    scheduler.add_hook(30, "channel_push", channel_push_tick)

    def ai_social_tick():
        """AI 社交夥伴：自動發文與回覆真人貼文（每 20 分鐘一輪）。"""
        try:
            from ..services.ai_social import tick as ai_social_run
            r = ai_social_run()
            if r.get("posted") or r.get("replied"):
                logger.info(f"ai_social tick: {r}")
        except Exception as e:
            logger.warning(f"tick ai_social failed: {e}")

    scheduler.add_hook(20, "ai_social", ai_social_tick)

    def weekly_digest_email():
        """每週自動寄內容彙整到名單（Email 訂閱者）；目前訂閱者數為 0 就空轉。"""
        from ..database import fetch as _fetch
        subs = _fetch("SELECT email FROM subscribers WHERE unsubscribed_at IS NULL")
        if not subs:
            return {"ok": True, "sent": 0, "total": 0}
        from ..services.promo import weekly_digest as _wd
        from ..services.email_service import send_generic_email as _sg
        d = _wd()
        sent = 0
        for s in subs:
            r = _sg(f"📈 本週更新｜翔川 Neo（{s['email']}）", d["text"])
            if r.get("status") == "sent":
                sent += 1
        return {"ok": True, "sent": sent, "total": len(subs)}

    scheduler.add_hook(1440, "weekly_digest", weekly_digest_email)

# ── Web Roamer ──────────────────────────────────────────────────────────
@app.get("/api/roam/search")
def roam_search(query: str = ""):
    from ..services.web_roamer import WebRoamer
    roamer = WebRoamer(data_dir=DATA_DIR)
    results = roamer.search(query or None, max_results=10)
    return {"query": query, "results": results, "count": len(results)}


@app.post("/api/roam/visit")
async def roam_visit(request: Request):
    _require_admin(request)
    body = await request.json()
    url = body.get("url", "")
    if not url:
        raise HTTPException(400, "url required")
    from ..services.web_roamer import WebRoamer
    roamer = WebRoamer(data_dir=DATA_DIR)
    info = roamer.visit(url)
    return info


@app.post("/api/roam/generate")
async def roam_generate(request: Request):
    _require_admin(request)
    body = await request.json()
    from ..services.web_roamer import WebRoamer
    roamer = WebRoamer(data_dir=DATA_DIR)
    from ..config import GROQ_API_KEY, GROQ_MODEL
    reply = roamer.generate_reply(
        body.get("title", ""),
        body.get("content", ""),
        body.get("url", ""),
        groq_client=GROQ_API_KEY,
        groq_model=GROQ_MODEL,
    )
    return {"reply": reply or "（無法生成）"}


@app.post("/api/roam/post")
async def roam_post(request: Request):
    _require_admin(request)
    body = await request.json()
    url = body.get("url", "")
    reply = body.get("reply", "")
    from ..services.web_roamer import WebRoamer
    roamer = WebRoamer(data_dir=DATA_DIR)
    result = await roamer.post_reply_playwright(url, reply)
    return result


@app.post("/api/roam/run")
def roam_run(request: Request):
    """Full roam cycle: search → visit → generate → post."""
    _require_admin(request)
    from ..services.web_roamer import WebRoamer
    from ..config import GROQ_API_KEY, GROQ_MODEL
    roamer = WebRoamer(data_dir=DATA_DIR)
    result = roamer.roam(
        max_sites=5,
        groq_client=GROQ_API_KEY,
        groq_model=GROQ_MODEL,
    )
    posted = sum(1 for r in result["results"] if r.get("post_result", {}).get("ok"))
    result["posted_count"] = posted
    return result


# ==============================
# AI 理想型配對 API
# ==============================

class BaziRequest(BaseModel):
    birth_datetime: str  # ISO format: "1990-05-15T14:30:00"
    gender: str  # "male" or "female"
    birthplace: Optional[str] = None


class MatchingRequest(BaseModel):
    birth_datetime: str
    gender: str
    birthplace: Optional[str] = None
    preferences: list[str] = []  # 擇偶條件
    personality: list[str] = []  # 性格特質


@app.post("/api/bazi")
def api_bazi(req: BaziRequest):
    """八字排盤 API"""
    from ..services.bazi_engine import calculate_bazi
    try:
        result = calculate_bazi(
            birth_datetime=req.birth_datetime,
            gender=req.gender,
            birthplace=req.birthplace,
        )
        return result.to_dict()
    except Exception as e:
        raise HTTPException(400, str(e))


@app.post("/api/matching")
async def api_matching(req: MatchingRequest):
    """AI 理想型配對分析"""
    from ..services.bazi_engine import calculate_bazi
    from ..config import GROQ_API_KEY, GROQ_MODEL
    import groq

    # 1. 計算八字
    try:
        bazi = calculate_bazi(
            birth_datetime=req.birth_datetime,
            gender=req.gender,
            birthplace=req.birthplace,
        )
    except Exception as e:
        raise HTTPException(400, f"八字計算錯誤: {str(e)}")

    bazi_dict = bazi.to_dict()

    # 2. 用 AI 分析
    if not GROQ_API_KEY:
        raise HTTPException(500, "GROQ_API_KEY 未設定")

    preferences_text = "、".join(req.preferences) if req.preferences else "未指定"
    personality_text = "、".join(req.personality) if req.personality else "未指定"

    prompt = f"""你是專業的命理分析師與情感顧問。根據以下八字資料，進行深度分析。

## 八字資料
- 四柱：{bazi_dict['pillars']['year']} {bazi_dict['pillars']['month']} {bazi_dict['pillars']['day']} {bazi_dict['pillars']['hour']}
- 日主：{bazi_dict['day_master']['name']}（{bazi_dict['day_master']['element']}，{bazi_dict['day_master']['polarity']}）
- 五行分數：{json.dumps(bazi_dict['five_elements']['scores'], ensure_ascii=False)}
- 十神：{json.dumps([g['ten_god'] for g in bazi_dict['ten_gods']], ensure_ascii=False)}
- 日主強弱：{'偏強' if bazi_dict['strength_analysis']['is_strong'] else '偏弱'}
- 地支關係：{json.dumps([r['description'] for r in bazi_dict['relationships']], ensure_ascii=False)}

## 用戶擇偶條件
{preferences_text}

## 用戶性格特質
{personality_text}

## 請分析以下內容（使用 JSON 格式回傳）：

{{
  "personality_analysis": "根據八字分析這個人的性格特質（5-8 點，每點一句話，用換行分隔，不要用 JSON 陣列）",
  "ideal_partner": "根據八字分析的理想型畫像（具體描述外表氣質、性格、價值觀、生活方式，用換行分隔段落）",
  "matching_dimensions": {{
    "values": {{ "score": 0-100, "analysis": "價值觀契合度分析" }},
    "lifestyle": {{ "score": 0-100, "analysis": "生活風格匹配分析" }},
    "communication": {{ "score": 0-100, "analysis": "溝通方式相容分析" }},
    "emotion": {{ "score": 0-100, "analysis": "情感需求互補分析" }}
  }},
  "conflicts": ["潛在衝突點1", "潛在衝突點2"],
  "meeting_suggestion": "建議的認識管道與方式（用換行分隔段落）",
  "overall_score": 0-100,
  "overall_summary": "整體分析總結（2-3 句話）"
}}

注意：
1. 分析要具體，不要空泛
2. 結合八字五行與十神的特性
3. 如果用戶有提供擇偶條件和性格特質，要融入分析中
4. 保持專業但溫暖的語氣
5. 只回傳 JSON，不要有其他文字"""

    try:
        client = groq.Client(api_key=GROQ_API_KEY)
        response = client.chat.completions.create(
            model=GROQ_MODEL,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=2048,
            temperature=0.7,
        )
        ai_text = response.choices[0].message.content.strip()

        # 嘗試解析 JSON
        # 有時 AI 會在 JSON 前後加文字，嘗試提取
        if "```json" in ai_text:
            ai_text = ai_text.split("```json")[1].split("```")[0].strip()
        elif "```" in ai_text:
            ai_text = ai_text.split("```")[1].split("```")[0].strip()

        ai_result = json.loads(ai_text)

        # 修正：AI 有時會把完整 JSON 當字串放在某個欄位裡
        # 嘗試找到包含完整結構的欄位並展開
        for key in list(ai_result.keys()):
            val = ai_result[key]
            if isinstance(val, str) and val.strip().startswith("{"):
                try:
                    nested = json.loads(val)
                    if isinstance(nested, dict) and len(nested) > 2:
                        ai_result = nested
                        break
                except (json.JSONDecodeError, ValueError):
                    pass
    except json.JSONDecodeError as e:
        # 如果 JSON 解析失敗，回傳原始文字
        ai_result = {
            "personality_analysis": ai_text,
            "ideal_partner": "",
            "matching_dimensions": {},
            "conflicts": [],
            "meeting_suggestion": "",
            "overall_score": 0,
            "overall_summary": f"AI 分析完成，但格式解析失敗。原始回應：{ai_text[:500]}",
        }
    except Exception as e:
        raise HTTPException(500, f"AI 分析錯誤: {str(e)}")

    # 3. 儲存用戶資料
    try:
        execute(
            "INSERT INTO matching_records (birth_datetime, gender, bazi_data, ai_result, preferences, personality) VALUES (?, ?, ?, ?, ?, ?)",
            [
                req.birth_datetime,
                req.gender,
                json.dumps(bazi_dict, ensure_ascii=False),
                json.dumps(ai_result, ensure_ascii=False),
                json.dumps(req.preferences, ensure_ascii=False),
                json.dumps(req.personality, ensure_ascii=False),
            ],
        )
    except Exception:
        pass  # 儲存失敗不影響回應

    # 4. 回傳結果
    return {
        "bazi": bazi_dict,
        "analysis": ai_result,
    }


_register_promo_task()


# ─── Pages CMS API ──────────────────────────────────────────────

class PageCreate(BaseModel):
    slug: str
    title: str
    description: str = ""
    body: str = ""
    meta_title: str = ""
    meta_description: str = ""
    meta_image: str = ""
    layout: str = "default"
    status: str = "draft"
    sort_order: int = 0


@app.get("/api/pages")
def list_pages(status: str = None, page: int = 1, per_page: int = 50):
    where = ""
    params = []
    if status:
        where = "WHERE status=?"
        params.append(status)
    offset = (page - 1) * per_page
    items = fetch(f"SELECT id, slug, title, description, layout, status, sort_order, created_at, updated_at FROM pages {where} ORDER BY sort_order, created_at DESC LIMIT ? OFFSET ?", params + [per_page, offset])
    total = fetch(f"SELECT COUNT(*) as c FROM pages {where}", params)[0]["c"]
    return {"items": items, "total": total, "page": page}


@app.get("/api/pages/{page_id}")
def get_page(page_id: int):
    item = fetch_one("SELECT * FROM pages WHERE id=?", [page_id])
    if not item:
        raise HTTPException(404, "Page not found")
    return item


@app.get("/api/pages/by-slug/{slug}")
def get_page_by_slug(slug: str):
    item = fetch_one("SELECT * FROM pages WHERE slug=? AND status='published'", [slug])
    if not item:
        raise HTTPException(404, "Page not found")
    return item


@app.post("/api/pages")
def create_page(request: Request, data: PageCreate):
    _require_admin(request)
    existing = fetch_one("SELECT id FROM pages WHERE slug=?", [data.slug])
    if existing:
        raise HTTPException(409, "Slug already exists")
    pid = execute(
        "INSERT INTO pages (slug, title, description, body, meta_title, meta_description, meta_image, layout, status, sort_order) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [data.slug, data.title, data.description, data.body, data.meta_title, data.meta_description, data.meta_image, data.layout, data.status, data.sort_order]
    )
    return {"id": pid, "status": "created"}


@app.put("/api/pages/{page_id}")
def update_page(request: Request, page_id: int, data: PageCreate):
    _require_admin(request)
    existing = fetch_one("SELECT id FROM pages WHERE id=?", [page_id])
    if not existing:
        raise HTTPException(404, "Page not found")
    conflict = fetch_one("SELECT id FROM pages WHERE slug=? AND id!=?", [data.slug, page_id])
    if conflict:
        raise HTTPException(409, "Slug already exists")
    execute(
        "UPDATE pages SET slug=?, title=?, description=?, body=?, meta_title=?, meta_description=?, meta_image=?, layout=?, status=?, sort_order=?, updated_at=datetime('now') WHERE id=?",
        [data.slug, data.title, data.description, data.body, data.meta_title, data.meta_description, data.meta_image, data.layout, data.status, data.sort_order, page_id]
    )
    return {"status": "updated", "id": page_id}


@app.delete("/api/pages/{page_id}")
def delete_page(request: Request, page_id: int):
    _require_admin(request)
    execute("DELETE FROM pages WHERE id=?", [page_id])
    return {"status": "deleted"}


@app.post("/api/pages/{page_id}/publish")
def publish_page(request: Request, page_id: int):
    _require_admin(request)
    item = fetch_one("SELECT id FROM pages WHERE id=?", [page_id])
    if not item:
        raise HTTPException(404, "Page not found")
    execute("UPDATE pages SET status='published', updated_at=datetime('now') WHERE id=?", [page_id])
    return {"status": "published"}


@app.post("/api/pages/{page_id}/unpublish")
def unpublish_page(request: Request, page_id: int):
    _require_admin(request)
    item = fetch_one("SELECT id FROM pages WHERE id=?", [page_id])
    if not item:
        raise HTTPException(404, "Page not found")
    execute("UPDATE pages SET status='draft', updated_at=datetime('now') WHERE id=?", [page_id])
    return {"status": "draft"}


@app.get("/api/admin/check")
def admin_check(request: Request):
    u = _current_user(request)
    if not u:
        return {"admin": False}
    full = fetch_one("SELECT is_admin FROM users WHERE id=?", (u["id"],))
    return {"admin": bool(full and full.get("is_admin")), "user": _user_dict(u)}


@app.get("/api/admin/keys")
def admin_keys(request: Request):
    """授權總覽：每個金鑰是否已設定。只回布林，不回傳值或長度。"""
    _require_admin(request)
    from ..services.credential_catalog import credential_status

    return credential_status()


class VaultSetBody(BaseModel):
    value: str


@app.get("/api/admin/vault")
def admin_vault(request: Request):
    """站內金庫狀態：只回布林與來源，永不回值。"""
    _require_admin(request)
    from ..services import vault

    return vault.status()


@app.put("/api/admin/vault/{name}")
def admin_vault_set(request: Request, name: str, body: VaultSetBody):
    u = _require_admin(request)
    from ..services import vault

    actor = u.get("email") or u.get("username") or "admin"
    try:
        key = vault.set_secret(name, body.value, actor)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    _sync_scheduler_connectors()
    return {"status": "ok", "name": key, "source": "vault", "set": True}


@app.delete("/api/admin/vault/{name}")
def admin_vault_delete(request: Request, name: str):
    u = _require_admin(request)
    from ..services import vault

    actor = u.get("email") or u.get("username") or "admin"
    try:
        deleted = vault.delete_secret(name, actor)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not deleted:
        raise HTTPException(404, "金庫裡沒有這個名稱")
    _sync_scheduler_connectors()
    return {"status": "ok", "name": name.upper(), "deleted": True}


@app.post("/api/admin/vault/reload")
def admin_vault_reload(request: Request):
    _require_admin(request)
    from ..services import vault

    result = vault.hydrate_env()
    _sync_scheduler_connectors()
    return {"status": "ok", **result}


class BotSettingsBody(BaseModel):
    values: dict = {}


@app.get("/api/admin/bot-settings")
def admin_bot_settings(request: Request):
    _require_admin(request)
    from ..services import bot_config

    return {"items": bot_config.list_settings()}


@app.put("/api/admin/bot-settings")
def admin_bot_settings_set(request: Request, body: BotSettingsBody):
    u = _require_admin(request)
    from ..services import bot_config

    actor = u.get("email") or u.get("username") or "admin"
    try:
        result = bot_config.set_many(body.values, actor)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"status": "ok", **result}


@app.post("/api/admin/bot-settings/{key}/reset")
def admin_bot_setting_reset(request: Request, key: str):
    u = _require_admin(request)
    from ..services import bot_config

    actor = u.get("email") or u.get("username") or "admin"
    if not bot_config.reset(key, actor):
        raise HTTPException(404, "沒有這個設定")
    return {"status": "ok", "key": key}


class NotifyTemplateBody(BaseModel):
    subject: str = ""
    body: str = ""


@app.get("/api/admin/notify-templates")
def admin_notify_templates(request: Request):
    _require_admin(request)
    from ..services import notify_templates

    return {"items": notify_templates.list_templates()}


@app.put("/api/admin/notify-templates/{event}")
def admin_notify_template_set(request: Request, event: str, body: NotifyTemplateBody):
    u = _require_admin(request)
    from ..services import notify_templates

    actor = u.get("email") or u.get("username") or "admin"
    try:
        ok = notify_templates.set_template(event, body.subject, body.body, actor)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not ok:
        raise HTTPException(404, "沒有這個通知事件")
    return {"status": "ok", "event": event}


@app.post("/api/admin/notify-templates/{event}/reset")
def admin_notify_template_reset(request: Request, event: str):
    u = _require_admin(request)
    from ..services import notify_templates

    actor = u.get("email") or u.get("username") or "admin"
    if not notify_templates.reset_template(event, actor):
        raise HTTPException(404, "沒有這個通知事件")
    return {"status": "ok", "event": event}


class AITemplateBody(BaseModel):
    name: str
    prompt_template: str
    platform: str = ""
    category: str = ""


@app.get("/api/admin/templates")
def admin_templates(request: Request):
    _require_admin(request)
    return {"items": fetch("SELECT * FROM ai_templates ORDER BY id")}


@app.post("/api/admin/templates")
def admin_template_create(request: Request, body: AITemplateBody):
    u = _require_admin(request)
    name = body.name.strip()
    if not name or not body.prompt_template.strip():
        raise HTTPException(400, "名稱與模板內容都要填")
    if fetch_one("SELECT id FROM ai_templates WHERE name=?", [name]):
        raise HTTPException(409, "這個名稱已經存在")
    tid = execute(
        "INSERT INTO ai_templates (name, prompt_template, platform, category) VALUES (?, ?, ?, ?)",
        [name, body.prompt_template, body.platform, body.category],
    )
    execute(
        "INSERT INTO admin_audit(actor, target, action) VALUES(?, ?, ?)",
        [u.get("email") or u.get("username") or "admin", f"ai_template.{name}", "template_create"],
    )
    return {"status": "created", "id": tid}


@app.put("/api/admin/templates/{tid}")
def admin_template_update(request: Request, tid: int, body: AITemplateBody):
    u = _require_admin(request)
    if not fetch_one("SELECT id FROM ai_templates WHERE id=?", [tid]):
        raise HTTPException(404, "Not found")
    execute(
        "UPDATE ai_templates SET name=?, prompt_template=?, platform=?, category=? WHERE id=?",
        [body.name.strip(), body.prompt_template, body.platform, body.category, tid],
    )
    execute(
        "INSERT INTO admin_audit(actor, target, action) VALUES(?, ?, ?)",
        [u.get("email") or u.get("username") or "admin", f"ai_template.{tid}", "template_update"],
    )
    return {"status": "updated"}


@app.delete("/api/admin/templates/{tid}")
def admin_template_delete(request: Request, tid: int):
    u = _require_admin(request)
    if not fetch_one("SELECT id FROM ai_templates WHERE id=?", [tid]):
        raise HTTPException(404, "Not found")
    execute("DELETE FROM ai_templates WHERE id=?", [tid])
    execute(
        "INSERT INTO admin_audit(actor, target, action) VALUES(?, ?, ?)",
        [u.get("email") or u.get("username") or "admin", f"ai_template.{tid}", "template_delete"],
    )
    return {"status": "deleted"}


class SiteSettingsBody(BaseModel):
    key: str
    value: str


# 這三個設定是前台公開內容（總後台開關、變現文案、分潤商店），任何人都能讀。
# 其餘 key 一律只有管理員能讀，避免把未來的敏感設定（例如金鑰）誤存進去就公開。
PUBLIC_SETTINGS = {"control_static", "monetize", "affiliate_shop"}


@app.get("/api/site-settings/{key}")
def get_site_settings(request: Request, key: str):
    if key not in PUBLIC_SETTINGS:
        _require_admin(request)
    row = fetch_one("SELECT value FROM site_settings WHERE key=?", [key])
    if not row or not row.get("value"):
        return {}
    try:
        return json.loads(row["value"])
    except Exception:
        return {"_raw": row["value"]}


@app.put("/api/site-settings")
def put_site_settings(request: Request, body: SiteSettingsBody):
    u = _require_admin(request)
    key = body.key.strip()
    if not key:
        raise HTTPException(400, "key required")
    actor = u.get("email") or u.get("username") or ""
    existing = fetch_one("SELECT value FROM site_settings WHERE key=?", (key,))
    if existing and existing["value"] != body.value:
        execute(
            "INSERT INTO site_settings_history(key, value, changed_by) VALUES(?, ?, ?)",
            [key, existing["value"], actor],
        )
    execute(
        "INSERT INTO site_settings(key, value, updated_at) VALUES(?, ?, datetime('now')) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        [key, body.value],
    )
    return {"status": "ok", "key": key}


# ─── OpenCode 控制台橋樑 ────────────────────────────────────────
# 控制台寫 site_settings → 立即快照進 repo → 本機 OpenCode 巡邏讀取並推送兩站

@app.post("/api/control/snapshot")
def control_snapshot(request: Request):
    """把控制用的 site_settings 合併進 repo 上的 DB 快照並立即推送。

    不走 _dump_to_json()，避免「backup 內容比現 DB 多」的保護機制
    在 DB 剛還原時跳過整份快照，讓部署請求消失了。
    """
    _require_admin(request)
    from ..database import _try_git_push

    try:
        if DATABASE_BACKUP_PATH.exists():
            data = json.loads(DATABASE_BACKUP_PATH.read_text("utf-8"))
        else:
            data = {}
        if not isinstance(data, dict):
            data = {}
        rows = data.setdefault("site_settings", [])
        for key in ("control_static", "control_deploy"):
            row = fetch_one("SELECT key, value, updated_at FROM site_settings WHERE key=?", (key,))
            if not row:
                continue
            entry = {"key": key, "value": row["value"], "updated_at": str(row["updated_at"])}
            rows[:] = [r for r in rows if r.get("key") != key]
            rows.append(entry)
        DATABASE_BACKUP_PATH.parent.mkdir(parents=True, exist_ok=True)
        DATABASE_BACKUP_PATH.write_text(
            json.dumps(data, ensure_ascii=False, default=str, indent=2), encoding="utf-8"
        )
        _try_git_push()
    except Exception as e:
        logger.warning(f"control snapshot failed: {e}")
        raise HTTPException(500, f"快照失敗: {e}")
    return {
        "status": "ok",
        "at": datetime.now().isoformat(timespec="seconds"),
        "auto_push": bool(os.environ.get("GITHUB_TOKEN")),
    }


@app.get("/api/control/state")
def control_state(request: Request):
    """讓控制台顯示目前待部署的請求與上次更新時間。"""
    _require_admin(request)
    out = {}
    for key in ("control_static", "control_deploy"):
        row = fetch_one("SELECT value, updated_at FROM site_settings WHERE key=?", (key,))
        try:
            out[key] = json.loads(row["value"]) if row and row["value"] else {}
        except Exception:
            out[key] = {}
        out[key + "_at"] = row["updated_at"] if row else None
    return out


@app.get("/api/site-settings/{key}/history")
def site_settings_history(request: Request, key: str, limit: int = 20):
    _require_admin(request)
    rows = fetch(
        "SELECT * FROM site_settings_history WHERE key=? ORDER BY id DESC LIMIT ?",
        [key, min(max(limit, 1), 100)],
    )
    return {"items": rows, "current": fetch_one("SELECT * FROM site_settings WHERE key=?", (key,))}


@app.post("/api/site-settings/{key}/rollback")
def rollback_site_settings(request: Request, key: str, history_id: int = None):
    """誤改設定時還原：預設回到上一版，也可指定 history_id。"""
    u = _require_admin(request)
    if history_id is None:
        row = fetch_one(
            "SELECT * FROM site_settings_history WHERE key=? ORDER BY id DESC LIMIT 1", (key,)
        )
    else:
        row = fetch_one(
            "SELECT * FROM site_settings_history WHERE key=? AND id=?", (key, history_id)
        )
    if not row:
        raise HTTPException(404, "沒有可還原的版本")
    current = fetch_one("SELECT value FROM site_settings WHERE key=?", (key,))
    if current and current["value"] != row["value"]:
        execute(
            "INSERT INTO site_settings_history(key, value, changed_by) VALUES(?, ?, ?)",
            [key, current["value"], u.get("email") or u.get("username") or ""],
        )
    execute(
        "UPDATE site_settings SET value=?, updated_at=datetime('now') WHERE key=?",
        [row["value"], key],
    )
    return {"status": "ok", "key": key, "value": row["value"]}


class AdminBootstrapRequest(BaseModel):
    email: str = ""
    token: str = ""


_BOOTSTRAP_WINDOW = 600
_BOOTSTRAP_MAX_FAILS = 10
_bootstrap_fails: dict = {}


@app.post("/api/admin/bootstrap")
def admin_bootstrap(body: AdminBootstrapRequest, request: Request):
    """把既有帳號升為管理員的緊急入口（第一次設定用）。

    只有環境變數 ADMIN_BOOTSTRAP_TOKEN 有值時才存在，沒設就當作沒有這個端點。
    目標帳號必須已經存在（先完成一次 Google 登入），不可能憑空建立管理員。
    設定正確後建議把 ADMIN_BOOTSTRAP_TOKEN 從環境變數移除。
    """
    expected = os.environ.get("ADMIN_BOOTSTRAP_TOKEN", "").strip()
    if not expected:
        raise HTTPException(404, "Not found")

    ip = request.client.host if request.client else "unknown"
    now = time.time()
    recent = [t for t in _bootstrap_fails.get(ip, []) if now - t < _BOOTSTRAP_WINDOW]
    _bootstrap_fails[ip] = recent
    if len(recent) >= _BOOTSTRAP_MAX_FAILS:
        raise HTTPException(429, "嘗試次數過多，請 10 分鐘後再試")

    supplied = (body.token or request.headers.get("x-bootstrap-token", "")).strip()
    if not supplied or not hmac.compare_digest(supplied, expected):
        recent.append(now)
        _bootstrap_fails[ip] = recent
        raise HTTPException(403, "設定碼不正確")

    email = body.email.strip().lower()
    if not email:
        raise HTTPException(400, "請提供 email")
    user = fetch_one("SELECT id, is_admin FROM users WHERE lower(email)=?", [email])
    if not user:
        raise HTTPException(404, "找不到這個帳號，請先用 Google 登入一次再設定")
    if user["is_admin"]:
        return {"status": "ok", "email": email, "is_admin": True, "already": True}

    execute("UPDATE users SET is_admin=1 WHERE id=?", [user["id"]])
    execute(
        "INSERT INTO admin_audit(actor, target, action) VALUES(?, ?, ?)",
        ["bootstrap", email, "grant"],
    )
    _bootstrap_fails.pop(ip, None)
    return {"status": "ok", "email": email, "is_admin": True, "already": False}


@app.post("/api/admin/set-admin")
def set_admin(request: Request, email: str = "", is_admin: bool = True):
    u = _require_admin(request)
    if not email:
        raise HTTPException(400, "email required")
    target = fetch_one("SELECT id FROM users WHERE email=?", [email])
    if not target:
        raise HTTPException(404, "User not found")
    execute("UPDATE users SET is_admin=? WHERE id=?", [1 if is_admin else 0, target["id"]])
    execute(
        "INSERT INTO admin_audit(actor, target, action) VALUES(?, ?, ?)",
        [u.get("email") or u.get("username") or "", email, "grant" if is_admin else "revoke"],
    )
    return {"status": "ok", "email": email, "is_admin": is_admin}


@app.get("/api/admin/audit")
def admin_audit_log(request: Request, limit: int = 50):
    _require_admin(request)
    return {
        "items": fetch(
            "SELECT * FROM admin_audit ORDER BY id DESC LIMIT ?", [min(max(limit, 1), 200)]
        )
    }


@app.middleware("http")
async def security_and_cache_headers(request, call_next):
    response = await call_next(request)
    path = request.url.path

    # Cache control
    if path.endswith(".html") or path == "/":
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    else:
        response.headers.setdefault("Cache-Control", "no-cache, max-age=0")

    # Security headers
    response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"

    # CSP — allow only own domain + inline styles/scripts (existing site uses them)
    csp = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' https://accounts.google.com https://cdn.jsdelivr.net https://telegram.org; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: https:; "
        "connect-src 'self' https://lewislunora.onrender.com https://accounts.google.com; "
        "frame-ancestors 'none'"
    )
    response.headers["Content-Security-Policy"] = csp

    # Remove server info
    if "server" in response.headers:
        del response.headers["server"]

    return response


@app.get("/api/govdata/search")
def govdata_search(q: str = "", page: int = 1, per_page: int = 20):
    from ..services.govdata import search
    return search(q, min(max(page, 1), 1000), min(max(per_page, 1), 50))


@app.get("/api/govdata/status")
def govdata_status():
    from ..services.govdata import ensure_catalog, status as gov_status
    if os.getenv("RENDER") or os.getenv("GOVDATA_AUTOSEED"):
        ensure_catalog()
    return gov_status()


@app.post("/api/govdata/sync")
async def govdata_sync(request: Request):
    _require_admin(request)
    from ..services.govdata import sync_catalog
    body = await request.json()
    pages = int((body or {}).get("pages", 150))
    return sync_catalog(min(max(pages, 1), 2000))


@app.post("/api/govdata/ingest")
async def govdata_ingest(request: Request):
    from ..services.govdata import ingest
    body = await request.json() or {}
    nid = str(body.get("nid", "")).strip()
    if not nid:
        raise HTTPException(400, "缺少 nid")
    # 公開端點一律走 10 分鐘冷卻；force 只能由背景/管理流程使用，
    # 避免匿名使用者反复觸發大型下載造成 DoS。
    return ingest(nid)


@app.get("/api/govdata/datasets/{nid}")
def govdata_dataset(nid: str):
    from ..database import fetch_one
    cat = fetch_one("SELECT * FROM gov_catalog WHERE nid=?", (nid,))
    ds = fetch_one("SELECT * FROM gov_datasets WHERE nid=?", (nid,))
    import json
    return {
        "catalog": dict(cat) if cat else None,
        "dataset": dict(ds) if ds else None,
        "sample": json.loads(ds["sample_json"]) if ds and ds.get("sample_json") else [],
    }


@app.get("/api/govdata/analyze/{nid}")
def govdata_analyze(nid: str):
    from ..services.govdata import analyze
    return analyze(nid)


@app.get("/api/govdata/recent")
def govdata_recent(limit: int = 8):
    from ..services.govdata import recent_analyzed
    return {"items": recent_analyzed(limit=min(limit, 30))}


@app.get("/api/dayparts")
def api_dayparts():
    """每日內容的時段排程狀態（台灣時間）。"""
    from ..services.dayparts import overview
    return overview()


@app.get("/api/promo/channels")
def promo_channels():
    from ..services.channels import status
    return status()


@app.post("/api/promo/channels/push")
async def promo_channels_push(request: Request):
    _require_admin(request)
    from ..services.channels import auto_push
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    return auto_push(force_key=body.get("item_key", ""))


@app.get("/api/promo/share-kit")
def promo_share_kit(limit: int = 3):
    from ..services.promo import share_kit
    return share_kit(limit=min(max(limit, 1), 6))


@app.get("/api/promo/weekly-digest")
def promo_weekly_digest():
    from ..services.promo import weekly_digest
    return weekly_digest()


@app.get("/feed.xml")
def promo_feed_xml():
    from ..services.promo import rss_xml
    return Response(rss_xml(), media_type="application/rss+xml")


@app.get("/admin/share-kit")
async def admin_share_kit():
    fp = DOCS_DIR / "admin" / "share-kit.html"
    if fp.exists():
        return HTMLResponse(fp.read_text(encoding="utf-8"))
    raise HTTPException(404, "Not found")


@app.get("/api/govdata/ask")
def govdata_ask(q: str = ""):
    from ..services.govdata import ask
    if not q.strip():
        raise HTTPException(400, "缺少 q")
    return ask(q)


app.mount("/", StaticFiles(directory=str(DOCS_DIR), html=True), name="site")
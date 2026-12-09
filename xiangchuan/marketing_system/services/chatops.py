"""ChatOps 指令：只做固定、安全、可稽核的維運動作。

設計原則
- 只有內部 chat 能執行；對外只回 /help 與一般客服。
- 不做任意 shell、不接雲端 admin key。
- WAF 只「建需求單」，不直接改 Cloudflare。
- 部署只觸發預先設定的 Render deploy hook，且需二次確認與冷卻。
- 所有回覆會經過 content_guard（由 webhook / poller 統一處理）。
"""
from __future__ import annotations

import ipaddress
import json
import os
import secrets
import urllib.error
import urllib.request
from datetime import datetime

from ..database import execute, fetch, fetch_one

OPS_REQUESTS_TABLE = "ops_requests"

ADMIN_CHAT_IDS = {
    c.strip()
    for c in os.getenv(
        "TELEGRAM_ADMIN_CHAT_IDS",
        os.getenv("TELEGRAM_NOTIFY_CHAT_ID", "626453598"),
    ).split(",")
    if c.strip()
}


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _md(text: str) -> str:
    return str(text or "").replace("_", "\\_").replace("*", "\\*").replace("`", "\\`")


def init_tables():
    execute(
        "CREATE TABLE IF NOT EXISTS ops_requests ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " chat_id TEXT DEFAULT '',"
        " action TEXT DEFAULT '',"
        " target TEXT DEFAULT '',"
        " note TEXT DEFAULT '',"
        " status TEXT DEFAULT 'pending',"
        " created_at TEXT DEFAULT (datetime('now'))"
        ")"
    )


def is_admin(chat_id) -> bool:
    return str(chat_id) in ADMIN_CHAT_IDS


def _allowed(chat_id, admin_ok: bool | None) -> bool:
    """admin_ok 用於 LINE 等其他已驗證的管理來源；None 時看 Telegram 白名單。"""
    return bool(admin_ok) if admin_ok is not None else is_admin(chat_id)


def help_text(chat_id=None, is_internal: bool = False) -> str:
    lines = [
        "📋 *可用指令*",
        "/help — 顯示指令",
        "/status — 查詢網站與 bot 狀態",
    ]
    if is_internal:
        lines += [
            "/audit — 盤點 Telegram 群組設定",
            "/seo — 查 SEO/GEO 設定狀態",
            "/waf_request allow|block <IP> [原因] — 建立 WAF 需求單（不直接改）",
            "/waf_list — 查看待處理 WAF 需求單",
            "/deploy — 觸發 Render 部署（需二次確認）",
            "/deploy status — 看最近部署紀錄",
        ]
    lines.append("\n🔒 管理指令僅供站長 chat 使用。")
    return "\n".join(lines)


def _status_lines() -> list[str]:
    lines = []
    try:
        row = fetch_one(
            "SELECT (SELECT COUNT(*) FROM contents) AS contents,"
            " (SELECT COUNT(*) FROM feed_posts) AS feed_posts,"
            " (SELECT COUNT(*) FROM accounts WHERE platform='telegram_chat') AS telegram_chats"
        )
        lines += [
            f"📦 內容 {row['contents']}｜動態 {row['feed_posts']}｜TG chat {row['telegram_chats']}"
        ]
    except Exception as exc:
        lines.append(f"📦 DB 查詢失敗：{_md(str(exc)[:80])}")
    lines.append(f"🤖 TELEGRAM_BOT_TOKEN：{'已設定' if os.getenv('TELEGRAM_BOT_TOKEN') else '未設定'}")
    lines.append(f"🔗 Webhook secret：{'已設定' if os.getenv('TELEGRAM_WEBHOOK_SECRET') else '未設定'}")
    lines.append(f"🚀 Deploy hook：{'已設定' if os.getenv('RENDER_DEPLOY_HOOK') else '未設定'}")
    lines.append(f"⏰ {_now()}")
    return lines


def status_text(chat_id=None, *, admin_ok: bool | None = None) -> str:
    if not _allowed(chat_id, admin_ok):
        return "🔒 /status 僅供站長 chat 使用。"
    return "📊 *系統狀態*\n" + "\n".join(_status_lines())


def audit_text(chat_id=None, *, admin_ok: bool | None = None) -> str:
    if not _allowed(chat_id, admin_ok):
        return "🔒 /audit 僅供站長 chat 使用。"
    rows = fetch(
        "SELECT a.id, a.label, a.credentials, a.enabled FROM accounts a "
        "WHERE a.platform='telegram_chat' ORDER BY a.id LIMIT 20"
    )
    lines = [f"🧭 Telegram chat 紀錄：{len(rows)} 筆"]
    for row in rows:
        try:
            creds = json.loads(row["credentials"] or "{}")
        except Exception:
            creds = {}
        lines.append(
            f"#{row['id']} {_md(creds.get('chat_id', '?'))} "
            f"{_md(row['label'] or '')} ({creds.get('type', '?')})"
        )
    return "\n".join(lines)


def seo_text(chat_id=None, *, admin_ok: bool | None = None) -> str:
    if not _allowed(chat_id, admin_ok):
        return "🔒 /seo 僅供站長 chat 使用。"
    try:
        rows = fetch("SELECT key, value FROM site_settings WHERE key LIKE 'seo_%' ORDER BY key LIMIT 30")
    except Exception as exc:
        return f"⚠️ SEO 查詢失敗：{_md(str(exc)[:100])}"
    lines = [f"🔍 SEO 設定：{len(rows)} 項"]
    for row in rows:
        value = str(row["value"] or "")
        lines.append(f"・{_md(row['key'])}：{'已設定' if value else '未設定'}")
    return "\n".join(lines)


def _parse_ip(value: str) -> str | None:
    value = (value or "").strip()
    if not value:
        return None
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return None


def waf_request(chat_id, args: str, *, admin_ok: bool | None = None) -> str:
    if not _allowed(chat_id, admin_ok):
        return "🔒 WAF 需求僅供站長 chat 使用。"
    parts = (args or "").split(maxsplit=2)
    if len(parts) < 2 or parts[0].lower() not in ("allow", "block"):
        return "🛡️ 用法：/waf_request allow|block <IP> [原因]"
    action, target = parts[0].lower(), parts[1]
    note = parts[2] if len(parts) > 2 else ""
    ip = _parse_ip(target)
    if not ip:
        return f"⚠️ 不是有效 IP：{_md(target)}"
    init_tables()
    execute(
        "INSERT INTO ops_requests (chat_id, action, target, note, status) VALUES (?,?,?,?, 'pending')",
        [str(chat_id), action, ip, note[:300]],
    )
    row = fetch_one("SELECT id FROM ops_requests ORDER BY id DESC LIMIT 1")
    return (
        f"🛡️ 已建立 WAF 需求單 #{row['id']}\n"
        f"動作：{action}｜IP：{ip}\n"
        f"原因：{_md(note) or '未提供'}\n"
        "狀態：pending（不會直接改 Cloudflare）"
    )


def waf_list(chat_id=None, *, admin_ok: bool | None = None) -> str:
    if not _allowed(chat_id, admin_ok):
        return "🔒 WAF 需求僅供站長 chat 使用。"
    init_tables()
    rows = fetch(
        "SELECT id, action, target, note, status, created_at FROM ops_requests "
        "WHERE action IN ('allow','block') ORDER BY id DESC LIMIT 10"
    )
    if not rows:
        return "🛡️ 目前沒有 WAF 需求單。"
    lines = [f"🛡️ 最近 {len(rows)} 筆 WAF 需求單"]
    for row in rows:
        lines.append(
            f"#{row['id']} {row['status']} {row['action']} {_md(row['target'])} "
            f"— {_md((row['note'] or '')[:60])}"
        )
    return "\n".join(lines)


# ── 部署（Render deploy hook，二次確認 + 冷卻） ─────────────────────
def _deploy_ttl() -> int:
    return max(60, int(os.getenv("DEPLOY_CONFIRM_TTL_SECONDS", "300")))


def _deploy_cooldown() -> int:
    return max(60, int(os.getenv("RENDER_DEPLOY_COOLDOWN_SECONDS", "600")))


def _deploy_hook() -> str:
    return os.getenv("RENDER_DEPLOY_HOOK", "").strip()


def _age_seconds(created_at: str) -> float:
    try:
        return (datetime.now() - datetime.strptime(created_at, "%Y-%m-%d %H:%M:%S")).total_seconds()
    except Exception:
        return float("inf")


def _deploy_request(chat_id) -> str:
    if not _deploy_hook():
        return (
            "🚀 尚未設定部署鉤子。\n"
            "請在 Render 建立 Deploy Hook，並設為 `RENDER_DEPLOY_HOOK` 環境變數。"
        )
    init_tables()
    last = fetch_one(
        "SELECT id, created_at FROM ops_requests "
        "WHERE chat_id=? AND action='deploy' AND status IN ('done','triggering') "
        "ORDER BY id DESC LIMIT 1",
        [str(chat_id)],
    )
    if last:
        remain = int(_deploy_cooldown() - _age_seconds(last["created_at"]))
        if remain > 0:
            return f"⏳ 部署冷卻中，請約 {remain} 秒後再試。"

    code = secrets.token_hex(3).upper()
    execute(
        "INSERT INTO ops_requests (chat_id, action, target, note, status, created_at) "
        "VALUES (?, 'deploy', ?, 'awaiting-confirm', 'pending', ?)",
        [str(chat_id), code, _now()],
    )
    ttl_min = max(1, _deploy_ttl() // 60)
    return (
        "🚀 *準備部署*\n"
        f"請在 {ttl_min} 分鐘內回覆：\n"
        f"`/deploy confirm {code}`\n\n"
        "確認後才會觸發 Render 部署；逾時或重複確認都會失效。"
    )


def _deploy_confirm(chat_id, code: str) -> str:
    code = (code or "").strip().upper()
    if not code:
        return "🚀 用法：/deploy confirm <確認碼>"
    init_tables()
    row = fetch_one(
        "SELECT id, created_at FROM ops_requests "
        "WHERE chat_id=? AND action='deploy' AND target=? AND status='pending' "
        "ORDER BY id DESC LIMIT 1",
        [str(chat_id), code],
    )
    if not row:
        return "⚠️ 找不到可用的部署確認碼（可能已使用或輸入錯誤）。"
    if _age_seconds(row["created_at"]) > _deploy_ttl():
        execute("UPDATE ops_requests SET status='expired' WHERE id=?", [row["id"]])
        return "⌛ 確認碼已過期，請重新輸入 `/deploy`。"

    hook = _deploy_hook()
    if not hook:
        execute("UPDATE ops_requests SET status='failed', note='no-hook' WHERE id=?", [row["id"]])
        return "🚀 尚未設定 `RENDER_DEPLOY_HOOK`，無法部署。"

    execute("UPDATE ops_requests SET status='triggering' WHERE id=?", [row["id"]])
    try:
        request = urllib.request.Request(
            hook,
            data=b"",
            method="POST",
            headers={"User-Agent": "lunora-chatops/1.0"},
        )
        with urllib.request.urlopen(request, timeout=15) as resp:
            status = int(resp.status)
        if not 200 <= status < 300:
            execute(
                "UPDATE ops_requests SET status='failed', note=? WHERE id=?",
                [f"http_{status}", row["id"]],
            )
            return f"⚠️ 部署觸發失敗（HTTP {status}），網站未變更。"
    except urllib.error.HTTPError as exc:
        execute(
            "UPDATE ops_requests SET status='failed', note=? WHERE id=?",
            [f"http_{exc.code}", row["id"]],
        )
        return f"⚠️ 部署觸發失敗（HTTP {exc.code}），網站未變更。"
    except Exception as exc:
        execute(
            "UPDATE ops_requests SET status='failed', note=? WHERE id=?",
            [type(exc).__name__, row["id"]],
        )
        return "⚠️ 部署請求失敗，請稍後再試或看 Render log。"

    execute("UPDATE ops_requests SET status='done', note='triggered' WHERE id=?", [row["id"]])
    return (
        "🚀 *部署已觸發*\n"
        "Render 正在建置與上線，約 1-2 分鐘完成。\n"
        "完成後可用 /status 確認服務狀態。"
    )


def _deploy_status(chat_id) -> str:
    init_tables()
    rows = fetch(
        "SELECT id, status, created_at FROM ops_requests "
        "WHERE chat_id=? AND action='deploy' ORDER BY id DESC LIMIT 5",
        [str(chat_id)],
    )
    if not rows:
        return "🚀 目前沒有部署紀錄。"
    lines = ["🚀 最近部署紀錄"]
    for row in rows:
        lines.append(f"#{row['id']} {row['status']} — {row['created_at']}")
    return "\n".join(lines)


def deploy_text(chat_id, args: str = "", *, admin_ok: bool | None = None) -> str:
    if not _allowed(chat_id, admin_ok):
        return "🔒 /deploy 僅供站長 chat 使用。"
    args = (args or "").strip()
    if not args:
        return _deploy_request(chat_id)
    parts = args.split(maxsplit=1)
    sub = parts[0].lower()
    if sub == "confirm":
        return _deploy_confirm(chat_id, parts[1] if len(parts) > 1 else "")
    if sub in ("status", "狀態"):
        return _deploy_status(chat_id)
    return "🚀 用法：`/deploy` 取得確認碼，或 `/deploy status` 看紀錄。"


def handle(
    chat_id,
    cmd: str,
    args: str = "",
    *,
    is_internal: bool = False,
    admin_ok: bool | None = None,
):
    """回傳字串；None 表示此指令不屬 ChatOps，交給原本處理器。"""
    cmd = (cmd or "").lower()
    if cmd in ("help", "幫助"):
        return help_text(chat_id, is_internal)
    # 讀取型與工單型指令：站長或內部群組可用；部署仍嚴格限站長。
    read_ok = admin_ok if admin_ok is not None else (is_internal or is_admin(chat_id))
    if cmd in ("status", "狀態"):
        return status_text(chat_id, admin_ok=read_ok)
    if cmd == "audit":
        return audit_text(chat_id, admin_ok=read_ok)
    if cmd == "seo":
        return seo_text(chat_id, admin_ok=read_ok)
    if cmd in ("waf_request", "waf"):
        return waf_request(chat_id, args, admin_ok=read_ok)
    if cmd == "waf_list":
        return waf_list(chat_id, admin_ok=read_ok)
    if cmd in ("waf_allow", "waf_block"):
        action = "allow" if cmd == "waf_allow" else "block"
        return waf_request(chat_id, f"{action} {args}".strip(), admin_ok=read_ok)
    if cmd in ("deploy", "部署"):
        return deploy_text(chat_id, args, admin_ok=admin_ok)
    return None

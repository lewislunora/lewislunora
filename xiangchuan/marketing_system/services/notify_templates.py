"""通知模板：管理員可改 subject／body，預設值就是改動前的固定文字。

模板用 `{欄位}` 佔位；缺少的欄位會換成空字串，不會拋錯。
事件與可用的欄位見 `FIELDS`。
"""
import logging

from ..database import execute, fetch
from .bot_config import MAX_LEN

logger = logging.getLogger(__name__)

FIELDS = {
    "contact": ["name", "company", "contact", "email", "industry", "need", "note"],
    "comment": ["author_name", "page_path", "content"],
    "thread": ["author_name", "title", "content"],
    "reply": ["author_name", "content"],
    "reaction": ["page_path", "emoji"],
    "incoming": ["platform", "sender", "content"],
}

LABELS = {
    "contact": "新預約諮詢",
    "comment": "新留言",
    "thread": "新發案／貼文",
    "reply": "新回覆",
    "reaction": "新反應",
    "incoming": "社群進站訊息",
}

DEFAULTS = {
    "contact": {
        "subject": "🔔 新預約諮詢 - 翔川 Neo",
        "body": (
            "🔔 新預約諮詢\n"
            "姓名：{name}\n"
            "公司：{company}\n"
            "聯絡方式：{contact}\n"
            "Email：{email}\n"
            "行業別：{industry}\n"
            "想了解的服務：{need}\n"
            "備註：{note}"
        ),
    },
    "comment": {
        "subject": "💬 新留言 - 翔川 Neo",
        "body": "💬 新留言\n留言者：{author_name}\n頁面：{page_path}\n內容：{content}",
    },
    "thread": {
        "subject": "📌 新發案/貼文 - 翔川 Neo",
        "body": "📌 新發案/貼文\n作者：{author_name}\n標題：{title}\n內容：{content}",
    },
    "reply": {
        "subject": "↩️ 新回覆 - 翔川 Neo",
        "body": "↩️ 新回覆\n回覆者：{author_name}\n回覆：{content}",
    },
    "reaction": {
        "subject": "👍 新反應 - 翔川 Neo",
        "body": "👍 新反應\n頁面：{page_path}\n表情：{emoji}",
    },
    "incoming": {
        "subject": "📥 社群進站訊息 - 翔川 Neo",
        "body": "📥 社群進站訊息\n平台：{platform}\n發送者：{sender}\n內容：{content}",
    },
}


class _Safe(dict):
    def __missing__(self, key):
        return ""


def _context(event: str, data: dict) -> dict:
    data = data or {}
    ctx = {k: ("" if v is None else str(v)) for k, v in data.items()}
    if event == "contact":
        ctx.update({
            "name": data.get("姓名", ""),
            "company": data.get("公司", ""),
            "contact": data.get("聯絡方式", ""),
            "email": data.get("Email", ""),
            "industry": data.get("行業別", ""),
            "need": data.get("需求", ""),
            "note": data.get("備註", ""),
        })
    ctx.setdefault("author_name", "匿名")
    ctx.setdefault("page_path", "/")
    if "content" in ctx and len(ctx["content"]) > 500:
        ctx["content"] = ctx["content"][:500]
    if "title" in ctx and len(ctx["title"]) > 200:
        ctx["title"] = ctx["title"][:200]
    return ctx


def list_templates() -> list:
    stored = {r["event"]: r for r in fetch("SELECT * FROM notify_templates")}
    out = []
    for event, default in DEFAULTS.items():
        row = stored.get(event) or {}
        out.append({
            "event": event,
            "label": LABELS.get(event, event),
            "subject": row.get("subject") or default["subject"],
            "body": row.get("body") or default["body"],
            "default_subject": default["subject"],
            "default_body": default["body"],
            "customized": bool(row.get("subject") or row.get("body")),
            "updated_at": row.get("updated_at", ""),
            "fields": FIELDS.get(event, []),
        })
    return out


def set_template(event: str, subject: str, body: str, actor: str = "") -> bool:
    if event not in DEFAULTS:
        return False
    subject = (subject or "").strip()
    body = (body or "").strip()
    if not subject or not body:
        raise ValueError("主旨與內容都不能空白（要還原預設請用重置）")
    if len(subject) > 300 or len(body) > MAX_LEN:
        raise ValueError("模板太長")
    execute(
        "INSERT INTO notify_templates (event, subject, body, updated_at) "
        "VALUES (?, ?, ?, datetime('now')) "
        "ON CONFLICT(event) DO UPDATE SET subject=excluded.subject, "
        "body=excluded.body, updated_at=excluded.updated_at",
        [event, subject, body],
    )
    execute(
        "INSERT INTO admin_audit(actor, target, action) VALUES(?, ?, ?)",
        [actor or "admin", f"notify.{event}", "notify_template_set"],
    )
    return True


def reset_template(event: str, actor: str = "") -> bool:
    if event not in DEFAULTS:
        return False
    execute("DELETE FROM notify_templates WHERE event=?", [event])
    execute(
        "INSERT INTO admin_audit(actor, target, action) VALUES(?, ?, ?)",
        [actor or "admin", f"notify.{event}", "notify_template_reset"],
    )
    return True


def render(event: str, data: dict) -> tuple:
    """回傳 (subject, body)；模板錯誤時退回預設，不讓通知整批失敗。"""
    default = DEFAULTS.get(event)
    if not default:
        return "🔔 翔川 Neo 通知", str(data)
    row = None
    try:
        rows = fetch("SELECT subject, body FROM notify_templates WHERE event=?", [event])
        row = rows[0] if rows else None
    except Exception:
        row = None
    subject = (row or {}).get("subject") or default["subject"]
    body = (row or {}).get("body") or default["body"]
    ctx = _Safe(_context(event, data))
    try:
        subject = subject.format_map(ctx)
    except Exception:
        subject = default["subject"].format_map(ctx)
    try:
        body = body.format_map(ctx)
    except Exception:
        body = default["body"].format_map(ctx)
    # 空欄位整行移除，避免通知裡一堆「公司：」
    body = "\n".join(
        line for line in body.splitlines()
        if not (line.endswith("：") or line.endswith(":") or line.strip() == "：")
    )
    return subject, body

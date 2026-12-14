import os
import time
import logging
import requests

logger = logging.getLogger(__name__)

TELEGRAM_NOTIFY_CHAT_ID = os.getenv("TELEGRAM_NOTIFY_CHAT_ID", "626453598")
LINE_NOTIFY_TOKEN = os.getenv("LINE_NOTIFY_TOKEN", "")

MAX_ATTEMPTS = int(os.getenv("NOTIFY_MAX_ATTEMPTS", "3"))
RETRY_BACKOFF_SECONDS = float(os.getenv("NOTIFY_RETRY_BACKOFF", "2"))


def _get_bot_token():
    return os.getenv("TELEGRAM_BOT_TOKEN", "")


def _send_with_retry(fn, label: str, attempts: int = MAX_ATTEMPTS, backoff: float = RETRY_BACKOFF_SECONDS,
                     is_success=lambda r: bool(r)):
    """Call fn() until is_success(result), with exponential backoff between tries."""
    last = None
    for i in range(attempts):
        try:
            result = fn()
            if is_success(result):
                return result
            last = result
        except Exception as e:
            last = None
            logger.error(f"{label} error on attempt {i + 1}: {e}")
        if i < attempts - 1:
            time.sleep(backoff * (2 ** i))
    return last


def _send_telegram(text: str) -> bool:
    chat_id = TELEGRAM_NOTIFY_CHAT_ID
    bot_token = _get_bot_token()
    if not chat_id or not bot_token:
        logger.warning("Telegram notify: missing chat_id or bot_token")
        return False
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    try:
        r = requests.post(url, json={
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
        }, timeout=15)
        ok = r.json().get("ok", False)
        if ok:
            logger.info("Telegram notification sent")
        else:
            logger.warning(f"Telegram send failed: {r.text[:200]}")
        return ok
    except Exception as e:
        logger.error(f"Telegram notification error: {e}")
        return False


def _send_line_notify(text: str) -> bool:
    token = LINE_NOTIFY_TOKEN
    if not token:
        logger.info("LINE Notify not configured, skipping")
        return False
    try:
        r = requests.post(
            "https://notify-api.line.me/api/notify",
            headers={"Authorization": f"Bearer {token}"},
            data={"message": text[:1000]},
            timeout=15,
        )
        ok = r.status_code == 200
        if ok:
            logger.info("LINE Notify sent")
        else:
            logger.warning(f"LINE Notify failed: {r.text[:200]}")
        return ok
    except Exception as e:
        logger.error(f"LINE Notify error: {e}")
        return False


def _send_email(subject: str, text: str):
    try:
        from ..services.email_service import send_generic_email
        result = send_generic_email(subject, text)
        return result
    except Exception as e:
        logger.error(f"Email notify error: {e}")
        return {"status": "error", "error": str(e)}


def notify_owner(event_type: str, data: dict, url: str = ""):
    """Fan out an event notification to all configured channels.
    event_type: contact / comment / thread / reply / reaction
    Returns a dict of per-channel results for testing/diagnostics.
    """
    subject, body = _render(event_type, data)
    lines = [body]
    if url:
        lines.append(f"🔗 連結：{url}")
    text = "\n".join(lines)

    results = {
        "telegram": bool(_send_with_retry(
            lambda: _send_telegram(text), "Telegram notification")),
        "line": bool(_send_with_retry(
            lambda: _send_line_notify(text), "LINE Notify notification")),
        "email": _send_with_retry(
            lambda: _send_email(subject, text), "Email notification",
            is_success=lambda r: isinstance(r, dict) and r.get("status") == "sent"),
    }
    return results


def notify_owner_async(event_type: str, data: dict, url: str = ""):
    """背景執行 notify_owner，不阻塞 API 回應（SMTP/LINE 慢也可能花 30s+）。"""
    import threading

    def _run():
        try:
            notify_owner(event_type, data, url)
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True).start()


def _render(event_type: str, data: dict) -> tuple:
    """(主旨, 內容) 一次查完模板；任何錯誤都退回本次事件的預設文字。"""
    from . import notify_templates
    try:
        return notify_templates.render(event_type, data)
    except Exception:
        return "🔔 翔川 Neo 通知", str(data)


def _subject_for(event_type: str) -> str:
    return _render(event_type, {})[0]


def _build_message(event_type: str, data: dict) -> str:
    return _render(event_type, data)[1]


def send_telegram_notification(data: dict):
    """Backward-compatible: used by legacy contact flow."""
    return _send_telegram(_build_message("contact", data))

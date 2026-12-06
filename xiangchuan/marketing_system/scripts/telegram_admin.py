#!/usr/bin/env python3
"""Telegram 管理工具：安全地讀 token、盤點 bot 群組、清理無效紀錄。

為什麼需要這支：
- 直接 curl `https://api.telegram.org/bot<BOT_TOKEN>/getMe` 會把 `<BOT_TOKEN>`
  當成字面值，Telegram 回 404；而且把 token 打在命令列會留在 shell history。
- 本工具從環境變數或 `marketing_system/.env` 讀 token，不印出、不寫入紀錄。

用法（在 xiangchuan 目錄）：
    python3 marketing_system/scripts/telegram_admin.py me
    python3 marketing_system/scripts/telegram_admin.py webhook
    python3 marketing_system/scripts/telegram_admin.py updates
    python3 marketing_system/scripts/telegram_admin.py audit
    python3 marketing_system/scripts/telegram_admin.py purge            # 只預覽
    python3 marketing_system/scripts/telegram_admin.py purge --apply    # 真的刪 DB 無效/重複列
    python3 marketing_system/scripts/telegram_admin.py purge --apply --leave-risky
    python3 marketing_system/scripts/telegram_admin.py send --chat -100123 --text "..." --yes
    python3 marketing_system/scripts/telegram_admin.py leave --chat -100123 --apply
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DB_PATH = ROOT / "marketing_system" / "data" / "marketing.db"
ENV_PATH = ROOT / "marketing_system" / ".env"

RISK_RE = re.compile(
    r"(?:bet|casino|slot|gambl|博彩|博弈|娛樂城|賭|運彩|投資|理財|飆股|股票"
    r"|空投|加密|usdt|虛擬幣|兼職|刷單|返利|貸款|借款|財富|致富|快速賺|穩賺"
    r"|保證獲利|推廣|引流|加群|私聊|客服|官方|驗證|實名|解凍|帳號異常)",
    re.I,
)

DEFAULT_KEEP_IDS = {
    "-1003739611959",  # 內部工作群（TELEGRAM_INTERNAL_CHAT_IDS 預設）
    "-1003937328575",  # 連動頻道（TELEGRAM_LINKED_CHANNEL_IDS 預設）
    "626453598",       # 站長私人 chat
}


def load_token() -> str:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if token:
        return token
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("TELEGRAM_BOT_TOKEN="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def keep_ids() -> set[str]:
    ids = set(DEFAULT_KEEP_IDS)
    for env_name in ("TELEGRAM_INTERNAL_CHAT_IDS", "TELEGRAM_LINKED_CHANNEL_IDS"):
        for value in os.getenv(env_name, "").split(","):
            if value.strip():
                ids.add(value.strip())
    return ids


class Telegram:
    def __init__(self, token: str):
        if not token:
            raise SystemExit("找不到 TELEGRAM_BOT_TOKEN（環境變數或 marketing_system/.env）")
        self.base = f"https://api.telegram.org/bot{token}"

    def call(self, method: str, params: dict | None = None) -> dict:
        url = f"{self.base}/{method}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        try:
            with urllib.request.urlopen(url, timeout=20) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            try:
                return json.load(exc)
            except Exception:
                return {"ok": False, "error_code": exc.code, "description": str(exc)}
        except Exception as exc:
            return {"ok": False, "description": f"{type(exc).__name__}: {exc}"}


def bot_info(tg: Telegram) -> dict:
    result = tg.call("getMe")
    return result.get("result") or {}


def db_rows() -> list[dict]:
    if not DB_PATH.exists():
        return []
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT id, label, credentials, enabled, created_at "
            "FROM accounts WHERE platform='telegram_chat' ORDER BY id"
        ).fetchall()
    finally:
        conn.close()
    out = []
    for row in rows:
        try:
            creds = json.loads(row["credentials"] or "{}")
        except Exception:
            creds = {}
        out.append({
            "db_id": row["id"],
            "chat_id": creds.get("chat_id"),
            "type": creds.get("type", ""),
            "label": row["label"] or "",
            "enabled": row["enabled"],
            "created_at": row["created_at"],
        })
    return out


def live_chat(tg: Telegram, chat_id) -> dict:
    if chat_id in (None, ""):
        return {"ok": False, "description": "missing chat_id"}
    data = tg.call("getChat", {"chat_id": chat_id})
    if not data.get("ok"):
        return {"ok": False, "error": (data.get("description") or "")[:120]}
    chat = data.get("result", {})
    return {
        "ok": True,
        "title": chat.get("title") or chat.get("username") or str(chat_id),
        "type": chat.get("type", ""),
        "username": chat.get("username"),
        "members": chat.get("member_count"),
        "invite": (chat.get("invite_link") or "")[:80],
    }


def bot_membership(tg: Telegram, chat_id, bot_id) -> str:
    data = tg.call("getChatMember", {"chat_id": chat_id, "user_id": bot_id})
    if not data.get("ok"):
        return (data.get("description") or "not a member")[:80]
    return (data.get("result") or {}).get("status", "")


def cmd_me(tg: Telegram):
    info = bot_info(tg)
    print(json.dumps({
        "ok": bool(info),
        "id": info.get("id"),
        "username": "@" + info["username"] if info.get("username") else None,
        "name": info.get("first_name"),
    }, ensure_ascii=False, indent=2))
    return 0 if info else 1


def cmd_webhook(tg: Telegram):
    data = tg.call("getWebhookInfo")
    result = data.get("result") or {}
    print(json.dumps({
        "ok": data.get("ok"),
        "url": result.get("url") or "(empty)",
        "pending_update_count": result.get("pending_update_count"),
        "last_error_message": (result.get("last_error_message") or "")[:160],
    }, ensure_ascii=False, indent=2))
    return 0 if data.get("ok") else 1


def collect_updates(tg: Telegram) -> list[dict]:
    data = tg.call("getUpdates", {
        "timeout": 0, "limit": 100,
        "allowed_updates": json.dumps(["message", "channel_post", "my_chat_member"]),
    })
    if not data.get("ok"):
        print("getUpdates 失敗（若已設 webhook 屬正常）：",
              (data.get("description") or "")[:160])
        return []
    return data.get("result") or []


def update_chats(updates: list[dict]) -> dict:
    chats = {}
    for update in updates:
        for key in ("message", "channel_post", "my_chat_member", "edited_message"):
            msg = update.get(key) or {}
            chat = msg.get("chat") or {}
            if chat.get("id") is not None:
                chats[str(chat["id"])] = {
                    "chat_id": chat.get("id"),
                    "title": chat.get("title") or chat.get("username") or "",
                    "type": chat.get("type", ""),
                }
    return chats


def cmd_updates(tg: Telegram):
    updates = collect_updates(tg)
    chats = update_chats(updates)
    print(f"updates={len(updates)} chats={len(chats)}")
    for chat in chats.values():
        print(json.dumps(chat, ensure_ascii=False))
    return 0


def build_audit(tg: Telegram) -> list[dict]:
    info = bot_info(tg)
    bot_id = info.get("id")
    rows = db_rows()
    seen = set()
    audit = []
    for row in rows:
        chat_id = row["chat_id"]
        key = str(chat_id)
        duplicate = key in seen
        seen.add(key)
        live = live_chat(tg, chat_id)
        title = live.get("title") or row["label"] or key
        member = bot_membership(tg, chat_id, bot_id) if live.get("ok") and bot_id else ""
        flags = []
        if not live.get("ok"):
            flags.append("invalid")
        if duplicate:
            flags.append("duplicate")
        if RISK_RE.search(title):
            flags.append("keyword")
        if key in keep_ids() or live.get("username") == "lewislunora":
            flags.append("keep")
        audit.append({
            **row,
            "live": live,
            "bot_status": member,
            "title": title,
            "flags": flags,
            "action": "",
        })
    return audit


def cmd_audit(tg: Telegram):
    audit = build_audit(tg)
    print(json.dumps({"rows": len(audit), "items": audit}, ensure_ascii=False, indent=2))
    return 0


def cmd_purge(tg: Telegram, apply: bool, leave_risky: bool, force: bool):
    audit = build_audit(tg)
    keep = keep_ids()
    to_delete, to_leave = [], []
    seen = set()
    for item in audit:
        key = str(item["chat_id"])
        flags = set(item["flags"])
        duplicate = key in seen
        seen.add(key)
        if "keep" in flags and not force and not duplicate:
            continue
        if "invalid" in flags or duplicate:
            to_delete.append(item)
        elif leave_risky and "keyword" in flags:
            to_leave.append(item)

    print("== 清理計畫 ==")
    print(f"DB 列數：{len(audit)}｜刪除：{len(to_delete)}｜退出並刪除：{len(to_leave)}")
    for item in to_delete:
        print(json.dumps({"db_id": item["db_id"], "chat_id": item["chat_id"],
                          "title": item["title"], "flags": item["flags"]},
                         ensure_ascii=False))
    for item in to_leave:
        print(json.dumps({"db_id": item["db_id"], "chat_id": item["chat_id"],
                          "title": item["title"], "flags": item["flags"],
                          "action": "leaveChat"}, ensure_ascii=False))

    if not apply:
        print("\n目前是預覽。要真的執行請加 --apply")
        return 0

    conn = sqlite3.connect(DB_PATH)
    try:
        for item in to_leave:
            resp = tg.call("leaveChat", {"chat_id": item["chat_id"]})
            print(f"leaveChat {item['chat_id']}: {resp.get('ok')} "
                  f"{(resp.get('description') or '')[:100]}")
        for item in to_delete + to_leave:
            conn.execute("DELETE FROM accounts WHERE id=?", [item["db_id"]])
        conn.commit()
    finally:
        conn.close()
    print(f"已刪除 {len(to_delete) + len(to_leave)} 筆 DB 紀錄。")
    return 0


def _valid_chat_id(chat) -> bool:
    """chat id 必須是整數（群組／頻道為負數），排除文件佔位符。"""
    return bool(re.fullmatch(r"-?\d+", str(chat).strip()))


def cmd_send(tg: Telegram, chat, text: str, yes: bool):
    if not _valid_chat_id(chat):
        print(f"chat id 格式不對：{chat!r}（要像 -1001234567890 或 626453598）")
        return 2
    from marketing_system.services import content_guard

    review = content_guard.review(text, source="telegram_admin.send",
                                  platform="telegram", target=str(chat))
    if review["blocked"]:
        print("已擋下：", content_guard.detail(review))
        print(json.dumps(review, ensure_ascii=False, indent=2))
        return 2
    if not yes:
        print("內容審核通過。要真的送出請加 --yes")
        print(text)
        return 0
    resp = tg.call("sendMessage", {"chat_id": chat, "text": text})
    print(json.dumps({"ok": resp.get("ok"),
                      "description": (resp.get("description") or "")[:160]},
                     ensure_ascii=False, indent=2))
    return 0 if resp.get("ok") else 1


def cmd_leave(tg: Telegram, chat, apply: bool, force: bool):
    key = str(chat).strip()
    if not _valid_chat_id(key):
        print(f"chat id 格式不對：{chat!r}（要像 -1001234567890 或 626453598）")
        print("提示：`-100xxxxxxxxxx` 是文件佔位符，不是真的 chat id。")
        return 2
    if key in keep_ids() and not force:
        print(f"{chat} 是內部群／連動頻道，預設不退出（要退出加 --force）")
        return 1
    if not apply:
        print(f"預覽：會讓 bot 退出 {chat}。要執行請加 --apply")
        return 0
    resp = tg.call("leaveChat", {"chat_id": chat})
    print(json.dumps({"ok": resp.get("ok"),
                      "description": (resp.get("description") or "")[:160]},
                     ensure_ascii=False, indent=2))
    return 0 if resp.get("ok") else 1


def main(argv=None):
    global DB_PATH
    parser = argparse.ArgumentParser(description="Telegram bot 管理與群組盤點")
    parser.add_argument("--db", default=str(DB_PATH), help="SQLite 路徑")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("me", help="顯示 bot 身分（getMe）")
    sub.add_parser("webhook", help="顯示 webhook 狀態")
    sub.add_parser("updates", help="列出 bot 最近看到的群組")
    sub.add_parser("audit", help="盤點 DB 群組與 Telegram 實際狀態")

    purge = sub.add_parser("purge", help="刪除無效／重複群組紀錄，可選擇退出風險群")
    purge.add_argument("--apply", action="store_true", help="真的寫入 DB／呼叫 Telegram")
    purge.add_argument("--leave-risky", action="store_true",
                       help="額外讓 bot 退出標題像詐騙的群組")
    purge.add_argument("--force", action="store_true",
                       help="連內部群／連動頻道也列入（不建議）")

    send = sub.add_parser("send", help="經內容審核後發送訊息")
    send.add_argument("--chat", required=True)
    send.add_argument("--text", required=True)
    send.add_argument("--yes", action="store_true", help="真的送出")

    leave = sub.add_parser("leave", help="讓 bot 退出指定群組")
    leave.add_argument("--chat", required=True)
    leave.add_argument("--apply", action="store_true")
    leave.add_argument("--force", action="store_true")

    args = parser.parse_args(argv)
    DB_PATH = Path(args.db)
    tg = Telegram(load_token())

    if args.command == "me":
        return cmd_me(tg)
    if args.command == "webhook":
        return cmd_webhook(tg)
    if args.command == "updates":
        return cmd_updates(tg)
    if args.command == "audit":
        return cmd_audit(tg)
    if args.command == "purge":
        return cmd_purge(tg, args.apply, args.leave_risky, args.force)
    if args.command == "send":
        return cmd_send(tg, args.chat, args.text, args.yes)
    if args.command == "leave":
        return cmd_leave(tg, args.chat, args.apply, args.force)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

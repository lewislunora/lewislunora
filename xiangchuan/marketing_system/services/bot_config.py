"""Bot 內容設定的單一入口（persona、招呼語等）。

值存在 `bot_settings`，只放加密私有備份；管理員可從 `/admin/config.html` 編輯。
沒有設定時回程式內預設，行為與改動前相同。
"""
from ..database import execute, fetch, fetch_one

DEFAULTS = {
    "default_persona": (
        "你是翔川 Neo 的助理，用繁體中文像朋友一樣自然聊天。"
        "先回答對方的問題，必要時再問一句；不條列、不下標題、不長篇。"
    ),
    "welcome_message": "嗨，我是翔川的助理。想問方案、功能，還是要我幫你查東西？",
}

MAX_LEN = 4000


def get(key: str, default: str = "") -> str:
    row = fetch_one("SELECT value FROM bot_settings WHERE key=?", [key])
    if row and (row.get("value") or "").strip():
        return row["value"]
    return DEFAULTS.get(key, default)


def list_settings() -> list:
    stored = {r["key"]: r for r in fetch("SELECT * FROM bot_settings")}
    out = []
    for key, default in DEFAULTS.items():
        row = stored.get(key) or {}
        out.append({
            "key": key,
            "value": row.get("value") if row.get("value") is not None else default,
            "default": default,
            "customized": key in stored and bool((row.get("value") or "").strip()),
            "updated_at": row.get("updated_at", ""),
        })
    return out


def set_many(values: dict, actor: str = "") -> dict:
    allowed = set(DEFAULTS)
    changed = []
    for key, value in (values or {}).items():
        if key not in allowed:
            continue
        value = (value or "").strip()
        if len(value) > MAX_LEN:
            raise ValueError(f"{key} 太長（上限 {MAX_LEN} 字元）")
        execute(
            "INSERT INTO bot_settings (key, value, updated_at) VALUES (?, ?, datetime('now')) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            [key, value],
        )
        changed.append(key)
    for key in changed:
        execute(
            "INSERT INTO admin_audit(actor, target, action) VALUES(?, ?, ?)",
            [actor or "admin", f"bot_settings.{key}", "bot_setting"],
        )
    return {"changed": changed}


def reset(key: str, actor: str = "") -> bool:
    if key not in DEFAULTS:
        return False
    execute("DELETE FROM bot_settings WHERE key=?", [key])
    execute(
        "INSERT INTO admin_audit(actor, target, action) VALUES(?, ?, ?)",
        [actor or "admin", f"bot_settings.{key}", "bot_reset"],
    )
    return True

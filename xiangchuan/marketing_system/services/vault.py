"""站內加密金庫：讓管理員在控制後台改金鑰，不必進 Render。

設計取捨：
- 明文只在記憶體（`os.environ`）與管理員儲存當下出現；DB 只存 Fernet 密文。
- 需要 `VAULT_SECRET` 才能加解密；沒設定時金庫停用，網站照舊讀 Render 環境變數。
- 只回布林與時間戳，永不回值、長度、前綴。
- 金鑰名稱限大寫環境變數格式，並排除會影響行程本身的危險名稱。
- 每次異動寫 `admin_audit`（只記名稱與動作，不記值）。
"""
import base64
import hashlib
import logging
import os
import re
import sys

from ..database import execute, fetch

logger = logging.getLogger(__name__)

SALT = "lewislunora-vault:v1:"
NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")

# 不可由站內金庫覆寫的名稱：會影響 Python 行程或金庫自身。
DENY = {
    "PATH", "HOME", "PORT", "PYTHONPATH", "PYTHONHOME", "LD_PRELOAD",
    "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES",
    "VAULT_SECRET", "RENDER", "RENDER_EXTERNAL_URL", "RENDER_SERVICE_ID",
    "DATABASE_URL", "PWD", "SHELL", "USER", "TMPDIR",
}

_MAX_VALUE_LEN = 8192

_BASE_ENV = None  # 第一次 hydrate 前的原始環境，刪除覆寫時用來還原
_APPLIED = set()  # 上次實際套用的名稱；刪除後即使 DB 已無資料也要還原


def configured() -> bool:
    return bool((os.environ.get("VAULT_SECRET") or "").strip())


def _cipher():
    secret = (os.environ.get("VAULT_SECRET") or "").strip()
    if not secret:
        return None
    try:
        from cryptography.fernet import Fernet
    except Exception as e:  # pragma: no cover - cryptography 應在 requirements 內
        logger.error("vault: cryptography unavailable: %s", e)
        return None
    key = base64.urlsafe_b64encode(hashlib.sha256((SALT + secret).encode()).digest())
    return Fernet(key)


def validate_name(name: str) -> str:
    name = (name or "").strip().upper()
    if not NAME_RE.match(name):
        raise ValueError("金鑰名稱只能是大寫字母、數字與底線，且以字母開頭（2–64 字元）")
    if name in DENY:
        raise ValueError("這個名稱會影響服務本身，不能在站內金庫修改")
    return name


def load() -> dict:
    """回傳 name -> 明文；無法解密或未設定 VAULT_SECRET 時回空字典。"""
    cipher = _cipher()
    if not cipher:
        return {}
    out = {}
    for row in fetch("SELECT name, cipher FROM secret_vault"):
        try:
            out[row["name"]] = cipher.decrypt(row["cipher"].encode()).decode()
        except Exception as e:
            logger.warning("vault: 無法解密 %s（VAULT_SECRET 可能已更換）: %s", row["name"], e)
    return out


def items() -> list:
    return fetch(
        "SELECT name, updated_by, updated_at FROM secret_vault ORDER BY name"
    )


def set_secret(name: str, value: str, actor: str = "") -> str:
    name = validate_name(name)
    if not value:
        raise ValueError("值不能是空白（要移除請用刪除）")
    if len(value) > _MAX_VALUE_LEN:
        raise ValueError(f"值太長（上限 {_MAX_VALUE_LEN} 字元）")
    cipher = _cipher()
    if not cipher:
        raise RuntimeError("尚未設定 VAULT_SECRET，站內金庫未啟用")
    token = cipher.encrypt(value.encode()).decode()
    execute(
        "INSERT INTO secret_vault (name, cipher, updated_by, updated_at) "
        "VALUES (?, ?, ?, datetime('now')) "
        "ON CONFLICT(name) DO UPDATE SET cipher=excluded.cipher, "
        "updated_by=excluded.updated_by, updated_at=excluded.updated_at",
        [name, token, actor],
    )
    execute(
        "INSERT INTO admin_audit(actor, target, action) VALUES(?, ?, ?)",
        [actor or "admin", name, "secret_set"],
    )
    hydrate_env()
    return name


def delete_secret(name: str, actor: str = "") -> bool:
    name = validate_name(name)
    row = fetch("SELECT name FROM secret_vault WHERE name=?", [name])
    if not row:
        return False
    execute("DELETE FROM secret_vault WHERE name=?", [name])
    execute(
        "INSERT INTO admin_audit(actor, target, action) VALUES(?, ?, ?)",
        [actor or "admin", name, "secret_delete"],
    )
    hydrate_env()
    return True


def _patch_modules(resolved: dict) -> None:
    """把新值同步到已 import 的模組常數（`from ..config import X` 的副本）。"""
    import marketing_system.config as cfg

    for name, value in resolved.items():
        setattr(cfg, name, value)
    for mod_name, mod in list(sys.modules.items()):
        if not mod_name.startswith("marketing_system") or mod is None:
            continue
        for name, value in resolved.items():
            if hasattr(mod, name):
                try:
                    setattr(mod, name, value)
                except Exception:
                    pass


def hydrate_env() -> dict:
    """把金庫覆寫套進 os.environ；刪除的項目還原成啟動時的值。

    回傳實際套用的名稱（不含值），供 API 與紀錄使用。
    """
    global _BASE_ENV, _APPLIED
    if _BASE_ENV is None:
        _BASE_ENV = dict(os.environ)
        _APPLIED = set()
    overrides = load()
    db_names = {r["name"] for r in fetch("SELECT name FROM secret_vault")}
    touched = set(overrides) | db_names | _APPLIED
    resolved = {}
    for name in touched:
        if name in overrides:
            os.environ[name] = overrides[name]
            resolved[name] = overrides[name]
        else:
            base = _BASE_ENV.get(name)
            if base is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = base
            resolved[name] = base or ""
    if resolved:
        _patch_modules(resolved)
    _APPLIED = set(overrides)
    return {"applied": sorted(overrides), "count": len(overrides)}


def status() -> dict:
    """金鑰總覽：只回布林與來源，不回值。"""
    from .credential_catalog import CREDENTIAL_GROUPS

    stored = {r["name"]: r for r in items()}
    groups = []
    for g in CREDENTIAL_GROUPS:
        rows = []
        for it in g["items"]:
            key = it["key"]
            in_vault = key in stored
            in_env = bool((_BASE_ENV or os.environ).get(key, "").strip())
            rows.append({
                "key": key,
                "label": it["label"],
                "where": it.get("where", ""),
                "url": it.get("url", ""),
                "note": it.get("note", ""),
                "optional": bool(it.get("optional")),
                "set": in_vault or in_env,
                "source": "vault" if in_vault else ("env" if in_env else ""),
                "updated_at": (stored.get(key) or {}).get("updated_at", ""),
                "updated_by": (stored.get(key) or {}).get("updated_by", ""),
            })
        needs = g.get("needs") or []
        groups.append({
            "id": g["id"],
            "title": g["title"],
            "icon": g["icon"],
            "note": g.get("note", ""),
            "ready": all((it["set"] for it in rows if it["key"] in needs)) if needs else None,
            "ready_label": g.get("ready_label", ""),
            "items": rows,
        })
    return {
        "vault_enabled": configured(),
        "groups": groups,
        "counts": {
            "set": sum(1 for g in groups for it in g["items"] if it["set"]),
            "total": sum(len(g["items"]) for g in groups),
            "vault": len(stored),
        },
        "where_to_set": "站內金庫（需 VAULT_SECRET）或 Render → Environment",
    }

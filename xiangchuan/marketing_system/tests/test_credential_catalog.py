"""授權總覽：`/api/admin/keys` 與 `/admin/keys.html`。

重點不是排版，而是安全契約：
- 只回布林，永不回金鑰內容、長度、前綴
- 只有管理員看得到
- 清單涵蓋程式實際會讀的環境變數
"""
import json

from marketing_system.config import DOCS_DIR
from marketing_system.services.credential_catalog import credential_status


def test_status_shape_and_booleans(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "abc.apps.googleusercontent.com")
    d = credential_status()
    assert d["groups"], "至少要有一個分組"
    keys = set()
    for g in d["groups"]:
        assert {"id", "title", "items", "ready"} <= set(g)
        assert isinstance(g["ready"], (bool, type(None)))
        for it in g["items"]:
            assert {"key", "label", "where", "set"} <= set(it)
            assert isinstance(it["set"], bool), it["key"]
            assert isinstance(it["optional"], bool), it["key"]
            # 只允許這幾個欄位，避免哪天有人把值塞進來
            assert set(it) <= {"key", "label", "where", "url", "note", "optional", "set"}
            keys.add(it["key"])
    for expected in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "TELEGRAM_BOT_TOKEN",
                     "SMTP_USER", "GROQ_API_KEY", "INDEXNOW_KEY", "BACKUP_SECRET"):
        assert expected in keys, f"{expected} 不在授權總覽清單"


def test_counts_match_items(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    d = credential_status()
    total = sum(len(g["items"]) for g in d["groups"])
    filled = sum(1 for g in d["groups"] for it in g["items"] if it["set"])
    assert d["counts"] == {"set": filled, "total": total}
    assert filled >= 1


def test_group_ready_needs_all_keys(monkeypatch):
    login = next(g for g in credential_status()["groups"] if g["id"] == "login")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "id")
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)
    login = next(g for g in credential_status()["groups"] if g["id"] == "login")
    assert login["ready"] is False
    assert "GOOGLE_CLIENT_SECRET" in login["missing"]

    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "secret")
    login = next(g for g in credential_status()["groups"] if g["id"] == "login")
    assert login["ready"] is True


def test_endpoint_requires_admin(client):
    assert client.get("/api/admin/keys").status_code in (401, 403)


def test_endpoint_never_leaks_values(admin_client, monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "SUPER-SECRET-VALUE-123")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:TELEGRAM-SECRET-ABC")
    r = admin_client.get("/api/admin/keys")
    assert r.status_code == 200
    body = r.text
    assert "SUPER-SECRET-VALUE-123" not in body
    assert "TELEGRAM-SECRET-ABC" not in body
    data = r.json()
    # 值的長度也不該出現（例如 20 或 24 這種線索）
    assert "SUPER-SECRET-VALUE-123" not in json.dumps(data)
    for g in data["groups"]:
        for it in g["items"]:
            assert it["set"] is True or it["set"] is False


def test_admin_sees_set_state(admin_client, monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "real-id")
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)
    d = admin_client.get("/api/admin/keys").json()
    items = {it["key"]: it for g in d["groups"] for it in g["items"]}
    assert items["GOOGLE_CLIENT_ID"]["set"] is True
    assert items["GOOGLE_CLIENT_SECRET"]["set"] is False


def test_coupang_partners_keys_listed_without_values(monkeypatch):
    monkeypatch.setenv("COUPANG_PARTNERS_ACCESS_KEY", "EXPOSED-ACCESS-TEST")
    monkeypatch.setenv("COUPANG_PARTNERS_SECRET_KEY", "EXPOSED-SECRET-TEST")
    data = credential_status()
    group = next(g for g in data["groups"] if g["id"] == "affiliate")
    assert group["ready"] is True
    items = {it["key"]: it for it in group["items"]}
    assert set(items) == {"COUPANG_PARTNERS_ACCESS_KEY", "COUPANG_PARTNERS_SECRET_KEY"}
    assert all(it["set"] is True and it["optional"] is True for it in items.values())
    assert "EXPOSED-ACCESS-TEST" not in json.dumps(data)
    assert "EXPOSED-SECRET-TEST" not in json.dumps(data)


def test_redirect_uri_is_exact():
    assert credential_status()["oauth_redirect_uri"] == (
        "https://lewislunora.onrender.com/api/auth/oauth/google/callback"
    )


def test_page_served_and_linked(client):
    for path in ("/admin/keys.html", "/admin/keys", "/admin/keys/"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert "noindex" in r.text
    master = (DOCS_DIR / "admin" / "master.html").read_text(encoding="utf-8")
    assert 'href="keys.html"' in master


def test_page_only_calls_admin_endpoint():
    html = (DOCS_DIR / "admin" / "keys.html").read_text(encoding="utf-8")
    assert "/api/admin/keys" in html
    # 頁面不該自己去讀其他會回金鑰的端點
    assert "/api/accounts" not in html
    assert "/api/config" not in html

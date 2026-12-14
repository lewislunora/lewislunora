"""站內金庫與可編輯 bot 內容的契約測試。

重點：
- 只回布林／來源，永不回值。
- 沒 VAULT_SECRET 時不能寫入，網站照舊用環境變數。
- 刪除覆寫後回退到原本的環境變數。
- 一般會員不能讀帳號、設定或觸發對外通知。
"""
import json

import pytest

import marketing_system.config as cfg
from marketing_system.database import execute, fetch, fetch_one
from marketing_system.services import bot_config, notify_templates, vault

_ORIGINAL = {k: getattr(cfg, k) for k in dir(cfg) if k.isupper()}


@pytest.fixture(autouse=True)
def clean_vault(monkeypatch):
    """每個測試都從「沒有金庫、沒有覆寫」開始。"""
    monkeypatch.delenv("VAULT_SECRET", raising=False)
    vault._BASE_ENV = None
    yield
    for key, value in _ORIGINAL.items():
        setattr(cfg, key, value)
    vault._BASE_ENV = None


class TestVaultAccess:
    def test_anonymous_cannot_read(self, client):
        assert client.get("/api/admin/vault").status_code == 401

    def test_anonymous_cannot_write(self, client):
        assert client.put("/api/admin/vault/TELEGRAM_BOT_TOKEN", json={"value": "x"}).status_code == 401

    def test_non_admin_forbidden(self, client):
        execute(
            "INSERT INTO users (username, email, password_hash, salt, token, is_admin, is_active) "
            "VALUES (?, ?, ?, ?, ?, 0, 1)",
            ["vault_member", "member@test.com", "x", "s", "member-token"],
        )
        client.cookies.set("token", "member-token")
        assert client.get("/api/admin/vault").status_code == 403

    def test_write_blocked_without_secret(self, admin_client):
        resp = admin_client.put("/api/admin/vault/TELEGRAM_BOT_TOKEN", json={"value": "abc"})
        assert resp.status_code == 409
        assert not fetch("SELECT * FROM secret_vault")

    def test_status_says_not_configured(self, admin_client):
        data = admin_client.get("/api/admin/vault").json()
        assert data["vault_enabled"] is False
        assert data["counts"]["vault"] == 0


class TestVaultRoundtrip:
    def test_set_never_returns_value(self, admin_client, monkeypatch):
        monkeypatch.setenv("VAULT_SECRET", "unit-test-secret")
        vault._BASE_ENV = None
        resp = admin_client.put("/api/admin/vault/TELEGRAM_BOT_TOKEN", json={"value": "tok-123456"})
        assert resp.status_code == 200
        assert "tok-123456" not in resp.text

        stored = fetch_one("SELECT cipher FROM secret_vault WHERE name='TELEGRAM_BOT_TOKEN'")
        assert stored and "tok-123456" not in stored["cipher"]

        data = admin_client.get("/api/admin/vault").json()
        assert data["vault_enabled"] is True
        assert "tok-123456" not in json.dumps(data)
        assert data["counts"]["vault"] == 1

    def test_set_hydrates_env_and_catalog(self, admin_client, monkeypatch):
        monkeypatch.setenv("VAULT_SECRET", "unit-test-secret")
        vault._BASE_ENV = None
        admin_client.put("/api/admin/vault/TELEGRAM_BOT_TOKEN", json={"value": "tok-live"})
        import os
        assert os.environ["TELEGRAM_BOT_TOKEN"] == "tok-live"
        assert cfg.TELEGRAM_BOT_TOKEN == "tok-live"

        keys = admin_client.get("/api/admin/keys").json()
        item = next(
            it for g in keys["groups"] for it in g["items"] if it["key"] == "TELEGRAM_BOT_TOKEN"
        )
        assert item["set"] is True

    def test_delete_falls_back_to_env(self, admin_client, monkeypatch):
        monkeypatch.setenv("VAULT_SECRET", "unit-test-secret")
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "env-token")
        vault._BASE_ENV = None
        import os

        admin_client.put("/api/admin/vault/TELEGRAM_BOT_TOKEN", json={"value": "vault-token"})
        assert os.environ["TELEGRAM_BOT_TOKEN"] == "vault-token"

        resp = admin_client.delete("/api/admin/vault/TELEGRAM_BOT_TOKEN")
        assert resp.status_code == 200
        assert os.environ["TELEGRAM_BOT_TOKEN"] == "env-token"
        assert cfg.TELEGRAM_BOT_TOKEN == "env-token"
        assert not fetch("SELECT * FROM secret_vault")

    def test_delete_missing_is_404(self, admin_client, monkeypatch):
        monkeypatch.setenv("VAULT_SECRET", "unit-test-secret")
        assert admin_client.delete("/api/admin/vault/NOT_IN_VAULT").status_code == 404

    @pytest.mark.parametrize("name", ["path", "PATH", "VAULT_SECRET", "1BAD", "bad-name"])
    def test_bad_names_rejected(self, admin_client, monkeypatch, name):
        monkeypatch.setenv("VAULT_SECRET", "unit-test-secret")
        resp = admin_client.put(f"/api/admin/vault/{name}", json={"value": "x"})
        assert resp.status_code == 400

    def test_audit_written_without_value(self, admin_client, monkeypatch):
        monkeypatch.setenv("VAULT_SECRET", "unit-test-secret")
        admin_client.put("/api/admin/vault/GROQ_API_KEY", json={"value": "secret-value"})
        rows = fetch("SELECT * FROM admin_audit")
        assert rows
        assert "secret-value" not in json.dumps(rows, ensure_ascii=False)
        assert any(r["target"] == "GROQ_API_KEY" for r in rows)

    def test_reload_endpoint_requires_admin(self, client):
        assert client.post("/api/admin/vault/reload").status_code == 401


class TestBotSettings:
    def test_requires_admin(self, client):
        assert client.get("/api/admin/bot-settings").status_code == 401

    def test_defaults_then_customize(self, admin_client):
        data = admin_client.get("/api/admin/bot-settings").json()
        persona = next(i for i in data["items"] if i["key"] == "default_persona")
        assert persona["customized"] is False
        assert persona["value"] == persona["default"]

        resp = admin_client.put(
            "/api/admin/bot-settings",
            json={"values": {"default_persona": "用台語親切回一句。"}},
        )
        assert resp.status_code == 200
        assert bot_config.get("default_persona") == "用台語親切回一句。"

        data = admin_client.get("/api/admin/bot-settings").json()
        persona = next(i for i in data["items"] if i["key"] == "default_persona")
        assert persona["customized"] is True

        assert admin_client.post("/api/admin/bot-settings/default_persona/reset").status_code == 200
        assert bot_config.get("default_persona") == bot_config.DEFAULTS["default_persona"]

    def test_persona_used_by_natural_reply(self, admin_client):
        from marketing_system.services import natural_reply
        admin_client.put(
            "/api/admin/bot-settings",
            json={"values": {"default_persona": "你是測試角色。"}},
        )
        assert natural_reply._default_persona() == "你是測試角色。"

    def test_unknown_key_ignored(self, admin_client):
        resp = admin_client.put("/api/admin/bot-settings", json={"values": {"nope": "x"}})
        assert resp.status_code == 200
        assert resp.json()["changed"] == []


class TestNotifyTemplates:
    def test_requires_admin(self, client):
        assert client.get("/api/admin/notify-templates").status_code == 401

    def test_render_uses_custom_template(self, admin_client):
        resp = admin_client.put(
            "/api/admin/notify-templates/contact",
            json={"subject": "新名單", "body": "姓名：{name}\n需求：{need}"},
        )
        assert resp.status_code == 200
        subject, body = notify_templates.render("contact", {"姓名": "小明", "需求": "網站"})
        assert subject == "新名單"
        assert "小明" in body and "網站" in body

    def test_empty_field_line_removed(self, admin_client):
        admin_client.put(
            "/api/admin/notify-templates/contact",
            json={"subject": "S", "body": "姓名：{name}\n公司：{company}"},
        )
        _, body = notify_templates.render("contact", {"姓名": "小明"})
        assert "公司" not in body

    def test_reset_returns_default(self, admin_client):
        admin_client.put(
            "/api/admin/notify-templates/comment",
            json={"subject": "改過", "body": "改過"},
        )
        assert admin_client.post("/api/admin/notify-templates/comment/reset").status_code == 200
        subject, _ = notify_templates.render("comment", {})
        assert subject == notify_templates.DEFAULTS["comment"]["subject"]

    def test_unknown_event(self, admin_client):
        assert admin_client.put(
            "/api/admin/notify-templates/nope", json={"subject": "a", "body": "b"}
        ).status_code == 404


class TestAITemplates:
    def test_requires_admin(self, client):
        assert client.get("/api/admin/templates").status_code == 401

    def test_crud(self, admin_client):
        created = admin_client.post(
            "/api/admin/templates",
            json={"name": "hook_v1", "prompt_template": "寫一個 {topic} 開頭", "platform": "threads"},
        )
        assert created.status_code == 200
        tid = created.json()["id"]

        items = admin_client.get("/api/admin/templates").json()["items"]
        assert any(t["name"] == "hook_v1" for t in items)

        updated = admin_client.put(
            f"/api/admin/templates/{tid}",
            json={"name": "hook_v2", "prompt_template": "更新", "platform": "threads", "category": "hook"},
        )
        assert updated.status_code == 200
        assert fetch_one("SELECT name FROM ai_templates WHERE id=?", [tid])["name"] == "hook_v2"

        assert admin_client.delete(f"/api/admin/templates/{tid}").status_code == 200
        assert not fetch_one("SELECT id FROM ai_templates WHERE id=?", [tid])

    def test_duplicate_name_rejected(self, admin_client):
        body = {"name": "dup", "prompt_template": "x"}
        assert admin_client.post("/api/admin/templates", json=body).status_code == 200
        assert admin_client.post("/api/admin/templates", json=body).status_code == 409


class TestSecurityHardening:
    def test_config_page_served(self, client):
        for path in ("/admin/config.html", "/admin/config", "/admin/config/"):
            resp = client.get(path)
            assert resp.status_code == 200, path
            assert "noindex" in resp.text

    def test_config_page_has_no_secret_reads(self):
        from marketing_system.config import DOCS_DIR
        html = (DOCS_DIR / "admin" / "config.html").read_text(encoding="utf-8")
        assert "/api/admin/vault" in html
        assert "/api/accounts" not in html
        assert "/api/config" not in html

    def test_private_site_setting_requires_admin(self, client, admin_client):
        admin_client.put(
            "/api/site-settings", json={"key": "internal_note", "value": '{"a":1}'}
        )
        assert client.get("/api/site-settings/internal_note").status_code == 401
        assert admin_client.get("/api/site-settings/internal_note").json() == {"a": 1}

    def test_public_site_setting_stays_public(self, client, admin_client):
        admin_client.put(
            "/api/site-settings", json={"key": "monetize", "value": '{"show":true}'}
        )
        assert client.get("/api/site-settings/monetize").json() == {"show": True}

    def test_accounts_require_admin(self, client):
        assert client.get("/api/accounts").status_code == 401

    def test_notify_test_requires_admin(self, client):
        assert client.get("/api/notify/test").status_code == 401

    def test_backup_requires_admin(self, client):
        assert client.get("/api/backup").status_code == 401

    def test_backup_excludes_account_credentials(self, admin_client):
        execute(
            "INSERT INTO accounts (platform, label, credentials) VALUES (?, ?, ?)",
            ["telegram", "x", '{"bot_token":"top-secret"}'],
        )
        resp = admin_client.get("/api/backup")
        assert resp.status_code == 200
        assert "accounts" not in resp.json()["tables"]

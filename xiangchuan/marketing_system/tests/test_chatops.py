import pytest

from marketing_system.services import chatops


ADMIN = "626453598"
STRANGER = "999999999"


def test_help_public_vs_internal():
    public = chatops.help_text(STRANGER, is_internal=False)
    assert "/status" in public
    assert "/waf_request" not in public
    internal = chatops.help_text(ADMIN, is_internal=True)
    assert "/waf_request" in internal


def test_status_admin_only():
    assert "系統狀態" in chatops.status_text(ADMIN)
    assert "僅供站長" in chatops.status_text(STRANGER)


def test_audit_admin_only():
    assert "Telegram chat 紀錄" in chatops.audit_text(ADMIN)
    assert "僅供站長" in chatops.audit_text(STRANGER)


def test_seo_admin_only():
    assert "SEO 設定" in chatops.seo_text(ADMIN)
    assert "僅供站長" in chatops.seo_text(STRANGER)


def test_waf_request_validates_ip(monkeypatch):
    monkeypatch.setenv("TELEGRAM_ADMIN_CHAT_IDS", ADMIN)
    chatops.ADMIN_CHAT_IDS = {ADMIN}
    assert "不是有效 IP" in chatops.waf_request(ADMIN, "allow not-an-ip")
    result = chatops.waf_request(ADMIN, "block 1.2.3.4 測試用")
    assert "已建立 WAF 需求單" in result
    assert "1.2.3.4" in result
    assert "不會直接改 Cloudflare" in result


def test_waf_request_stranger_blocked():
    assert "僅供站長" in chatops.waf_request(STRANGER, "allow 8.8.8.8")


def test_waf_list_admin_only():
    assert "WAF 需求單" in chatops.waf_list(ADMIN)
    assert "僅供站長" in chatops.waf_list(STRANGER)


def test_handle_routes_aliases(monkeypatch):
    monkeypatch.setenv("TELEGRAM_ADMIN_CHAT_IDS", ADMIN)
    chatops.ADMIN_CHAT_IDS = {ADMIN}
    assert "SEO 設定" in chatops.handle(ADMIN, "seo")
    assert "WAF 需求單" in chatops.handle(ADMIN, "waf", "allow 9.9.9.9 test")
    assert chatops.handle(ADMIN, "deploy") is None


def test_line_webhook_signature(admin_client, monkeypatch):
    secret = "line-test-secret"
    monkeypatch.setenv("LINE_CHANNEL_SECRET", secret)
    monkeypatch.setenv("LINE_ADMIN_USER_ID", "Uadmin")
    import base64
    import hashlib
    import hmac
    import json

    body = json.dumps({"events": []}).encode()
    sig = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()
    resp = admin_client.post(
        "/api/line/webhook",
        data=body,
        headers={"X-Line-Signature": sig, "Content-Type": "application/json"},
    )
    assert resp.status_code == 200
    assert resp.json()["processed"] == 0


def test_line_webhook_requires_admin_user(admin_client, monkeypatch):
    import base64
    import hashlib
    import hmac
    import json

    monkeypatch.setenv("LINE_CHANNEL_SECRET", "line-test-secret")
    monkeypatch.delenv("LINE_ADMIN_USER_ID", raising=False)
    body = json.dumps({"events": []}).encode()
    sig = base64.b64encode(
        hmac.new(b"line-test-secret", body, hashlib.sha256).digest()
    ).decode()
    resp = admin_client.post(
        "/api/line/webhook",
        data=body,
        headers={"X-Line-Signature": sig, "Content-Type": "application/json"},
    )
    assert resp.status_code == 200
    assert resp.json()["processed"] == 0

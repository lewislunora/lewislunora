import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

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
    assert "部署" in chatops.handle(ADMIN, "deploy")
    assert chatops.handle(ADMIN, "unknown_command") is None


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


class _DeployHook(BaseHTTPRequestHandler):
    hits = 0

    def log_message(self, *args):
        pass

    def do_POST(self):
        type(self).hits += 1
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")


@pytest.fixture
def deploy_hook(monkeypatch):
    _DeployHook.hits = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), _DeployHook)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("RENDER_DEPLOY_HOOK", f"http://127.0.0.1:{server.server_port}/hook/secret")
    monkeypatch.setenv("TELEGRAM_ADMIN_CHAT_IDS", ADMIN)
    chatops.ADMIN_CHAT_IDS = {ADMIN}
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


def _code_from(text):
    import re
    match = re.search(r"/deploy confirm ([0-9A-F]{6})", text)
    assert match, text
    return match.group(1)


def test_deploy_requires_admin(deploy_hook):
    assert "僅供站長" in chatops.deploy_text(STRANGER, "")


def test_deploy_needs_confirm_then_triggers(deploy_hook):
    first = chatops.deploy_text(ADMIN, "")
    assert "準備部署" in first
    code = _code_from(first)
    assert _DeployHook.hits == 0

    second = chatops.deploy_text(ADMIN, f"confirm {code}")
    assert "部署已觸發" in second
    assert _DeployHook.hits == 1
    # 不可把 hook URL 回傳給使用者
    assert "hook/secret" not in first + second


def test_deploy_bad_code(deploy_hook):
    assert "找不到" in chatops.deploy_text(ADMIN, "confirm ABCDEF")


def test_deploy_cooldown_after_trigger(deploy_hook):
    code = _code_from(chatops.deploy_text(ADMIN, ""))
    assert "部署已觸發" in chatops.deploy_text(ADMIN, f"confirm {code}")
    assert "冷卻" in chatops.deploy_text(ADMIN, "")


def test_deploy_missing_hook(monkeypatch):
    monkeypatch.delenv("RENDER_DEPLOY_HOOK", raising=False)
    monkeypatch.setenv("TELEGRAM_ADMIN_CHAT_IDS", ADMIN)
    chatops.ADMIN_CHAT_IDS = {ADMIN}
    assert "尚未設定部署鉤子" in chatops.deploy_text(ADMIN, "")


def test_deploy_status(deploy_hook):
    assert "沒有部署紀錄" in chatops.deploy_text(ADMIN, "status")
    code = _code_from(chatops.deploy_text(ADMIN, ""))
    chatops.deploy_text(ADMIN, f"confirm {code}")
    assert "最近部署紀錄" in chatops.deploy_text(ADMIN, "status")


def test_line_admin_override():
    assert "系統狀態" in chatops.handle("Uline", "status", is_internal=True, admin_ok=True)

"""跨站登入 / 註冊阻斷點修復與唯讀 /api/auth/providers 狀態盤點。"""
import urllib.parse
from unittest.mock import patch

from fastapi.testclient import TestClient
from starlette.requests import Request

from marketing_system.api import server
from marketing_system.config import DOCS_DIR
from marketing_system.database import execute
from marketing_system.services.social_auth import _allowed_next


class TestCrossSiteCorsAndFrontend:
    def test_cors_allows_github_pages_with_credentials(self, client):
        r = client.options(
            "/api/auth/login",
            headers={
                "Origin": "https://lewislunora.github.io",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        assert r.status_code == 200
        assert r.headers.get("access-control-allow-origin") == "https://lewislunora.github.io"
        assert r.headers.get("access-control-allow-credentials") == "true"

    def test_login_page_does_not_send_third_party_cookies_on_post(self):
        html = (DOCS_DIR / "login.html").read_text(encoding="utf-8")
        assert "method: 'POST', credentials: 'omit'" in html
        assert "/api/auth/providers" in html
        assert "statusData.status" in html

    def test_mirror_api_base_url_is_consistent(self):
        auth_js = (DOCS_DIR / "js" / "auth.js").read_text(encoding="utf-8")
        bridge_js = (DOCS_DIR / "js" / "site-bridge.js").read_text(encoding="utf-8")
        assert "window.SiteBridge.API" in auth_js
        assert "https://lewislunora.onrender.com" in auth_js
        assert "https://lewislunora.onrender.com" in bridge_js

    def test_csp_allows_telegram_login_widget(self, client):
        r = client.get("/api/health")
        assert "https://telegram.org" in r.headers.get("content-security-policy", "")


def _dummy_request():
    return Request({"type": "http", "scheme": "http", "server": ("testserver", 80),
                    "path": "/", "headers": []})


class TestNextWhitelist:
    def test_server_rejects_spoofed_allowed_hosts(self, client):
        for bad in (
            "https://lewislunora.github.io.evil.com/phish",
            "https://lewislunora.github.io@evil.com/phish",
            "https://lewislunora.onrender.com.evil.com/phish",
            "//evil.com/phish",
        ):
            assert server._safe_next(bad, _dummy_request()) == ""

    def test_server_accepts_canonical_github_pages_next(self, client):
        assert server._safe_next("https://lewislunora.github.io/lewislunora/", _dummy_request()) == \
            "https://lewislunora.github.io/lewislunora/"

    def test_social_auth_rejects_spoofed_allowed_hosts(self):
        assert _allowed_next("https://lewislunora.github.io/lewislunora/") is True
        assert _allowed_next("https://lewislunora.github.io.evil.com/") is False
        assert _allowed_next("https://lewislunora.github.io@evil.com/") is False
        assert _allowed_next("/index.html") is True
        assert _allowed_next("//evil.com") is False

    def test_oauth_callback_ignores_spoofed_next_cookie(self, client):
        with patch("marketing_system.services.social_auth.GOOGLE_CLIENT_ID", "gid"), \
             patch("marketing_system.services.social_auth.GOOGLE_CLIENT_SECRET", "gsec"):
            a = client.get("/api/auth/google/login?next=https://lewislunora.github.io.evil.com/x",
                           follow_redirects=False)
            state = urllib.parse.parse_qs(urllib.parse.urlparse(a.headers["location"]).query)["state"][0]
            with patch("marketing_system.api.server.exchange_and_profile", return_value={
                    "provider_id": "g-safe", "name": "Safe", "email": "", "avatar": ""}):
                cb = client.get(f"/api/auth/google/callback?code=x&state={state}", follow_redirects=False)
        assert "evil.com" not in cb.headers["location"]


class TestPublicBaseAndCookies:
    def test_https_render_uses_public_base_and_samesite_none_secure(self, monkeypatch):
        monkeypatch.setenv("BASE_URL", "https://lewislunora.onrender.com")
        https_client = TestClient(server.app, base_url="https://lewislunora.onrender.com")
        execute("INSERT INTO users (username, email, password_hash, salt, token) VALUES (?,?,?,?,?)",
                ["cookie@test.com", "cookie@test.com", "x", "s", "cookie-token"])
        r = https_client.get("/api/auth/set-cookie?token=cookie-token&next=/index.html",
                             follow_redirects=False)
        assert r.status_code in (302, 307)
        set_cookie = r.headers.get("set-cookie", "")
        assert "samesite=none" in set_cookie.lower()
        assert "secure" in set_cookie.lower()

        with patch("marketing_system.services.social_auth.GOOGLE_CLIENT_ID", "gid"), \
             patch("marketing_system.services.social_auth.GOOGLE_CLIENT_SECRET", "gsec"):
            a = https_client.get("/api/auth/google/login?next=/index.html", follow_redirects=False)
        q = urllib.parse.parse_qs(urllib.parse.urlparse(a.headers["location"]).query)
        assert q["redirect_uri"][0] == "https://lewislunora.onrender.com/api/auth/google/callback"
        state_cookie = a.headers.get("set-cookie", "")
        assert "secure" in state_cookie.lower()


class TestReadOnlyProviderStatus:
    def test_status_inventory_has_no_secret_or_token_values(self, client, monkeypatch):
        monkeypatch.setenv("GOOGLE_CLIENT_ID", "fake-visible-client-id")
        monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "fake-super-secret-value")
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:fake-telegram-secret")

        r = client.get("/api/auth/providers")
        assert r.status_code == 200
        d = r.json()
        status = {s["provider"]: s for s in d["status"]}
        for p in ("google", "line", "telegram", "facebook", "instagram", "email_password"):
            assert p in status
            assert status[p]["supported"] is True
        assert status["google"]["configured"] is True
        assert status["google"]["missing_credentials"] == []
        assert "LINE_LOGIN_CHANNEL_ID" in status["line"]["missing_credentials"]
        assert "LINE_LOGIN_CHANNEL_SECRET" in status["line"]["missing_credentials"]
        assert "TELEGRAM_BOT_TOKEN" not in status["telegram"]["missing_credentials"]
        assert "TELEGRAM_BOT_USERNAME" in status["telegram"]["missing_credentials"]
        assert status["google"]["callback_url"].endswith("/api/auth/google/callback")
        for secret in ("fake-super-secret-value", "fake-telegram-secret", "fake-visible-client-id"):
            assert secret not in r.text
        for item in d["status"]:
            assert "last_error" in item and "last_error_at" in item

    def test_recent_error_is_sanitized_generic_message(self, client, monkeypatch):
        monkeypatch.setenv("GOOGLE_CLIENT_ID", "fake-visible-client-id")
        monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "fake-super-secret-value")
        with patch("marketing_system.api.server.exchange_and_profile",
                   side_effect=RuntimeError("leak fake-super-secret-value")):
            server._record_oauth_error("google", "EXCHANGE_FAILED")
        r = client.get("/api/auth/providers")
        google = next(s for s in r.json()["status"] if s["provider"] == "google")
        assert google["last_error"] == "取得帳號資料失敗，請稍後再試"
        assert "fake-super-secret-value" not in r.text

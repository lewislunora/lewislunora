"""PR #24/#25/#26/#27 登入對齊：Callback / providers 欄位 / 跨站 Cookie / 白名單。"""
import urllib.parse
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from marketing_system.api import server
from marketing_system.config import DOCS_DIR
from marketing_system.database import execute
from marketing_system.services.social_auth import _allowed_next

PRIMARY = ("google", "line", "telegram", "github", "discord", "microsoft")
EXPECTED_ENV = {
    "google": ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"),
    "line": ("LINE_LOGIN_CHANNEL_ID", "LINE_LOGIN_CHANNEL_SECRET"),
    "github": ("GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET"),
    "discord": ("DISCORD_CLIENT_ID", "DISCORD_CLIENT_SECRET"),
    "microsoft": ("MICROSOFT_CLIENT_ID", "MICROSOFT_CLIENT_SECRET"),
    "telegram": ("TELEGRAM_BOT_TOKEN", "TELEGRAM_BOT_USERNAME"),
}
EXPECTED_CALLBACK = {
    "google": "/api/auth/google/callback",
    "line": "/api/auth/line/callback",
    "telegram": "/api/auth/telegram/callback",
    "github": "/api/auth/github/callback",
    "discord": "/api/auth/discord/callback",
    "microsoft": "/api/auth/microsoft/callback",
}


def _dummy_request():
    return Request({"type": "http", "scheme": "http", "server": ("testserver", 80),
                    "path": "/", "headers": []})


@contextmanager
def _oauth_env(*providers):
    """以環境變數模擬已設定憑證（不寫入真實值），離開時還原。"""
    with pytest.MonkeyPatch.context() as mp:
        for provider in providers:
            for name in EXPECTED_ENV[provider]:
                mp.setenv(name, "fake-test-value-" + name.lower())
        yield


class TestProviderCatalogAlignment:
    def test_primary_set_and_excluded_platforms(self, client):
        d = client.get("/api/auth/providers").json()
        status = {s["provider"]: s for s in d["status"]}
        assert set(status) == set(PRIMARY) | {"email_password"}
        for p in status:
            assert status[p]["supported"] is True
            assert status[p]["free_status"] == "FREE"
        excluded = {e["provider"] for e in d["general_login_excluded"]}
        assert "instagram" in excluded and "facebook" in excluded
        for p in excluded:
            assert p not in status
            assert p not in {x["id"] for x in d["providers"]}

    def test_missing_env_names_and_callbacks_match(self, client):
        d = client.get("/api/auth/providers").json()
        status = {s["provider"]: s for s in d["status"]}
        for p in PRIMARY:
            assert status[p]["missing_credentials"] == list(EXPECTED_ENV[p])
            assert status[p]["callback_status"].endswith(EXPECTED_CALLBACK[p])
            assert status[p]["login_url"].endswith(server.PRIMARY_LOGIN_PATHS[p][0])
        cfg = client.get("/api/config").json()
        assert cfg["oauth_providers"]["github"]["callback"] == "/api/auth/github/callback"

    def test_configured_provider_callback_is_consistent_without_leaking_secrets(self, client):
        with _oauth_env("github", "google"):
            r = client.get("/api/auth/providers")
        d = r.json()
        status = {s["provider"]: s for s in d["status"]}
        by_id = {p["id"]: p for p in d["providers"]}
        for p in ("github", "google"):
            assert status[p]["configured"] is True
            assert status[p]["enabled"] is True
            assert status[p]["missing_credentials"] == []
            assert by_id[p]["callback_url"] == status[p]["callback_status"]
            assert by_id[p]["login_url"] == status[p]["login_url"]
        for secret in ("fake-test-value-github_client_id", "fake-test-value-github_client_secret",
                       "fake-test-value-google_client_secret"):
            assert secret not in r.text

    def test_recent_error_is_sanitized_generic_message(self, client):
        with _oauth_env("google"):
            server._record_oauth_error("google", "EXCHANGE_FAILED")
            r = client.get("/api/auth/providers")
        assert "fake-test-value-google_client_secret" not in r.text
        google = next(s for s in r.json()["status"] if s["provider"] == "google")
        assert google["last_error"] == "取得帳號資料失敗，請稍後再試"
        assert google["last_error_at"]


class TestCrossSiteFrontendAndGuards:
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

    def test_login_page_uses_status_and_omits_third_party_cookies(self):
        html = (DOCS_DIR / "login.html").read_text(encoding="utf-8")
        assert "method: 'POST', credentials: 'omit'" in html
        assert "Auth.providerData()" in html
        assert "(data.status || [])" in html
        for label in ("使用 Google 登入", "使用 LINE 登入", "使用 GitHub 登入",
                      "使用 Discord 登入", "使用 Microsoft 登入", "使用 Telegram 登入"):
            assert label in html
        assert "instagram" not in html.lower()
        assert "facebook" not in html.lower()

    def test_mirror_api_base_url_is_consistent(self):
        auth_js = (DOCS_DIR / "js" / "auth.js").read_text(encoding="utf-8")
        bridge_js = (DOCS_DIR / "js" / "site-bridge.js").read_text(encoding="utf-8")
        assert "window.SiteBridge.API" in auth_js
        assert "https://lewislunora.onrender.com" in auth_js
        assert "https://lewislunora.onrender.com" in bridge_js

    def test_csp_allows_telegram_login_widget(self, client):
        assert "https://telegram.org" in client.get("/api/health").headers.get(
            "content-security-policy", "")

    def test_next_whitelist_blocks_spoofed_hosts(self):
        for bad in (
            "https://lewislunora.github.io.evil.com/phish",
            "https://lewislunora.github.io@evil.com/phish",
            "https://lewislunora.onrender.com.evil.com/phish",
            "//evil.com/phish",
        ):
            assert server._safe_next(bad, _dummy_request()) == ""
            assert _allowed_next(bad) is False
        assert server._safe_next("https://lewislunora.github.io/lewislunora/", _dummy_request()) == \
            "https://lewislunora.github.io/lewislunora/"
        assert _allowed_next("/index.html") is True

    def test_oauth_callback_ignores_spoofed_next_cookie(self, client):
        with _oauth_env("google"):
            a = client.get("/api/auth/google/login?next=https://lewislunora.github.io.evil.com/x",
                           follow_redirects=False)
            state = urllib.parse.parse_qs(urllib.parse.urlparse(a.headers["location"]).query)["state"][0]
            with patch("marketing_system.api.server.exchange_and_profile", return_value={
                    "provider_id": "g-safe", "name": "Safe", "email": "", "avatar": ""}):
                cb = client.get(f"/api/auth/google/callback?code=x&state={state}", follow_redirects=False)
        assert "evil.com" not in cb.headers["location"]

    def test_https_render_uses_public_base_and_samesite_none_secure(self, monkeypatch):
        monkeypatch.setenv("BASE_URL", "https://lewislunora.onrender.com")
        https_client = TestClient(server.app, base_url="https://lewislunora.onrender.com")
        execute("INSERT INTO users (username, email, password_hash, salt, token) VALUES (?,?,?,?,?)",
                ["cookie@test.com", "cookie@test.com", "x", "s", "cookie-token"])
        r = https_client.get("/api/auth/set-cookie?token=cookie-token&next=/index.html",
                             follow_redirects=False)
        assert r.status_code in (302, 307)
        set_cookie = r.headers.get("set-cookie", "").lower()
        assert "samesite=none" in set_cookie and "secure" in set_cookie

        with _oauth_env("github"):
            a = https_client.get("/api/auth/github/login?next=/index.html", follow_redirects=False)
        q = urllib.parse.parse_qs(urllib.parse.urlparse(a.headers["location"]).query)
        assert q["redirect_uri"][0] == "https://lewislunora.onrender.com/api/auth/github/callback"
        assert "secure" in a.headers.get("set-cookie", "").lower()

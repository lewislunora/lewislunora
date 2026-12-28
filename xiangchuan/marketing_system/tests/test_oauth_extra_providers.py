"""免費 OAuth2：GitHub / Discord / Microsoft 路由與唯讀盤點狀態。"""
import os
import urllib.parse
from contextlib import contextmanager
from unittest.mock import patch

from marketing_system.config import DOCS_DIR
from marketing_system.database import fetch

PROVIDERS = {
    "github": {
        "env": ("GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET"),
        "authorize_host": "github.com/login/oauth/authorize",
        "profile": {"provider_id": "gh-100", "name": "GitHub 使用者",
                    "email": "gh@test.com", "avatar": ""},
    },
    "discord": {
        "env": ("DISCORD_CLIENT_ID", "DISCORD_CLIENT_SECRET"),
        "authorize_host": "discord.com/oauth2/authorize",
        "profile": {"provider_id": "dc-200", "name": "Discord 使用者",
                    "email": "dc@test.com", "avatar": ""},
    },
    "microsoft": {
        "env": ("MICROSOFT_CLIENT_ID", "MICROSOFT_CLIENT_SECRET"),
        "authorize_host": "login.microsoftonline.com/common/oauth2/v2.0/authorize",
        "profile": {"provider_id": "ms-300", "name": "MS 使用者",
                    "email": "ms@test.com", "avatar": ""},
    },
}


@contextmanager
def oauth_env(provider):
    a, b = PROVIDERS[provider]["env"]
    with patch.dict(os.environ, {a: "test-client-id", b: "test-client-secret"}):
        yield


def _state(resp):
    return urllib.parse.parse_qs(urllib.parse.urlparse(resp.headers["location"]).query)["state"][0]


class TestReadOnlyProviderStatus:
    def test_providers_status_inventory_is_read_only(self, client):
        d = client.get("/api/auth/providers").json()
        assert d["providers"] == []
        assert d["email_password"] is True
        status = {i["provider"]: i for i in d["status"]}
        required = {"provider", "official_name", "supported", "free_status", "enabled",
                    "configured", "callback_status", "test_status", "missing_credentials",
                    "usage_limit", "restrictions", "last_error"}
        for p in ("google", "line", "github", "discord", "microsoft", "telegram", "email_password"):
            assert p in status
            assert required <= set(status[p])
        for p in ("github", "discord", "microsoft"):
            assert status[p]["supported"] is True
            assert status[p]["free_status"] == "FREE"
            assert status[p]["enabled"] is False
            assert status[p]["callback_status"].endswith(f"/api/auth/{p}/callback")
            assert len(status[p]["missing_credentials"]) == 2
        text = client.get("/api/auth/providers").text
        for secret in ("test-client-secret", "access_token", "refresh_token"):
            assert secret not in text

    def test_config_returns_all_free_oauth2_flags(self, client):
        d = client.get("/api/config").json()
        for p in ("google", "line", "github", "discord", "microsoft"):
            assert d["oauth_providers"][p]["enabled"] is False
            assert d["oauth_providers"][p]["login"] == f"/api/auth/{p}/login"
            assert d["oauth_providers"][p]["callback"] == f"/api/auth/{p}/callback"
            assert len(d["oauth_providers"][p]["missing_env"]) == 2
        assert "test-client-secret" not in client.get("/api/config").text

    def test_status_reflects_configured_provider_without_leaking_value(self, client):
        with oauth_env("github"):
            d = client.get("/api/auth/providers").json()
        s = {i["provider"]: i for i in d["status"]}["github"]
        assert s["enabled"] is True
        assert s["configured"] is True
        assert s["test_status"] == "CREDENTIALS_CONFIGURED"
        assert s["missing_credentials"] == []
        assert "test-client-secret" not in client.get("/api/auth/providers").text


class TestOAuthRoutes:
    def test_missing_env_returns_503_for_all_new_routes(self, client):
        for p in ("github", "discord", "microsoft"):
            for suffix in ("/login", "/callback"):
                r = client.get(f"/api/auth/{p}{suffix}", follow_redirects=False)
                assert r.status_code == 503
                assert "尚未啟用" in r.json()["detail"]
                assert "Email 註冊或登入" in r.json()["detail"]

    def test_authorize_and_callback_flow_for_each_provider(self, client):
        for p, spec in PROVIDERS.items():
            with oauth_env(p):
                a = client.get(f"/api/auth/{p}/login?next=/index.html", follow_redirects=False)
                assert a.status_code in (302, 307)
                q = urllib.parse.parse_qs(urllib.parse.urlparse(a.headers["location"]).query)
                assert spec["authorize_host"] in a.headers["location"]
                assert q["redirect_uri"][0].endswith(f"/api/auth/{p}/callback")
                assert q["state"][0] == a.cookies["oauth_state"]
                with patch("marketing_system.api.server.exchange_and_profile", return_value=spec["profile"]) as ex:
                    cb = client.get(f"/api/auth/{p}/callback?code=code-{p}&state={q['state'][0]}",
                                    follow_redirects=False)
                assert cb.status_code in (302, 307), p
                assert "ok=1" in cb.headers["location"]
                assert cb.cookies.get("token")
                assert ex.call_args.kwargs["redirect_uri"].endswith(f"/api/auth/{p}/callback")
                assert client.get("/api/auth/me").json()["email"] == spec["profile"]["email"]
                assert len(fetch("SELECT * FROM user_identities WHERE provider=? AND provider_user_id=?",
                                 [p, spec["profile"]["provider_id"]])) == 1
            client.cookies.clear()

    def test_bad_state_rejected(self, client):
        with oauth_env("github"):
            client.get("/api/auth/github/login", follow_redirects=False)
            with patch("marketing_system.api.server.exchange_and_profile", return_value=PROVIDERS["github"]["profile"]):
                bad = client.get("/api/auth/github/callback?code=x&state=wrong", follow_redirects=False)
        assert bad.status_code == 400

    def test_explicit_link_for_new_providers(self, client):
        reg = client.post("/api/auth/register", json={"email": "link@test.com", "password": "pw123"}).json()
        client.cookies.set("token", reg["token"])
        with oauth_env("discord"):
            a = client.get("/api/auth/discord/link", follow_redirects=False)
            assert a.status_code in (302, 307)
            with patch("marketing_system.api.server.exchange_and_profile", return_value=PROVIDERS["discord"]["profile"]):
                cb = client.get(f"/api/auth/discord/callback?code=link&state={_state(a)}", follow_redirects=False)
        assert "linked=1" in cb.headers["location"]
        ids = client.get("/api/auth/identities").json()["identities"]
        assert any(i["provider"] == "discord" and i["provider_user_id"] == "dc-200" for i in ids)


class TestFrontend:
    def test_login_page_has_all_new_buttons(self):
        html = (DOCS_DIR / "login.html").read_text(encoding="utf-8")
        for label in ("使用 GitHub 登入", "使用 Discord 登入", "使用 Microsoft 登入"):
            assert label in html
        assert "PRIMARY_ORDER = ['google', 'line', 'github', 'discord', 'microsoft', 'telegram']" in html
        assert "data.status" in html
        assert "此登入方式尚未啟用，請改用 Email 註冊或登入" in html

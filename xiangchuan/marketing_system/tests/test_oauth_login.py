"""零成本多平台登入：Google / LINE OAuth2、統一 session、明確綁定、前端按鈕。"""
import urllib.parse
from contextlib import contextmanager
from unittest.mock import patch

from marketing_system.config import DOCS_DIR
from marketing_system.database import fetch, fetch_one


@contextmanager
def oauth_env(provider):
    """模擬 env / 金庫已設定 client id 與 secret（不寫真實金鑰）。"""
    env = {
        "google": ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"),
        "line": ("LINE_LOGIN_CHANNEL_ID", "LINE_LOGIN_CHANNEL_SECRET"),
    }[provider]
    with patch(f"marketing_system.services.social_auth.{env[0]}", "test-client-id"), \
         patch(f"marketing_system.services.social_auth.{env[1]}", "test-client-secret"):
        yield


def _state(resp):
    loc = resp.headers["location"]
    return urllib.parse.parse_qs(urllib.parse.urlparse(loc).query)["state"][0]


class TestConfigAndUnavailable:
    def test_config_exposes_google_and_line_flags_without_values(self, client):
        d = client.get("/api/config").json()
        assert d["google_login_enabled"] is False
        assert d["line_login_enabled"] is False
        assert "GOOGLE_CLIENT_ID" in d["oauth_providers"]["google"]["missing_env"]
        assert "LINE_LOGIN_CHANNEL_SECRET" in d["oauth_providers"]["line"]["missing_env"]
        assert d["oauth_providers"]["google"]["login"] == "/api/auth/google/login"
        assert d["oauth_providers"]["line"]["callback"] == "/api/auth/line/callback"
        assert "test-client-secret" not in client.get("/api/config").text

    def test_missing_env_returns_503_friendly_not_500(self, client):
        for route in ("/api/auth/google/login", "/api/auth/google/callback",
                      "/api/auth/line/login", "/api/auth/line/callback"):
            r = client.get(route, follow_redirects=False)
            assert r.status_code == 503
            assert "尚未啟用" in r.json()["detail"]
            assert "Email 註冊或登入" in r.json()["detail"]

    def test_config_uses_vault_hydrated_env(self, client, monkeypatch):
        monkeypatch.setenv("GOOGLE_CLIENT_ID", "from-vault-id")
        monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "from-vault-secret")
        d = client.get("/api/config").json()
        assert d["google_login_enabled"] is True
        assert d["google_client_id"] == "from-vault-id"
        assert d["oauth_providers"]["google"]["missing_env"] == []


class TestGoogleAndLineFlow:
    def test_google_login_and_callback_full_flow(self, client):
        with oauth_env("google"):
            a = client.get("/api/auth/google/login?next=/index.html", follow_redirects=False)
            assert a.status_code in (302, 307)
            q = urllib.parse.parse_qs(urllib.parse.urlparse(a.headers["location"]).query)
            assert "accounts.google.com" in a.headers["location"]
            assert q["redirect_uri"][0].endswith("/api/auth/google/callback")
            assert q["state"][0] == a.cookies["oauth_state"]

            profile = {"provider_id": "g-100", "name": "Google 使用者",
                       "email": "g@test.com", "avatar": ""}
            with patch("marketing_system.api.server.exchange_and_profile", return_value=profile) as ex:
                cb = client.get(f"/api/auth/google/callback?code=code1&state={q['state'][0]}",
                                follow_redirects=False)
        assert cb.status_code in (302, 307)
        assert "ok=1" in cb.headers["location"]
        assert cb.cookies.get("token")
        assert ex.call_args.kwargs["redirect_uri"].endswith("/api/auth/google/callback")

        me = client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json()["email"] == "g@test.com"
        assert len(fetch("SELECT * FROM user_identities WHERE provider='google' AND provider_user_id='g-100'")) == 1
        assert len(fetch("SELECT * FROM sessions WHERE token=?", [cb.cookies["token"]])) == 1

    def test_line_login_and_callback_full_flow(self, client):
        with oauth_env("line"):
            a = client.get("/api/auth/line/login?next=/index.html", follow_redirects=False)
            assert a.status_code in (302, 307)
            q = urllib.parse.parse_qs(urllib.parse.urlparse(a.headers["location"]).query)
            assert "access.line.me" in a.headers["location"]
            assert q["redirect_uri"][0].endswith("/api/auth/line/callback")

            profile = {"provider_id": "U123456", "name": "LINE 使用者", "email": "", "avatar": ""}
            with patch("marketing_system.api.server.exchange_and_profile", return_value=profile):
                cb = client.get(f"/api/auth/line/callback?code=linecode&state={q['state'][0]}",
                                follow_redirects=False)
        assert cb.status_code in (302, 307)
        assert cb.cookies.get("token")
        assert client.get("/api/auth/me").json()["name"] == "LINE 使用者"
        assert len(fetch("SELECT * FROM user_identities WHERE provider='line' AND provider_user_id='U123456'")) == 1

    def test_callback_rejects_bad_state_and_open_redirect(self, client):
        with oauth_env("google"):
            a = client.get("/api/auth/google/login", follow_redirects=False)
            assert a.status_code in (302, 307)
            with patch("marketing_system.api.server.exchange_and_profile", return_value={
                    "provider_id": "g-bad", "name": "Bad", "email": "", "avatar": ""}):
                bad = client.get("/api/auth/google/callback?code=x&state=wrong", follow_redirects=False)
            assert bad.status_code == 400

            a2 = client.get("/api/auth/google/login?next=https://evil.example/phish", follow_redirects=False)
            assert a2.status_code in (302, 307)
            state = _state(a2)
            with patch("marketing_system.api.server.exchange_and_profile", return_value={
                    "provider_id": "g-open", "name": "Open", "email": "", "avatar": ""}):
                cb = client.get(f"/api/auth/google/callback?code=x&state={state}", follow_redirects=False)
        assert "evil.example" not in cb.headers["location"]

    def test_exchange_failure_returns_friendly_502(self, client):
        with oauth_env("line"):
            a = client.get("/api/auth/line/login", follow_redirects=False)
            state = _state(a)
            with patch("marketing_system.api.server.exchange_and_profile", side_effect=RuntimeError("raw secret detail")):
                cb = client.get(f"/api/auth/line/callback?code=x&state={state}", follow_redirects=False)
        assert cb.status_code == 502
        assert "raw secret detail" not in cb.text
        assert "取得帳號資料失敗" in cb.json()["detail"]


class TestNoAutoMergeAndExplicitLink:
    def test_same_email_does_not_auto_merge(self, client):
        email = "same@test.com"
        reg = client.post("/api/auth/register", json={"email": email, "password": "pw123"})
        assert reg.status_code == 200
        email_token = reg.json()["token"]

        with oauth_env("google"):
            a = client.get("/api/auth/google/login", follow_redirects=False)
            state = _state(a)
            with patch("marketing_system.api.server.exchange_and_profile", return_value={
                    "provider_id": "g-same", "name": "同信箱 Google", "email": email, "avatar": ""}):
                cb = client.get(f"/api/auth/google/callback?code=x&state={state}", follow_redirects=False)
        assert "link_candidate=1" in cb.headers["location"]
        assert cb.cookies["token"] != email_token
        assert len(fetch("SELECT id FROM users WHERE email=?", [email])) == 2
        # 原 Email 帳號仍可用原密碼登入，沒有被覆蓋或合併
        login = client.post("/api/auth/login", json={"email": email, "password": "pw123"})
        assert login.status_code == 200
        assert login.json()["token"] == email_token

    def test_two_oauth_providers_same_email_stay_separate(self, client):
        with oauth_env("google"):
            a1 = client.get("/api/auth/google/login", follow_redirects=False)
            with patch("marketing_system.api.server.exchange_and_profile", return_value={
                    "provider_id": "g-dup", "name": "G", "email": "cross@test.com", "avatar": ""}):
                c1 = client.get(f"/api/auth/google/callback?code=1&state={_state(a1)}", follow_redirects=False)
        client.cookies.clear()

        with oauth_env("line"):
            a2 = client.get("/api/auth/line/login", follow_redirects=False)
            with patch("marketing_system.api.server.exchange_and_profile", return_value={
                    "provider_id": "l-dup", "name": "L", "email": "cross@test.com", "avatar": ""}):
                c2 = client.get(f"/api/auth/line/callback?code=2&state={_state(a2)}", follow_redirects=False)
        assert c1.cookies["token"] != c2.cookies["token"]
        assert len(fetch("SELECT id FROM users WHERE email='cross@test.com'")) == 2

    def test_explicit_link_binds_identity_to_logged_in_user(self, client):
        reg = client.post("/api/auth/register", json={"email": "owner@test.com", "password": "pw123"}).json()
        client.cookies.set("token", reg["token"])

        with oauth_env("google"):
            a = client.get("/api/auth/google/link", follow_redirects=False)
            assert a.status_code in (302, 307)
            assert a.cookies.get("oauth_link") == "1"
            with patch("marketing_system.api.server.exchange_and_profile", return_value={
                    "provider_id": "g-linked", "name": "Owner Google",
                    "email": "owner@test.com", "avatar": ""}):
                cb = client.get(f"/api/auth/google/callback?code=link&state={_state(a)}", follow_redirects=False)
        assert "linked=1" in cb.headers["location"]
        assert cb.cookies.get("oauth_link") is None

        ids = client.get("/api/auth/identities").json()["identities"]
        assert any(i["provider"] == "google" and i["provider_user_id"] == "g-linked" for i in ids)
        row = fetch_one("SELECT user_id FROM user_identities WHERE provider='google' AND provider_user_id='g-linked'")
        owner = fetch_one("SELECT id FROM users WHERE email='owner@test.com'")
        assert row["user_id"] == owner["id"]

    def test_link_requires_login_and_rejects_taken_identity(self, client):
        assert client.get("/api/auth/google/link", follow_redirects=False).status_code == 401

        with oauth_env("google"):
            a = client.get("/api/auth/google/login", follow_redirects=False)
            with patch("marketing_system.api.server.exchange_and_profile", return_value={
                    "provider_id": "g-taken", "name": "G", "email": "", "avatar": ""}):
                client.get(f"/api/auth/google/callback?code=1&state={_state(a)}", follow_redirects=False)
        first_token = client.cookies["token"]
        client.cookies.clear()

        reg = client.post("/api/auth/register", json={"email": "second@test.com", "password": "pw123"}).json()
        client.cookies.set("token", reg["token"])
        with oauth_env("google"):
            a2 = client.get("/api/auth/google/link", follow_redirects=False)
            with patch("marketing_system.api.server.exchange_and_profile", return_value={
                    "provider_id": "g-taken", "name": "G", "email": "", "avatar": ""}):
                cb = client.get(f"/api/auth/google/callback?code=2&state={_state(a2)}", follow_redirects=False)
        assert cb.status_code == 409
        assert first_token != reg["token"]


class TestFrontend:
    def test_login_page_has_google_line_telegram_buttons_and_offline_hint(self):
        html = (DOCS_DIR / "login.html").read_text(encoding="utf-8")
        assert "使用 Google 登入" in html
        assert "使用 LINE 登入" in html
        assert "使用 Telegram 登入" in html
        assert "/api/config" in html
        assert "此登入方式尚未啟用，請改用 Email 註冊或登入" in html
        assert "'/api/auth/' + provider + '/login'" in html
        # PR #24 的 Email 註冊錯誤處理仍保留
        assert "/api/auth/register" in html
        assert "409" in html

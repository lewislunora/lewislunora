"""Google 登入入口與一次性管理員開通（ADMIN_BOOTSTRAP_TOKEN）。"""
from marketing_system.config import DOCS_DIR
from marketing_system.database import execute, fetch_one


def _make_user(email="owner@example.com", token="owner-token", admin=0):
    execute(
        "INSERT OR REPLACE INTO users "
        "(username, email, password_hash, salt, token, is_admin, is_active) "
        "VALUES (?, ?, ?, ?, ?, ?, 1)",
        ["owner", email, "x", "s", token, admin],
    )
    return token


def test_providers_endpoint_shape(client):
    d = client.get("/api/auth/providers").json()
    assert "providers" in d
    for p in d["providers"]:
        assert {"id", "name", "authorize_url"} <= set(p)
        assert p["authorize_url"].startswith("http")


def test_bootstrap_disabled_without_env(client, monkeypatch):
    monkeypatch.delenv("ADMIN_BOOTSTRAP_TOKEN", raising=False)
    r = client.post("/api/admin/bootstrap", json={"email": "a@b.com", "token": "x"})
    assert r.status_code == 404


def test_bootstrap_requires_correct_token(client, monkeypatch):
    from marketing_system.api import server

    monkeypatch.setenv("ADMIN_BOOTSTRAP_TOKEN", "s3cret-token")
    server._bootstrap_fails.clear()
    _make_user()

    bad = client.post("/api/admin/bootstrap", json={"email": "owner@example.com", "token": "nope"})
    assert bad.status_code == 403

    ok = client.post("/api/admin/bootstrap", json={"email": "owner@example.com", "token": "s3cret-token"})
    assert ok.status_code == 200
    assert ok.json()["is_admin"] is True
    assert fetch_one("SELECT is_admin FROM users WHERE email=?", ["owner@example.com"])["is_admin"] == 1

    again = client.post("/api/admin/bootstrap", json={"email": "owner@example.com", "token": "s3cret-token"})
    assert again.json()["already"] is True


def test_bootstrap_never_creates_users(client, monkeypatch):
    from marketing_system.api import server

    monkeypatch.setenv("ADMIN_BOOTSTRAP_TOKEN", "s3cret-token")
    server._bootstrap_fails.clear()
    r = client.post("/api/admin/bootstrap", json={"email": "ghost@example.com", "token": "s3cret-token"})
    assert r.status_code == 404
    assert fetch_one("SELECT id FROM users WHERE email=?", ["ghost@example.com"]) is None


def test_bootstrap_rate_limited(client, monkeypatch):
    from marketing_system.api import server

    monkeypatch.setenv("ADMIN_BOOTSTRAP_TOKEN", "s3cret-token")
    server._bootstrap_fails.clear()
    for _ in range(10):
        r = client.post("/api/admin/bootstrap", json={"email": "x@y.z", "token": "bad"})
        assert r.status_code == 403
    assert client.post("/api/admin/bootstrap", json={"email": "x@y.z", "token": "bad"}).status_code == 429


def test_bootstrap_secret_never_exposed(client, monkeypatch):
    monkeypatch.setenv("ADMIN_BOOTSTRAP_TOKEN", "s3cret-token")
    assert "s3cret-token" not in client.get("/api/config").text
    assert "s3cret-token" not in client.get("/api/status").text


def test_master_page_offers_google_login_and_bootstrap():
    html = (DOCS_DIR / "admin" / "master.html").read_text(encoding="utf-8")
    assert "btnGoogle" in html
    assert "/api/auth/providers" in html
    assert "/api/admin/bootstrap" in html
    assert "ADMIN_BOOTSTRAP_TOKEN" in html  # 只出現變數名稱，值從不寫進頁面
    assert "GOOGLE_CLIENT_SECRET" in html  # 未設定時的提示文字


def test_master_treats_anonymous_check_as_login():
    """`/api/admin/check` 對未登入訪客回 {admin:false} 且沒有 user 欄位，
    不能因此顯示「你已登入」或開通表單。"""
    html = (DOCS_DIR / "admin" / "master.html").read_text(encoding="utf-8")
    assert "d.user && (d.user.email" in html
    assert "showLogin()" in html
    assert "showNotAdmin(d.user)" in html


def test_google_login_doc_is_present_and_accurate():
    doc = (DOCS_DIR / "GOOGLE-LOGIN.md").read_text(encoding="utf-8")
    assert "https://lewislunora.onrender.com/api/auth/oauth/google/callback" in doc
    for var in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "ADMIN_BOOTSTRAP_TOKEN"):
        assert var in doc
    # 文件不得含真實憑證
    assert "apps.googleusercontent.com" in doc  # 只描述格式
    assert "GOCSPX-" not in doc
    # 控制總後台要連到這份文件
    master = (DOCS_DIR / "admin" / "master.html").read_text(encoding="utf-8")
    assert "../GOOGLE-LOGIN.md" in master


def test_google_setup_help_is_clickable(client):
    """未設定時按鈕要能點：開設定說明，而不是灰掉沒反應。"""
    master = (DOCS_DIR / "admin" / "master.html").read_text(encoding="utf-8")
    assert "gsetup" in master
    assert "google-setup.html" in master
    assert "GOOGLE 登入尚未設定".lower() not in master  # 不再用純文字死路
    assert "https://lewislunora.onrender.com/api/auth/oauth/google/callback" in master

    setup = (DOCS_DIR / "admin" / "google-setup.html").read_text(encoding="utf-8")
    assert "noindex" in setup
    assert "redirect_uri_mismatch" in setup
    assert "ADMIN_BOOTSTRAP_TOKEN" in setup
    # 說明頁要真的能開（不放 .md，瀏覽器不會直接顯示）
    assert client.get("/admin/google-setup.html").status_code == 200

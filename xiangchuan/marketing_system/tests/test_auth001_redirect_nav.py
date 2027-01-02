"""AUTH-001: login/register next redirect safety and home-nav presence."""
from pathlib import Path
from types import SimpleNamespace

from marketing_system.api.server import _safe_next
from marketing_system.config import DOCS_DIR


def req(base="https://lewislunora.onrender.com/"):
    return SimpleNamespace(base_url=base)


def test_safe_next_allows_same_origin_full_url():
    r = req()
    url = "https://lewislunora.onrender.com/pricing.html#activate?from=login"
    assert _safe_next(url, r) == url


def test_safe_next_allows_github_pages_origin():
    r = req("https://lewislunora.onrender.com/")
    url = "https://lewislunora.github.io/lewislunora/pricing.html?x=1"
    assert _safe_next(url, r) == url


def test_safe_next_allows_relative_paths():
    r = req()
    assert _safe_next("/pricing.html#activate", r) == "/pricing.html#activate"
    assert _safe_next("pricing.html?next=1", r) == "pricing.html?next=1"
    assert _safe_next("?ok=1", r) == "?ok=1"


def test_safe_next_blocks_external_or_malformed_urls():
    r = req()
    bad = [
        "https://evil.example/phish",
        "//evil.example/phish",
        "javascript:alert(1)",
        "https://lewislunora.onrender.com.evil.com/x",
        "https://github.io.evil.com/lewislunora/x",
        "\\\\evil.com\\x",
        "http://evil.example",
    ]
    for value in bad:
        assert _safe_next(value, r) == "", value


def test_login_and_register_pages_have_home_link_and_safe_next_logic():
    login = (DOCS_DIR / "login.html").read_text(encoding="utf-8")
    register = (DOCS_DIR / "register.html").read_text(encoding="utf-8")
    for html in (login, register):
        assert 'data-home-link' in html
        assert '回首頁' in html
    assert "Auth.safeNext" in login
    assert "safeNext" in register
    assert "無法連線登入服務" in login
    assert "無法連線登入服務" in register
    # register should not hardcode only render API without fallback logic
    assert "Auth.API_ORIGIN" in register


def test_subpages_have_home_link():
    missing = []
    for p in sorted(list(DOCS_DIR.glob("*.html")) + list(DOCS_DIR.glob("*/*.html"))):
        if p.name == "index.html" and p.parent == DOCS_DIR:
            continue
        text = p.read_text(encoding="utf-8", errors="ignore")
        has = ("回首頁" in text) or ("返回首頁" in text) or ("回到首頁" in text) or ("data-home-link" in text)
        if not has:
            missing.append(str(p.relative_to(DOCS_DIR)))
    assert missing == []

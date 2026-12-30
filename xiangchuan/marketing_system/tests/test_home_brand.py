"""Homepage Creative Gradient AI redesign: structure, copy, contrast and integration hooks."""
import json
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
DOCS = REPO_ROOT / "docs"
INDEX = DOCS / "index.html"
SITE_CONFIG = DOCS / "data" / "site-config.json"
PRICING = DOCS / "pricing.html"


@pytest.fixture(scope="module")
def html():
    return INDEX.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def config():
    return json.loads(SITE_CONFIG.read_text(encoding="utf-8"))


def test_brand_hero_copy_and_dual_cta(html, config):
    assert "Creative Gradient AI" in html
    assert '<span data-oc="hero_line1">讓 AI 成為你的</span><span class="grad" data-oc="hero_line2">工作夥伴。</span>' in html
    assert "從智慧客服到企業自動化" in html and "幫你把工作做得更快、更好" in html
    assert config["hero_line1"] == "讓 AI 成為你的"
    assert config["hero_line2"] == "工作夥伴。"
    assert "從智慧客服到企業自動化" in config["hero_desc"]
    assert "员工下班" not in html and "員工下班" not in html

    hero = html.split('<section class="hero"', 1)[1].split("</section>", 1)[0]
    assert hero.count('class="btn ') == 2
    assert ">立即免費體驗 AI</a>" in hero
    assert ">探索企業 AI 方案</a>" in hero
    assert 'href="#demo"' in hero and 'href="#enterprise"' in hero


def test_section_order_and_required_blocks(html):
    order = [
        "<nav>",
        '<section class="hero"',
        'id="services"',
        'id="enterprise"',
        'id="personal"',
        'id="contact"',
        'id="plans"',
        'id="faq"',
        "<footer>",
    ]
    positions = [html.index(marker) for marker in order]
    assert positions == sorted(positions)

    services = html.split('id="services"', 1)[1].split('id="enterprise"', 1)[0]
    for label in ["智慧客服", "工作自動化", "知識助理", "個人 AI 工具"]:
        assert label in services
    assert services.count('class="glass-card feature-card') == 4

    enterprise = html.split('id="enterprise"', 1)[1].split('id="personal"', 1)[0]
    for label in ["中小企業", "電商", "工作室"]:
        assert label in enterprise

    footer = html.split("<footer>", 1)[1]
    for label in ["Telegram", "服務條款", "隱私權政策"]:
        assert label in footer


@pytest.mark.parametrize(
    "selector",
    [
        "data-oc=\"announcement\"",
        "data-oc=\"hero_line1\"",
        "data-oc=\"hero_line2\"",
        "data-oc-html=\"hero_desc\"",
        "data-oc=\"footer_copy\"",
        'id="gsi-user-area"',
        'id="demo"',
        'id="demoForm"',
        'id="demoInput"',
        'id="demoBody"',
        'id="contactForm"',
        'id="contactBtn"',
        'id="contactResult"',
        'id="chatBubble"',
        'id="chatPanel"',
        'id="gsi-user-area"',
        'id="visitCounter"',
        'id="ticker"',
        'id="tickerTrack"',
        'id="heroLive"',
        'id="homeFeed"',
        'id="miniGame"',
        'id="playCarousel"',
    ],
)
def test_existing_hooks_preserved(html, selector):
    assert selector in html


def test_api_base_url_rules_preserved(html):
    """GitHub Pages must call Render; Render keeps relative /api/... calls."""
    assert html.count("location.hostname.includes('github.io')?'https://lewislunora.onrender.com':''") >= 5
    assert html.count("location.hostname.includes('github.io')\n    ? 'https://lewislunora.onrender.com' : ''") == 1
    assert not re.search(r"fetch\(['\"]/api/", html)
    for endpoint in ["/api/kb/query", "/api/contact", "/api/feed", "/api/analytics/summary", "/api/status", "/api/novels", "/api/seo-articles"]:
        assert endpoint in html


def test_pricing_only_confirmed_plans_and_payment_notice(html):
    plans = html.split('id="plans"', 1)[1].split('id="faq"', 1)[0]
    for price in ["NT$0", "NT$890", "NT$5,990", "NT$30,000", "NT$60,000", "NT$120,000"]:
        assert price in plans
    assert "付款尚未启用" not in html
    assert "尚未啟用" in plans
    assert "線上付款尚未啟用" in plans
    pricing_html = PRICING.read_text(encoding="utf-8")
    for price in re.findall(r"NT\$[\d,]+", plans):
        assert price in pricing_html, f"{price} is not a confirmed price in pricing.html"


def test_light_theme_contrast_and_no_text_blocking_glow(html):
    style = html.split("<style>", 1)[1].split("</style>", 1)[0]
    assert "#0f2238" in style and "#314864" in style and "#455d79" in style
    assert "linear-gradient(180deg,#f0f8fd" in style
    # All body text uses explicit high-contrast palette variables, not translucent white.
    assert not re.search(r"color:rgba\(255,255,255,\.[0-9]", style)
    assert "backdrop-filter:blur(18px)" in style
    assert "overflow-x:hidden" in style
    # Core glows stay behind content and never sit above text.
    assert "body::before" in style and "z-index:0;pointer-events:none" in style
    assert ".hero,.section,footer,nav{position:relative;z-index:1}" in style


def test_all_local_links_exist(html):
    hrefs = re.findall(r'href="([^"]+)"', html)
    for href in hrefs:
        if href.startswith(("#", "http", "mailto:", "/feed.xml", "/thoughts/")):
            continue
        target = DOCS / href.rstrip("/")
        if not target.suffix:
            target = target / "index.html"
        assert target.exists(), f"Broken local link in docs/index.html: {href}"


def test_no_duplicate_ids(html):
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert len(ids) == len(set(ids))

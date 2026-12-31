"""TASK-002-R1 regression: brand consistency + no hardcoded LINE placeholder."""
import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
DOCS = REPO_ROOT / "docs"
INDEX = DOCS / "index.html"
PRODUCT = DOCS / "product" / "index.html"
SITE_CONFIG = DOCS / "data" / "site-config.json"


def _webpage_jsonld(html: str) -> dict:
    # extract the JSON-LD block containing WebPage
    for m in re.finditer(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', html, re.S):
        block = m.group(1)
        if '"@type": "WebPage"' in block or '"@type":"WebPage"' in block:
            return json.loads(block)
    raise AssertionError("WebPage JSON-LD not found")


def test_home_webpage_jsonld_name_is_primary_brand():
    html = INDEX.read_text(encoding="utf-8")
    data = _webpage_jsonld(html)
    graph = data.get("@graph", [])
    webpages = [n for n in graph if n.get("@type") == "WebPage"]
    assert webpages, "No WebPage node"
    name = webpages[0]["name"]
    assert name.startswith("Lewis Lunora")
    assert "翔川 Neo｜AI 自動化幫一人公司每天省 4 小時" not in name


def test_product_webpage_jsonld_name_is_primary_brand():
    html = PRODUCT.read_text(encoding="utf-8")
    data = _webpage_jsonld(html)
    graph = data.get("@graph", [])
    webpages = [n for n in graph if n.get("@type") == "WebPage"]
    assert webpages, "No WebPage node"
    name = webpages[0]["name"]
    assert name.startswith("Lewis Lunora")


def test_product_page_has_no_hardcoded_line_oa_placeholder():
    html = PRODUCT.read_text(encoding="utf-8")
    assert "@YOUR_LINE_OA_ID" not in html
    # must read config (relative path from /product/ page)
    assert "../data/site-config.json" in html
    assert "contact_line_url" in html


def _line_tag(html: str, element_id: str) -> str:
    m = re.search(r'<[^>]*id="' + re.escape(element_id) + r'"[^>]*>.*?</(?:a|span)>', html, re.S)
    assert m, f"{element_id} element missing"
    return m.group(0)


def test_product_line_placeholder_is_safe_when_unset():
    html = PRODUCT.read_text(encoding="utf-8")
    tag = _line_tag(html, "productLineLink")
    assert "https://line.me/R/ti/p/@" not in tag
    assert "@YOUR_LINE_OA_ID" not in tag
    assert tag.lstrip().startswith("<span")
    assert 'data-line-placeholder="true"' in tag
    assert "待設定" in tag


def test_home_line_placeholder_is_safe_when_unset():
    html = INDEX.read_text(encoding="utf-8")
    assert "@YOUR_LINE_OA_ID" not in html
    tag = _line_tag(html, "lineContactLink")
    assert "https://line.me/R/ti/p/@" not in tag
    assert "@YOUR_LINE_OA_ID" not in tag
    assert tag.lstrip().startswith("<span")
    assert 'data-line-placeholder="true"' in tag
    assert "待設定" in tag


def test_site_config_has_line_booking_keys():
    cfg = json.loads(SITE_CONFIG.read_text(encoding="utf-8"))
    assert "contact_line_url" in cfg
    assert "booking_url" in cfg
    # empty by default (manager fills in)
    assert cfg["contact_line_url"] == ""
    assert cfg["booking_url"] == ""

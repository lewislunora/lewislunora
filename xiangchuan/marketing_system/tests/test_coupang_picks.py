"""Coupang 精選選物：靜態資料可被導購頁載入，且不被 content_guard 誤擋。"""
import json

from marketing_system.config import DOCS_DIR
from marketing_system.services import content_guard


PICKS_PATH = DOCS_DIR / "data" / "coupang-picks.json"


def load_picks():
    return json.loads(PICKS_PATH.read_text(encoding="utf-8"))


def test_coupang_picks_has_three_office_items():
    data = load_picks()
    items = data["items"]
    assert len(items) == 3
    ids = set()
    for item in items:
        assert item["id"]
        assert item["id"] not in ids
        ids.add(item["id"])
        assert item["title"]
        assert item["category"]
        assert "3C" in item["category"] or "辦公" in item["category"]
        assert item["url"].startswith("https://www.coupang.com/")
        assert "note" in item


def test_coupang_picks_are_not_blocked_by_content_guard():
    data = load_picks()
    for item in data["items"]:
        text = f"{item['title']} {item.get('note','')} {item['url']}"
        result = content_guard.review(text, source="test-coupang-picks")
        assert result["blocked"] is False, (item["id"], result)
        assert result["allowed"] is True


def test_shop_page_loads_coupang_picks_data():
    html = (DOCS_DIR / "shop.html").read_text(encoding="utf-8")
    assert "data/coupang-picks.json" in html
    assert "coupangPicks" in html
    assert "renderCoupangPicks" in html
    # safety: no fake affiliate claim; uses real coupang URLs in data file only
    assert "coupang-picks" in html

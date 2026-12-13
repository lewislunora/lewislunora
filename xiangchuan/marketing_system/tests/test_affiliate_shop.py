"""分潤選物：平台目錄、追蹤轉址、報表與權限。"""
import json

from marketing_system.database import execute, fetch_one

SHOP_KEY = "affiliate_shop"


def _save_shop(value: dict):
    execute(
        "INSERT INTO site_settings(key, value, updated_at) VALUES(?, ?, datetime('now')) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        [SHOP_KEY, json.dumps(value, ensure_ascii=False)],
    )


def test_shop_lists_catalog_and_hides_unconfigured_links(client):
    r = client.get("/api/affiliate/shop")
    assert r.status_code == 200
    data = r.json()
    assert data["programs"], "目錄不該是空的"
    assert data["partnered_count"] == 0
    for p in data["programs"]:
        assert p["partnered"] is False
        assert p["href"].startswith("https://"), "未合作時應連到官方首頁"
        assert "_FILL_" not in p["href"]


def test_shop_marks_configured_program_as_partnered(client):
    _save_shop({
        "programs": {
            "shopee_tw": {
                "link": "https://shopee.tw/?af=abc123",
                "enabled": True,
                "note": "實測最常用",
            }
        },
        "featured": [{
            "program": "shopee_tw",
            "title": "除濕機",
            "url": "https://shopee.tw/product/1",
            "price": "NT$2,990",
            "enabled": True,
        }],
    })
    data = client.get("/api/affiliate/shop").json()
    shopee = next(p for p in data["programs"] if p["id"] == "shopee_tw")
    assert shopee["partnered"] is True
    assert shopee["href"] == "/go/shopee_tw"
    assert shopee["note"] == "實測最常用"
    assert data["partnered_count"] == 1
    assert data["featured"][0]["title"] == "除濕機"


def test_featured_hidden_when_program_not_configured(client):
    _save_shop({
        "programs": {},
        "featured": [{
            "program": "amazon_us",
            "title": "不該出現的商品",
            "url": "https://www.amazon.com/dp/XYZ",
            "enabled": True,
        }],
    })
    data = client.get("/api/affiliate/shop").json()
    assert data["featured"] == []


def test_go_redirects_and_records_click(client):
    _save_shop({"programs": {"amazon_us": {
        "link": "https://www.amazon.com/?tag=lewis-20", "enabled": True,
    }}})
    r = client.get(
        "/go/amazon_us?c=shop-card",
        headers={"referer": "https://lewislunora.onrender.com/shop.html"},
        follow_redirects=False,
    )
    assert r.status_code == 302
    assert r.headers["location"] == "https://www.amazon.com/?tag=lewis-20"
    row = fetch_one(
        "SELECT program, campaign, page FROM affiliate_clicks WHERE program='amazon_us'"
    )
    assert row["campaign"] == "shop-card"
    assert row["page"] == "/shop.html"


def test_go_rejects_unknown_program(client):
    r = client.get("/go/no_such_program", follow_redirects=False)
    assert r.status_code == 404


def test_go_falls_back_to_homepage_when_not_configured(client):
    _save_shop({"programs": {"etsy": {"link": "", "enabled": True}}})
    r = client.get("/go/etsy", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"] == "https://www.etsy.com/"
    assert fetch_one(
        "SELECT id FROM affiliate_clicks WHERE program='etsy'"
    ) is None, "沒有聯盟連結時不該記成可收款點擊"


def test_go_rejects_non_http_link(client):
    _save_shop({"programs": {"temu": {
        "link": "javascript:alert(1)", "enabled": True,
    }}})
    r = client.get("/go/temu", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"] == "https://www.temu.com/"


def test_stats_requires_admin(client, admin_client):
    assert client.get("/api/affiliate/stats").status_code in (401, 403)


def test_stats_reports_clicks_for_admin(client, admin_client):
    _save_shop({"programs": {"rakuten_tw": {
        "link": "https://www.rakuten.com.tw/?ref=x", "enabled": True,
    }}})
    client.get("/go/rakuten_tw?c=weekly", follow_redirects=False)
    data = admin_client.get("/api/affiliate/stats?days=30").json()
    assert data["total_clicks"] >= 1
    item = next(r for r in data["programs"] if r["program"] == "rakuten_tw")
    assert item["clicks"] >= 1
    assert any(c["campaign"] == "weekly" for c in data["campaigns"])

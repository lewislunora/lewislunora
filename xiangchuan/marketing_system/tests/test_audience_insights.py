"""受眾洞察：UTM、興趣調查、平台指標與總覽報表。"""
import pytest

from marketing_system import config as cfg
from marketing_system.database import _dump_to_json, execute, fetch, fetch_one, init_db
from marketing_system.services import analytics, platform_insights as insights


@pytest.fixture(autouse=True)
def _no_geo(monkeypatch):
    monkeypatch.setattr(analytics, "_geo_lookup", lambda ip: {"country": "", "city": ""})


def _seed_page_view(page="/shop.html", ip="1.2.3.4", utm=None):
    analytics.track(page, referrer="https://www.threads.com/@x", user_agent="pytest", ip=ip, utm=utm)


def test_track_parses_utm_from_payload_and_query():
    _seed_page_view(page="/pricing.html?utm_source=threads&utm_medium=social&utm_campaign=launch")
    row = fetch_one("SELECT utm_source, utm_medium, utm_campaign FROM page_views ORDER BY id DESC")
    assert row == {"utm_source": "threads", "utm_medium": "social", "utm_campaign": "launch"}

    analytics.track("/shop.html", user_agent="pytest", ip="9.9.9.9",
                    utm={"source": "instagram", "medium": "bio", "campaign": "shop"})
    row2 = fetch_one("SELECT utm_source, utm_medium, utm_campaign FROM page_views ORDER BY id DESC")
    assert row2 == {"utm_source": "instagram", "utm_medium": "bio", "utm_campaign": "shop"}


def test_analytics_endpoint_accepts_utm(client):
    r = client.post("/api/analytics/track", json={
        "page": "/links?utm_source=x&utm_medium=social",
        "ref": "",
        "utm": {"source": "x", "medium": "social", "campaign": "bio"},
    })
    assert r.status_code == 200
    # track_async 是背景執行緒，輪詢等它寫入
    for _ in range(50):
        if fetch_one("SELECT id FROM page_views WHERE utm_source='x'"):
            break
    assert fetch_one("SELECT utm_source, utm_medium, utm_campaign FROM page_views WHERE utm_source='x'")


def test_survey_requires_topic_and_is_summarized(client, admin_client):
    assert client.post("/api/survey", json={"topics": []}).status_code == 400
    assert client.post("/api/survey", json={"topics": ["not-a-topic"]}).status_code == 400

    r = client.post("/api/survey", json={
        "topics": ["ai-automation", "ecommerce", "ai-automation"],
        "intent": "buy",
        "interest": "想看自動化導入",
        "source": "threads",
        "page": "/links",
    })
    assert r.status_code == 200
    assert r.json()["topics"] == ["ai-automation", "ecommerce"]

    # 公開端點不能看摘要
    assert client.get("/api/insights/survey").status_code == 401
    summary = admin_client.get("/api/insights/survey?days=30").json()
    assert summary["total"] == 1
    assert summary["topics"][0] == {"key": "ai-automation", "label": "AI 自動化 / 工作效率", "count": 1}
    assert summary["intents"][0]["key"] == "buy"
    assert summary["sources"][0]["key"] == "threads"


def test_survey_rate_limit(client):
    payload = {"topics": ["tools"]}
    for _ in range(10):
        assert client.post("/api/survey", json=payload).status_code == 200
    assert client.post("/api/survey", json=payload).status_code == 429


def test_manual_metric_admin_only(client, admin_client):
    body = {"platform": "instagram", "followers": 120, "reach": 900, "engagement": 45, "clicks": 3}
    assert client.post("/api/insights/manual", json=body).status_code == 401

    r = admin_client.post("/api/insights/manual", json=body)
    assert r.status_code == 200
    row = fetch_one("SELECT followers, reach, engagement, clicks, source FROM platform_metrics_daily")
    assert row == {"followers": 120, "reach": 900, "engagement": 45, "clicks": 3, "source": "manual"}

    # 同日同平台再寫一次是 upsert，不是新增
    admin_client.post("/api/insights/manual", json={**body, "followers": 150})
    assert len(fetch("SELECT id FROM platform_metrics_daily")) == 1
    assert fetch_one("SELECT followers FROM platform_metrics_daily")["followers"] == 150


def test_platform_account_upsert_and_delete(admin_client):
    r = admin_client.post("/api/insights/platforms", json={
        "platform": "threads", "handle": "@lewislunora", "label": "Threads 主帳號",
    })
    assert r.status_code == 200
    assert admin_client.post("/api/insights/platforms", json={"platform": "bad id!"}).status_code == 400

    platforms = admin_client.get("/api/insights/platforms").json()["platforms"]
    threads = next(p for p in platforms if p["id"] == "threads")
    assert threads["account"]["handle"] == "@lewislunora"

    account_id = threads["account"]["id"]
    assert admin_client.delete(f"/api/insights/platforms/{account_id}").status_code == 200
    assert admin_client.delete(f"/api/insights/platforms/{account_id}").status_code == 404


def test_audience_overview_aggregates_sources_and_funnel(client, admin_client):
    _seed_page_view("/shop.html?utm_source=threads", ip="1.1.1.1")
    _seed_page_view("/shop.html?utm_source=threads", ip="1.1.1.2")
    _seed_page_view("/pricing.html", ip="2.2.2.2")
    execute("INSERT INTO affiliate_clicks (program, campaign, page, ip) VALUES ('shopee_tw', 'launch', '/shop.html', '1.1.1.1')")
    execute("INSERT INTO affiliate_clicks (program, campaign, page, ip) VALUES ('shopee_tw', 'launch', '/shop.html', '1.1.1.2')")
    client.post("/api/survey", json={"topics": ["ecommerce"], "source": "threads"})
    admin_client.post("/api/insights/manual", json={"platform": "telegram", "followers": 9})

    assert client.get("/api/insights/audience").status_code == 401
    data = admin_client.get("/api/insights/audience?days=30").json()
    assert data["site"]["pv"] == 3
    assert data["site"]["visitors"] == 3
    assert data["funnel"] == {"page_views": 3, "affiliate_clicks": 2, "survey_responses": 1}
    assert data["affiliate"]["programs"][0]["program"] == "shopee_tw"
    assert data["affiliate"]["campaigns"][0]["campaign"] == "launch"
    sources = {s["source"]: s for s in data["sources"]}
    assert sources["threads"]["pv"] == 2
    assert sources["(direct)"]["pv"] == 1
    assert data["referrers"][0]["domain"] == "threads.com"
    assert any(p["id"] == "telegram" and p["latest"]["followers"] == 9 for p in data["platforms"])


def test_refresh_without_keys_skips_cleanly(admin_client, monkeypatch):
    for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHANNEL_ID", "YOUTUBE_API_KEY",
                "YOUTUBE_CHANNEL_ID", "LINE_CHANNEL_ACCESS_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    r = admin_client.post("/api/insights/refresh")
    assert r.status_code == 200
    d = r.json()
    assert set(d["skipped"]) == {"telegram", "youtube", "line"}
    assert d["failed"] == []


def test_links_page_and_sitemap(client):
    r = client.get("/links")
    assert r.status_code == 200
    assert "所有入口" in r.text
    assert "utm_source" in r.text
    assert "https://lewislunora.onrender.com/links.html" in client.get("/sitemap.xml").text


def test_site_snapshot_backfills_daily_and_upserts():
    execute("INSERT INTO page_views (page, ip, visited_at) VALUES ('/', 'a', datetime('now','-2 day'))")
    execute("INSERT INTO page_views (page, ip, visited_at) VALUES ('/', 'b', datetime('now','-2 day'))")
    execute("INSERT INTO page_views (page, ip, visited_at) VALUES ('/shop.html', 'c', datetime('now','-1 day'))")
    execute("INSERT INTO affiliate_clicks (program, clicked_at) VALUES ('momoshop', datetime('now','-1 day'))")

    first = insights.snapshot_site_metrics(days=7)
    assert first["rows"] == 3  # 前兩天 + 今天（今天 0 也留一列）

    rows = {r["day"]: r for r in fetch(
        "SELECT day, reach, engagement, clicks FROM platform_metrics_daily WHERE platform='website'"
    )}
    assert len(rows) == 3
    days = sorted(rows)
    assert rows[days[0]]["reach"] == 2
    assert rows[days[1]]["reach"] == 1
    assert rows[days[1]]["clicks"] == 1
    assert rows[days[2]]["reach"] == 0

    # 再跑一次是 upsert，不會重複累積
    insights.snapshot_site_metrics(days=7)
    assert len(fetch("SELECT id FROM platform_metrics_daily WHERE platform='website'")) == 3


def test_auto_refresh_is_rate_limited(monkeypatch):
    calls = []
    monkeypatch.setattr(insights, "refresh_all", lambda: calls.append(1) or {"ok": []})
    monkeypatch.setattr(insights, "_last_auto_refresh", 0.0)
    assert insights.auto_refresh(min_interval_seconds=3600)["ok"] == []
    second = insights.auto_refresh(min_interval_seconds=3600)
    assert second["skipped"] is True
    assert len(calls) == 1


def test_restore_keeps_utm_and_campaign_columns():
    """模擬 Render 檔案系統重置：新空庫還原備份時不能把歸因欄位丟掉。"""
    _seed_page_view("/shop.html", ip="5.5.5.5",
                    utm={"source": "dcard", "medium": "forum", "campaign": "novel_s1"})
    execute("INSERT INTO affiliate_clicks (program, campaign, page) VALUES ('momoshop', 'novel_s1', '/shop.html')")
    _dump_to_json()

    cfg.DATABASE_PATH.unlink()
    init_db()

    pv = fetch_one("SELECT utm_source, utm_medium, utm_campaign FROM page_views ORDER BY id DESC LIMIT 1")
    assert pv == {"utm_source": "dcard", "utm_medium": "forum", "utm_campaign": "novel_s1"}
    click = fetch_one("SELECT campaign FROM affiliate_clicks ORDER BY id DESC LIMIT 1")
    assert click == {"campaign": "novel_s1"}


def test_visitor_hash_is_not_reversible():
    h = insights.visitor_hash("203.0.113.5", "agent")
    assert "203.0.113.5" not in h
    assert len(h) == 20
    assert h != insights.visitor_hash("203.0.113.6", "agent")

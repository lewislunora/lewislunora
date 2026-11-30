"""多搜尋引擎提交：IndexNow + sitemap ping（全部 mock，不打外部網路）"""
from unittest.mock import MagicMock

from marketing_system.services import search_ping

ORIGIN = search_ping.MAIN_ORIGIN


class FakeResponse:
    def __init__(self, status: int = 200, text: str = ""):
        self.status_code = status
        self.text = text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class TestIndexNow:
    def test_no_key_is_disabled(self, monkeypatch):
        monkeypatch.setattr(search_ping, "INDEXNOW_KEY", "")
        result = search_ping.indexnow_submit([f"{ORIGIN}/a"])
        assert result["enabled"] is False
        assert result["results"] == []

    def test_submits_key_and_filters_foreign_urls(self, monkeypatch):
        monkeypatch.setattr(search_ping, "INDEXNOW_KEY", "indexnow-abc123")
        posts = []

        def fake_post(url, **kwargs):
            posts.append((url, kwargs["json"]))
            return FakeResponse(200)

        monkeypatch.setattr(search_ping.requests, "post", fake_post)
        result = search_ping.indexnow_submit(
            [f"{ORIGIN}/a", "https://evil.example/b", f"{ORIGIN}/a"]
        )
        assert result["enabled"] is True
        assert result["submitted"] == 1
        assert result["accepted"] == len(search_ping.INDEXNOW_ENDPOINTS)
        assert len(posts) == len(search_ping.INDEXNOW_ENDPOINTS)
        for url, payload in posts:
            assert url in search_ping.INDEXNOW_ENDPOINTS
            assert payload["key"] == "indexnow-abc123"
            assert payload["keyLocation"] == f"{ORIGIN}/indexnow-abc123.txt"
            assert payload["urlList"] == [f"{ORIGIN}/a"]

    def test_network_error_is_recorded_not_raised(self, monkeypatch):
        monkeypatch.setattr(search_ping, "INDEXNOW_KEY", "indexnow-abc")

        def fail(url, **kwargs):
            raise OSError("offline")

        monkeypatch.setattr(search_ping.requests, "post", fail)
        result = search_ping.indexnow_submit([f"{ORIGIN}/a"])
        assert result["accepted"] == 0
        assert all(r["ok"] is False and "error" in r for r in result["results"])


class TestSitemapPing:
    def test_pings_all_engines(self, monkeypatch):
        calls = []

        def fake_get(url, **kwargs):
            calls.append(url)
            return FakeResponse(200 if "google" not in url else 410)

        monkeypatch.setattr(search_ping.requests, "get", fake_get)
        result = search_ping.ping_sitemap()
        assert len(result["results"]) == 4
        assert result["accepted"] == 3
        assert any("google.com/ping" in url for url in calls)

    def test_reads_sitemap_and_filters_origin(self, monkeypatch):
        xml = f"""<?xml version="1.0"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url><loc>{ORIGIN}/a.html</loc></url>
          <url><loc>{ORIGIN}/guides/</loc></url>
          <url><loc>https://other.example/x</loc></url>
        </urlset>"""
        monkeypatch.setattr(search_ping.requests, "get", lambda url, **kw: FakeResponse(200, xml))
        assert search_ping.sitemap_urls() == [f"{ORIGIN}/a.html", f"{ORIGIN}/guides/"]

    def test_notify_new_urls_wires_both_channels(self, monkeypatch):
        index = MagicMock(return_value={"enabled": False})
        ping = MagicMock(return_value={"accepted": 0})
        monkeypatch.setattr(search_ping, "indexnow_submit", index)
        monkeypatch.setattr(search_ping, "ping_sitemap", ping)
        result = search_ping.notify_new_urls([f"{ORIGIN}/thoughts/new"])
        index.assert_called_once_with([f"{ORIGIN}/thoughts/new"])
        ping.assert_called_once_with()
        assert "indexnow" in result and "ping" in result

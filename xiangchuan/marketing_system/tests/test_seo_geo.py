"""SEO/GEO 引擎：中繼資料注入、llms.txt、端點測試"""
import json

from marketing_system.services import seo_geo


PAGE = """<!DOCTYPE html>
<html lang="zh-TW">
<head>
<meta charset="UTF-8">
<title>維運實戰指南 - 翔川 Neo</title>
</head>
<body>
<h1>維運實戰指南</h1>
<p>這是一段超過二十個字以上的正式描述內容，用來說明這篇文章到底在講什麼，避免落入備援模板。</p>
<details><summary>備份要多久做一次？</summary><p>建議每天自動備份，每週至少還原驗證一次。</p></details>
</body>
</html>
"""


def _page(tmp_path):
    path = tmp_path / "page.html"
    path.write_text(PAGE, encoding="utf-8")
    return path


class TestProcessHtml:
    def test_injects_missing_metadata(self, tmp_path):
        new, record, changes = seo_geo.process_html(PAGE, "guides/demo.html", _page(tmp_path))
        assert seo_geo.MARKER_START in new
        assert seo_geo.MARKER_END in new
        assert '<meta name="description"' in new
        assert '<meta property="og:title"' in new
        assert seo_geo.OG_IMAGE in new
        assert record["url"] == f"{seo_geo.MAIN_ORIGIN}/guides/demo.html"
        assert record["type"] == "article"
        assert changes

    def test_jsonld_is_valid_and_has_required_types(self, tmp_path):
        new, _, _ = seo_geo.process_html(PAGE, "guides/demo.html", _page(tmp_path))
        raw = new.split('<script type="application/ld+json" data-seo-geo="auto">', 1)[1].split(
            "</script>", 1
        )[0]
        graph = json.loads(raw)["@graph"]
        types = {node["@type"] for node in graph}
        assert {"WebSite", "Organization", "Article", "FAQPage"} <= types
        website = next(n for n in graph if n["@type"] == "WebSite")
        assert website["url"] == seo_geo.MAIN_ORIGIN
        faq = next(n for n in graph if n["@type"] == "FAQPage")
        assert "備份要多久做一次" in faq["mainEntity"][0]["name"]

    def test_idempotent(self, tmp_path):
        page = _page(tmp_path)
        once, _, _ = seo_geo.process_html(PAGE, "guides/demo.html", page)
        twice, _, changes = seo_geo.process_html(once, "guides/demo.html", page)
        assert twice == once
        assert changes == []

    def test_js_template_is_not_used_as_description(self, tmp_path):
        source = PAGE.replace(
            "<h1>維運實戰指南</h1>", "<h1>'+esc(t.title)+'</h1>"
        ).replace(
            "<p>這是一段超過二十個字以上的正式描述內容，用來說明這篇文章到底在講什麼，避免落入備援模板。</p>",
            "",
        ).replace(
            "<details><summary>備份要多久做一次？</summary><p>建議每天自動備份，每週至少還原驗證一次。</p></details>",
            "",
        )
        _, record, _ = seo_geo.process_html(source, "thread.html", _page(tmp_path))
        assert "esc(" not in record["description"]
        assert "維運實戰指南" in record["description"]

    def test_manual_description_wins(self, tmp_path):
        source = PAGE.replace(
            "<title>", '<meta name="description" content="手動寫的描述，不可以被覆蓋">\n<title>'
        )
        new, record, _ = seo_geo.process_html(source, "demo.html", _page(tmp_path))
        assert record["description"] == "手動寫的描述，不可以被覆蓋"
        assert new.count('name="description"') == 1

    def test_noindex_page_is_skipped(self, tmp_path):
        source = PAGE.replace("<title>", '<meta name="robots" content="noindex">\n<title>')
        new, record, changes = seo_geo.process_html(source, "control.html", _page(tmp_path))
        assert new == source
        assert record is None
        assert changes == []

    def test_index_becomes_directory_url(self):
        assert seo_geo.main_path_for("guides/index.html") == f"{seo_geo.MAIN_ORIGIN}/guides/"
        assert seo_geo.main_path_for("index.html") == f"{seo_geo.MAIN_ORIGIN}/"

    def test_missing_head_is_skipped(self, tmp_path):
        new, record, changes = seo_geo.process_html("<p>沒有 head</p>", "x.html", _page(tmp_path))
        assert new == "<p>沒有 head</p>"
        assert record is None
        assert changes

    def test_injects_robots_sitemap_and_locale(self, tmp_path):
        new, _, _ = seo_geo.process_html(PAGE, "demo.html", _page(tmp_path))
        assert '<meta name="robots" content="index,follow' in new
        assert '<link rel="sitemap" type="application/xml"' in new
        assert '<meta property="og:locale" content="zh_TW">' in new

    def test_verification_meta_injected_and_escaped(self, tmp_path):
        new, _, _ = seo_geo.process_html(
            PAGE,
            "demo.html",
            _page(tmp_path),
            verifications={"google": 'abc" onload="bad'},
        )
        assert '<meta name="google-site-verification" content="abc&quot; onload=&quot;bad">' in new
        for engine in ("bing", "yandex", "baidu", "pinterest", "seznam"):
            assert f'name="{seo_geo.VERIFICATION_META[engine]}"' not in new

    def test_breadcrumb_jsonld_for_nested_page(self, tmp_path):
        new, _, _ = seo_geo.process_html(PAGE, "guides/demo.html", _page(tmp_path))
        raw = new.split('<script type="application/ld+json" data-seo-geo="auto">', 1)[1].split(
            "</script>", 1
        )[0]
        graph = json.loads(raw)["@graph"]
        crumb = next(n for n in graph if n["@type"] == "BreadcrumbList")
        names = [item["name"] for item in crumb["itemListElement"]]
        assert names == ["首頁", "指南", "維運實戰指南 - 翔川 Neo"]


class TestLlms:
    def test_llms_contains_pages_and_articles(self):
        records = [
            {
                "url": f"{seo_geo.MAIN_ORIGIN}/guides/demo.html",
                "title": "維運指南",
                "description": "深入說明",
                "section": "guides",
                "faq": [],
            }
        ]
        articles = [{"slug": "半夜告警", "title": "半夜告警", "summary": "處理流程"}]
        text = seo_geo.render_llms(records, articles)
        assert "# 翔川 Neo" in text
        assert "- [維運指南](" in text
        assert "/thoughts/半夜告警" in text
        assert "sitemap.xml" in text

    def test_full_includes_faq(self):
        records = [
            {
                "url": f"{seo_geo.MAIN_ORIGIN}/demo.html",
                "title": "示範",
                "description": "描述",
                "section": "首頁",
                "faq": [{"q": "Q1", "a": "A1"}],
            }
        ]
        assert "Q: Q1  A: A1" in seo_geo.render_llms(records, full=True)
        assert "Q: Q1" not in seo_geo.render_llms(records)

    def test_robots_allows_ai_crawlers(self):
        lines = seo_geo.robot_lines()
        assert "User-agent: GPTBot\nAllow: /" in lines
        assert "User-agent: ClaudeBot\nAllow: /" in lines
        assert f"Sitemap: {seo_geo.MAIN_ORIGIN}/sitemap.xml" in lines


class TestEndpoints:
    def test_llms_endpoints(self, client):
        for path in ("/llms.txt", "/llms-full.txt"):
            resp = client.get(path)
            assert resp.status_code == 200
            assert "翔川 Neo" in resp.text
            assert resp.headers["content-type"].startswith("text/plain")

    def test_llms_endpoint_survives_missing_manifest(self, client, monkeypatch):
        monkeypatch.setattr(seo_geo, "load_manifest", lambda *a, **k: [])
        assert client.get("/llms.txt").status_code == 200

    def test_config_status_reports_flags_without_values(self, client, tmp_path, monkeypatch):
        from marketing_system.api import server

        monkeypatch.setattr(server, "DOCS_DIR", tmp_path)
        (tmp_path / "index.html").write_text(
            '<meta name="google-site-verification" content="secret-value">', encoding="utf-8"
        )
        (tmp_path / "indexnow-abc.txt").write_text("indexnow-abc", encoding="utf-8")
        data = client.get("/api/seo/config-status").json()
        assert data["verifications"]["google"] is True
        assert data["verifications"]["bing"] is False
        assert data["indexnow"]["configured"] is True
        assert data["indexnow"]["key_file"] == "/indexnow-abc.txt"
        assert "secret-value" not in json.dumps(data, ensure_ascii=False)

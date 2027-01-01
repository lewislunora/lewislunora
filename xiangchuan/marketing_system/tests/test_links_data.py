"""bio 連結資料：UTM 模板一致，貼上平台網址就能直接生效。"""
import json

from marketing_system.config import DOCS_DIR


def load_links():
    return json.loads((DOCS_DIR / "data" / "links.json").read_text(encoding="utf-8"))


def test_social_entries_have_bio_url_matching_template():
    cfg = load_links()
    utm = cfg["utm"]
    base, medium, campaign = utm["base"], utm["medium"], utm["campaign"]

    assert cfg.get("version", 0) >= 2
    assert base.startswith("https://")

    seen = set()
    for s in cfg["social"]:
        assert s["id"] and s["label"], s
        assert s["id"] not in seen, "重複的 id: " + s["id"]
        seen.add(s["id"])
        # bio_url 必須跟模板完全一致，換網域時只改 utm.base 再重跑測試就會抓到落單的
        assert s["bio_url"] == (
            f"{base}?utm_source={s['id']}&utm_medium={medium}&utm_campaign={campaign}"
        ), s["id"]
        # url 可以空著，使用者貼上平台網址後 /links 才會出現按鈕
        assert "url" in s


def test_social_urls_are_https_when_filled():
    cfg = load_links()
    for s in cfg["social"]:
        if s["url"]:
            assert s["url"].startswith("https://"), s["id"]


def test_shops_support_tracked_url():
    cfg = load_links()
    assert cfg["shops"], "shops 不該是空的"
    for shop in cfg["shops"]:
        assert "tracked_url" in shop, shop["id"]

    html = (DOCS_DIR / "links.html").read_text(encoding="utf-8")
    assert "s.tracked_url || s.url" in html


def test_master_console_exposes_bio_links():
    html = (DOCS_DIR / "admin" / "master.html").read_text(encoding="utf-8")
    assert "Bio 連結" in html
    assert "bioList" in html
    # 相對路徑，GitHub Pages 的 /lewislunora/ 子路徑才找得到檔案
    assert "../data/links.json" in html


def test_threads_entry_has_bio_url_utm_and_safe_pending_url():
    cfg = load_links()
    threads = [s for s in cfg["social"] if s.get("id") == "threads"]
    assert len(threads) == 1
    t = threads[0]

    # 官方個人/品牌網址欄位存在；未提供正式網址時必須留空，不得編造假連結
    assert "url" in t
    assert t["url"] == "" or t["url"].startswith("https://")
    assert "threads.net" not in t["url"] or t["url"].startswith("https://")  # no invented fake profile
    if t["url"] == "":
        # pending placeholder state: no fake handle/url
        assert t.get("handle", "") == ""

    # bio_url must carry utm_source=threads and match template
    utm = cfg["utm"]
    expected = (
        f"{utm['base']}?utm_source=threads&utm_medium={utm['medium']}&utm_campaign={utm['campaign']}"
    )
    assert t["bio_url"] == expected
    assert "utm_source=threads" in t["bio_url"]


def test_links_page_does_not_render_social_without_url():
    html = (DOCS_DIR / "links.html").read_text(encoding="utf-8")
    # social links are filtered to entries with a real url before rendering
    assert "var social = (cfg.social||[]).filter(function(s){return s.url;});" in html
    # rendered href uses the social url only (not bio_url) so empty url means no wrong traffic
    assert 'esc(s.url)' in html
    assert 'noopener me' in html

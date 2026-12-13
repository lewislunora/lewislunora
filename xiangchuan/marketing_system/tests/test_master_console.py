"""控制總後台：頁面可達、noindex，且依賴的 API 權限正確。"""
from marketing_system.config import DOCS_DIR


def test_master_page_served_and_noindex(client):
    r = client.get("/admin/master")
    assert r.status_code == 200
    assert "控制總後台" in r.text
    assert "noindex" in r.text
    # 靜態掛載的同一份檔案
    assert client.get("/admin/master.html").status_code == 200


def test_master_page_has_all_sections():
    html = (DOCS_DIR / "admin" / "master.html").read_text(encoding="utf-8")
    for needle in ("雙站內容", "分潤（電腦·3C）", "平台與授權", "SEO 自動化"):
        assert needle in html
    # 兩站部署靠 site-bridge，避免 GitHub Pages 直接打自己的 API
    assert "js/site-bridge.js" in html
    # 不該把金鑰或 token 寫進頁面
    assert "TELEGRAM_BOT_TOKEN" not in html


def test_master_console_dependencies_and_permissions(client, admin_client):
    # 頁面會打到這些端點；未登入只能讀公開資料
    assert client.get("/api/pages?per_page=200").status_code == 200
    assert client.get("/api/content?per_page=200").status_code == 200
    assert client.get("/api/affiliate/shop").status_code == 200
    seo = client.get("/api/seo/config-status")
    assert seo.status_code == 200
    assert "verifications" in seo.json()

    for path in ("/api/insights/platforms", "/api/license/list", "/api/affiliate/stats?days=30"):
        assert client.get(path).status_code == 401, path

    assert admin_client.get("/api/insights/platforms").status_code == 200
    assert admin_client.get("/api/license/list").status_code == 200
    assert admin_client.get("/api/affiliate/stats?days=30").status_code == 200


def test_master_page_links_exist_in_panel():
    panel = (DOCS_DIR / "admin" / "panel.html").read_text(encoding="utf-8")
    assert "/admin/master.html" in panel

"""對外發文前的內容資安／防詐審核。"""
import json

import pytest

from marketing_system.services import content_guard


GOOD = (
    "把備份做完，比事後救火便宜。\n"
    "今晚 9 點聊聊維運自動化，免費 30 分鐘諮詢：\n"
    "https://lewislunora.onrender.com/thoughts/"
)

BETLY = (
    "BETLY 新戶限定：輸入 BETLY50 領 $50，"
    "限時優惠只到今天 → https://betly.to/claim"
)


def test_normal_marketing_content_allowed():
    result = content_guard.review(GOOD, source="test")
    assert result["blocked"] is False
    assert result["allowed"] is True
    assert result["categories"] == []


@pytest.mark.parametrize(
    "text,category",
    [
        (BETLY, "gambling"),
        ("線上娛樂城首儲送 1000，百家樂免洗碼", "gambling"),
        ("老師帶單，保證獲利、飆股每天漲停", "investment_scam"),
        ("把私鑰或助記詞貼給我，幫你領空投", "crypto_scam"),
        ("免保人、當日撥款，身分證借款", "loan_scam"),
        ("你的帳號異常，請點此驗證：https://evil.example/login", "phishing"),
        ("外約、包養、裸聊加賴", "adult"),
        ("查個資、定位找人、查前科", "data_broker"),
    ],
)
def test_scam_categories_blocked(text, category):
    result = content_guard.review(text, source="test")
    assert result["blocked"] is True, result
    assert category in result["categories"]


def test_secret_leak_blocked():
    text = "設定好了：123456:AAHfakefakefakefakefakefakefakefake"
    result = content_guard.review(text, source="test")
    assert result["blocked"] is True
    assert "secret_leak" in result["categories"]


def test_short_link_with_promo_blocked():
    text = "限時優惠碼 SAVE50，快搶 → https://bit.ly/abc123"
    result = content_guard.review(text, source="test")
    assert result["blocked"] is True
    assert "short_link" in result["categories"]
    assert "promo_external_link" in result["categories"]


def test_external_link_alone_not_blocked():
    text = "延伸閱讀：https://example.org/some-post"
    result = content_guard.review(text, source="test")
    assert result["blocked"] is False
    assert "站外連結 1 個" in result["reasons"]


def test_warn_mode_allows_but_flags(monkeypatch):
    monkeypatch.setenv("CONTENT_GUARD_MODE", "warn")
    result = content_guard.review(BETLY, source="test")
    assert result["mode"] == "warn"
    assert result["blocked"] is False
    assert result["would_block"] is True
    assert result["allowed"] is True


def test_off_mode_skips_detection(monkeypatch):
    monkeypatch.setenv("CONTENT_GUARD_MODE", "off")
    result = content_guard.review(BETLY, source="test")
    assert result["mode"] == "off"
    assert result["blocked"] is False
    assert result["score"] == 0


def test_review_persisted():
    from marketing_system.database import fetch_one

    result = content_guard.review(BETLY, source="unit-test", platform="telegram",
                                  target="-100123")
    assert result["id"]
    row = fetch_one("SELECT * FROM content_reviews WHERE id=?", [result["id"]])
    assert row["source"] == "unit-test"
    assert row["blocked"] == 1
    assert row["platform"] == "telegram"
    assert json.loads(row["categories"])


def test_enforce_raises():
    with pytest.raises(content_guard.ContentBlocked) as exc:
        content_guard.enforce(BETLY, source="test")
    assert exc.value.review["blocked"] is True


def test_push_telegram_blocks_before_sending(monkeypatch):
    from marketing_system.services import channels

    monkeypatch.setattr(channels, "TELEGRAM_BOT_TOKEN", "test:token")
    monkeypatch.setattr(channels, "TELEGRAM_PUSH_CHAT_IDS", ["-100123"])
    called = []
    monkeypatch.setattr(channels.requests, "post", lambda *a, **k: called.append(1))
    result = channels.push_telegram(BETLY)
    assert result["blocked"] is True
    assert called == []


def test_broadcast_blocks_scam(admin_client, monkeypatch):
    from marketing_system.database import execute
    import requests

    execute(
        "INSERT INTO accounts (platform, label, credentials) VALUES (?, ?, ?)",
        ["telegram_chat", "Group", json.dumps({"chat_id": "-100111"})],
    )
    called = []
    monkeypatch.setattr(requests, "post", lambda *a, **k: called.append(1))
    resp = admin_client.post("/api/telegram/broadcast", params={"text": BETLY})
    assert resp.status_code == 200
    data = resp.json()
    assert data["blocked"] is True
    assert data["total"] == 0
    assert called == []


def test_content_check_endpoint(admin_client):
    resp = admin_client.post("/api/security/content-check", json={"text": BETLY})
    assert resp.status_code == 200
    data = resp.json()
    assert data["blocked"] is True
    assert "gambling" in data["categories"]


def test_content_reviews_endpoint(admin_client):
    content_guard.review(BETLY, source="endpoint-test", platform="telegram")
    resp = admin_client.get("/api/security/content-reviews?limit=5")
    assert resp.status_code == 200
    data = resp.json()
    assert data["mode"] in ("block", "warn", "off")
    assert data["items"]

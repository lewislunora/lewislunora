"""公開備份只能含公開內容，且不得帶訪客 IP 或帳號／聯絡人資料。"""
import json

from marketing_system import config as cfg
from marketing_system.database import (
    _cleanup_public_content,
    _dump_to_json,
    execute,
    fetch,
)


SENSITIVE_TABLES = (
    "users", "contacts", "accounts", "social_identities", "conversations",
    "messages", "follows", "incoming_messages", "admin_audit", "notes",
    "reminders", "subscribers", "licenses", "schedules", "bot_chat_habits",
)


def _backup():
    return json.loads(cfg.DATABASE_BACKUP_PATH.read_text("utf-8"))


def test_dump_excludes_sensitive_tables():
    execute(
        "INSERT INTO users (username, password_hash, salt, token, is_active) "
        "VALUES ('u1', 'hash', 'salt', 'session-token', 1)"
    )
    execute(
        "INSERT INTO contacts (name, contact, email, message) "
        "VALUES ('王小明', '0912-345-678', 'wang@example.com', 'test')"
    )
    execute(
        "INSERT INTO page_views (page, referrer, user_agent, ip, country) "
        "VALUES ('/', '', 'UA', '203.0.113.9', 'Taiwan')"
    )

    _dump_to_json()
    data = _backup()

    for table in SENSITIVE_TABLES:
        assert table not in data, f"{table} 不該出現在公開備份"
    raw = json.dumps(data, ensure_ascii=False)
    assert "password_hash" not in raw
    assert "session-token" not in raw
    assert "wang@example.com" not in raw
    assert "203.0.113.9" not in raw
    assert data["page_views"], "公開瀏覽數據仍應保留"
    assert "ip" not in data["page_views"][0]
    assert "user_agent" not in data["page_views"][0]


def test_backup_download_requires_token_when_configured(client, monkeypatch):
    monkeypatch.setenv("BACKUP_PULL_TOKEN", "s3cret")
    assert client.get("/data/db_backup.json").status_code == 404
    assert client.get(
        "/data/db_backup.json", headers={"X-Backup-Token": "wrong"}
    ).status_code == 404
    assert client.get(
        "/data/db_backup.json", headers={"X-Backup-Token": "s3cret"}
    ).status_code == 200


def test_backup_download_is_allowed_without_token_config(client, monkeypatch):
    monkeypatch.delenv("BACKUP_PULL_TOKEN", raising=False)
    assert client.get("/data/db_backup.json").status_code == 200


def test_dump_omits_geo_cache_ip():
    execute(
        "INSERT INTO geo_cache (ip, country, city, cached_at) "
        "VALUES ('198.51.100.7', 'Taiwan', 'Taipei', '2026-12-12')"
    )
    _dump_to_json()
    data = _backup()
    for row in data.get("geo_cache", []):
        assert "ip" not in row


def test_cleanup_removes_test_novels_and_ai_error_chapters():
    execute(
        "INSERT INTO novels (id, title, summary, genre, status) "
        "VALUES (9001, '測試', 'x', '都市', 'serializing')"
    )
    execute(
        "INSERT INTO novel_chapters (novel_id, chapter_number, title, content) "
        "VALUES (9001, 1, '第1章', '正常內容')"
    )
    execute(
        "INSERT INTO novel_chapters (novel_id, chapter_number, title, content) "
        "VALUES (1, 119, '第119章', '正常內容')"
    )
    execute(
        "INSERT INTO novel_chapters (novel_id, chapter_number, title, content) "
        "VALUES (1, 120, '第120章', '⚠️ [AI 診斷] RateLimitError: quota')"
    )
    execute(
        "INSERT INTO novel_chapters (novel_id, chapter_number, title, content) "
        "VALUES (1, 121, '第N章', '')"
    )

    _cleanup_public_content()

    assert fetch("SELECT COUNT(*) c FROM novels WHERE id=9001")[0]["c"] == 0
    assert fetch(
        "SELECT COUNT(*) c FROM novel_chapters WHERE novel_id=9001"
    )[0]["c"] == 0
    assert fetch(
        "SELECT COUNT(*) c FROM novel_chapters WHERE content LIKE '%RateLimitError%'"
    )[0]["c"] == 0
    assert fetch(
        "SELECT COUNT(*) c FROM novel_chapters WHERE title='第N章'"
    )[0]["c"] == 0
    # 其他正常章節不受影響
    assert fetch(
        "SELECT COUNT(*) c FROM novel_chapters WHERE novel_id=1"
    )[0]["c"] >= 1

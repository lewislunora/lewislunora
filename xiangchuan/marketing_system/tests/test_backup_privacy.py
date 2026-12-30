"""公開備份只能含公開內容，且不得帶訪客 IP 或帳號／聯絡人資料。"""
import json
import os
from pathlib import Path

import pytest

# 舊有的公開內容還原測試未設定 BACKUP_SECRET；_restore_from_backup 現在一律
# 要求 BACKUP_SECRET，故由測試模組提供假值。所有資安測試皆明确 delenv 驗證拒絕。
os.environ.setdefault("BACKUP_SECRET", "pytest-only-dummy-secret")

from marketing_system import config as cfg
from marketing_system.database import (
    _cleanup_public_content,
    _dump_to_json,
    _restore_from_backup,
    execute,
    fetch,
    fetch_one,
)


SENSITIVE_TABLES = (
    "users", "contacts", "accounts", "social_identities", "conversations",
    "messages", "follows", "incoming_messages", "admin_audit", "notes",
    "reminders", "subscribers", "licenses", "schedules", "bot_chat_habits",
)


@pytest.fixture(autouse=True)
def _strip_setup_private_block():
    """setup_db 以假 secret 初始化可能寫入 _private；清掉以免干擾無 secret 測試。"""
    path = cfg.DATABASE_BACKUP_PATH
    if path.exists():
        try:
            data = json.loads(path.read_text("utf-8"))
            if isinstance(data, dict) and "_private" in data:
                data.pop("_private")
                path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except (ValueError, OSError):
            pass
    yield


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


@pytest.fixture
def static_backup_file():
    """建立一個暫時靜態備份檔，驗證 StaticFiles 路徑也受 token 保護。"""
    path = cfg.DOCS_DIR / "data" / "db_backup.json"
    existed = path.exists()
    original = path.read_bytes() if existed else None
    path.write_text(json.dumps({"public_check": []}), encoding="utf-8")
    yield path
    if original is None:
        path.unlink(missing_ok=True)
    else:
        path.write_bytes(original)


def test_backup_download_denied_without_token_config(client, monkeypatch, static_backup_file):
    monkeypatch.delenv("BACKUP_PULL_TOKEN", raising=False)
    assert client.get("/data/db_backup.json").status_code == 401


@pytest.mark.parametrize("path", ["/data/db_backup.json", "/data/test_backup.json"])
def test_backup_download_requires_constant_time_token(
    client, monkeypatch, static_backup_file, path
):
    monkeypatch.setenv("BACKUP_PULL_TOKEN", "s3cret")
    assert client.get(path).status_code == 401
    assert client.get(path, headers={"X-Backup-Token": "wrong"}).status_code == 401
    assert client.get(path, headers={"X-Backup-Token": "s3cret"}).status_code != 401


def test_backup_download_blocks_plaintext_sensitive_tables_without_secret(
    client, monkeypatch, tmp_path
):
    monkeypatch.setenv("BACKUP_PULL_TOKEN", "s3cret")
    monkeypatch.delenv("BACKUP_SECRET", raising=False)
    path = tmp_path / "db_backup.json"
    path.write_text(json.dumps({"accounts": [{"credentials": "plain"}]}), encoding="utf-8")
    import marketing_system.api.server as srv

    monkeypatch.setattr(srv, "DATABASE_BACKUP_PATH", path)
    r = client.get("/data/db_backup.json", headers={"X-Backup-Token": "s3cret"})
    assert r.status_code == 403
    assert "plain" not in r.text


def test_dump_never_writes_sensitive_tables_without_secret(monkeypatch):
    monkeypatch.delenv("BACKUP_SECRET", raising=False)
    execute(
        "INSERT INTO accounts (platform, label, credentials) "
        "VALUES ('telegram', 'hijacked', 'bot_token')"
    )
    _dump_to_json()
    data = _backup()
    assert "accounts" not in data
    assert "bot_token" not in json.dumps(data, ensure_ascii=False)


def test_public_static_backup_file_is_not_published():
    root = Path(__file__).resolve().parents[3]
    assert not (root / "docs" / "data" / "db_backup.json").exists()
    assert "docs/data/db_backup.json" in (root / ".gitignore").read_text("utf-8")
    workflow = (root / ".github" / "workflows" / "backup-db.yml").read_text("utf-8")
    assert "git add docs/data/db_backup.json" not in workflow
    assert "actions/upload-artifact" not in workflow
    assert "PRIVATE_BACKUP_STORAGE_URL" in workflow
    assert "urllib.request.Request" in workflow


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("/data/db_backup.json", "/data/db_backup.json"),
        ("/DATA/DB_BACKUP.JSON", "/data/db_backup.json"),
        ("//data//db_backup.json", "/data/db_backup.json"),
        ("/data/../data/db_backup.json", "/data/db_backup.json"),
        ("/data/%2e%2e/data/db_backup.json", "/data/db_backup.json"),
        ("/data/..%2fdata/db_backup.json", "/data/db_backup.json"),
        ("/data/%252e%252e/data/db_backup.json", "/data/db_backup.json"),
        ("\\data\\..\\data\\DB_Backup.json", "/data/db_backup.json"),
        ("/data/%2e%2e/data/test_backup.json", "/data/test_backup.json"),
        ("/DATA/TEST_BACKUP.JSON", "/data/test_backup.json"),
        ("/data/db_backup.json/../db_backup.json", "/data/db_backup.json"),
    ],
)
def test_normalize_backup_path_blocks_traversal(raw, expected):
    import marketing_system.api.server as srv

    assert srv._normalize_backup_path(raw) == expected
    assert srv._is_backup_path(raw)


@pytest.mark.parametrize(
    "path",
    [
        "/data/../data/db_backup.json",
        "http://testserver//data//db_backup.json",
        "/data/%2e%2e/data/db_backup.json",
        "/data/..%2fdata/db_backup.json",
        "/data/%252e%252e/data/db_backup.json",
        "/DATA/DB_BACKUP.JSON",
        "/data/../data/test_backup.json",
        "/DATA/TEST_BACKUP.JSON",
    ],
)
def test_backup_path_normalization_bypass_denied(client, monkeypatch, static_backup_file, path):
    monkeypatch.setenv("BACKUP_PULL_TOKEN", "s3cret")
    assert client.get(path).status_code == 401
    assert client.get(path, headers={"X-Backup-Token": "wrong"}).status_code == 401
    assert client.get(path, headers={"X-Backup-Token": "s3cret"}).status_code != 401


@pytest.mark.parametrize(
    "static_path",
    [
        "data/db_backup.json",
        "data//db_backup.json",
        "data/../data/db_backup.json",
        "data/%2e%2e/data/db_backup.json",
        "DATA/DB_BACKUP.JSON",
        "data/test_backup.json",
    ],
)
def test_guarded_static_files_denies_bypass_without_middleware(
    monkeypatch, static_backup_file, static_path
):
    import asyncio
    import marketing_system.api.server as srv

    monkeypatch.delenv("BACKUP_PULL_TOKEN", raising=False)
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/" + static_path,
        "raw_path": ("/" + static_path).encode("latin-1"),
        "headers": [],
    }
    guarded = srv._GuardedStaticFiles(directory=str(cfg.DOCS_DIR), html=True)
    response = asyncio.run(guarded.get_response(static_path, scope))
    assert response.status_code == 401


def test_test_backup_download_blocks_plaintext_sensitive_tables_without_secret(
    client, monkeypatch, tmp_path
):
    monkeypatch.setenv("BACKUP_PULL_TOKEN", "s3cret")
    monkeypatch.delenv("BACKUP_SECRET", raising=False)
    path = tmp_path / "test_backup.json"
    path.write_text(json.dumps({"users": [{"password_hash": "plain"}]}), encoding="utf-8")
    import marketing_system.api.server as srv

    monkeypatch.setattr(srv, "DATABASE_BACKUP_PATH", path)
    r = client.get("/data/test_backup.json", headers={"X-Backup-Token": "s3cret"})
    assert r.status_code == 403
    assert "plain" not in r.text


def test_restore_refused_without_backup_secret(monkeypatch):
    monkeypatch.setenv("BACKUP_SECRET", "enc-only-secret")
    execute(
        "INSERT INTO users (username, password_hash, salt, is_active) "
        "VALUES ('secret_user', 'hash', 'salt', 1)"
    )
    execute("INSERT INTO feed_posts (content, post_type) VALUES ('public-marker', 'story')")
    _dump_to_json()
    assert "_private" in _backup()

    execute("DELETE FROM users")
    execute("DELETE FROM feed_posts")
    execute("INSERT INTO feed_posts (content, post_type) VALUES ('live-marker', 'story')")
    monkeypatch.delenv("BACKUP_SECRET", raising=False)

    _restore_from_backup()

    assert fetch_one("SELECT id FROM users WHERE username='secret_user'") is None
    assert fetch("SELECT content FROM feed_posts") == [{"content": "live-marker"}]


@pytest.mark.parametrize("table,row", [
    ("users", {"username": "legacy_user", "password_hash": "hash", "salt": "s", "is_active": 1}),
    ("accounts", {"platform": "telegram", "label": "hijacked", "credentials": "bot_token"}),
])
def test_restore_refuses_legacy_plaintext_backup_without_secret(monkeypatch, tmp_path, table, row):
    """舊格式備份含明文敏感表且無 BACKUP_SECRET 時，一律拒絕還原。"""
    import marketing_system.database as db

    monkeypatch.delenv("BACKUP_SECRET", raising=False)
    legacy = tmp_path / "legacy_backup.json"
    legacy.write_text(
        json.dumps({table: [row], "feed_posts": [{"content": "legacy-post", "post_type": "story"}]}),
        encoding="utf-8",
    )
    monkeypatch.setattr(db, "DATABASE_BACKUP_PATH", legacy)
    execute("INSERT INTO feed_posts (content, post_type) VALUES ('live-marker', 'story')")

    _restore_from_backup()

    assert fetch_one(f"SELECT * FROM {table}") is None
    assert fetch("SELECT content FROM feed_posts") == [{"content": "live-marker"}]


def test_restore_refuses_plaintext_sensitive_backup_even_with_secret(monkeypatch, tmp_path):
    import marketing_system.database as db

    monkeypatch.setenv("BACKUP_SECRET", "enc-only-secret")
    legacy = tmp_path / "legacy_plaintext.json"
    legacy.write_text(
        json.dumps({"users": [{"username": "legacy_user", "password_hash": "h", "salt": "s"}]}),
        encoding="utf-8",
    )
    monkeypatch.setattr(db, "DATABASE_BACKUP_PATH", legacy)
    execute("INSERT INTO feed_posts (content, post_type) VALUES ('live-marker', 'story')")

    _restore_from_backup()

    assert fetch_one("SELECT * FROM users WHERE username='legacy_user'") is None


def _workflow_upload_script():
    """從 backup-db.yml 取出實際執行的私人儲存上傳腳本（避免測試與流程脫節）。"""
    import yaml

    root = Path(__file__).resolve().parents[3]
    wf = yaml.safe_load((root / ".github" / "workflows" / "backup-db.yml").read_text("utf-8"))
    step = next(
        s for s in wf["jobs"]["backup"]["steps"]
        if "Upload to external private storage" in s["name"]
    )
    marker = "python3 - <<'PY'\n"
    assert marker in step["run"]
    return step["run"].split(marker, 1)[1].rsplit("\nPY", 1)[0]


def _run_upload_script(tmp_path, status=201, response=b'{"ok": true}', env_overrides=None):
    import http.server
    import subprocess
    import sys
    import threading

    seen = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            seen["body"] = self.rfile.read(length)
            seen["auth"] = self.headers.get("Authorization")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        payload = tmp_path / "db_backup.json"
        payload.write_text(json.dumps({"feed_posts": []}), encoding="utf-8")
        env = os.environ.copy()
        env.update({
            "PRIVATE_BACKUP_STORAGE_URL": f"http://127.0.0.1:{server.server_port}/backup",
            "PRIVATE_BACKUP_UPLOAD_TOKEN": "test-upload-token",
            "BACKUP_PAYLOAD_PATH": str(payload),
        })
        env.update(env_overrides or {})
        proc = subprocess.run(
            [sys.executable, "-c", _workflow_upload_script()],
            env=env, capture_output=True, text=True, timeout=30,
        )
        return proc, seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_workflow_upload_succeeds_and_verifies_response(tmp_path):
    proc, seen = _run_upload_script(tmp_path, status=201, response=b'{"ok": true}')
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "::notice::BACKUP OK" in proc.stdout
    assert seen["auth"] == "Bearer test-upload-token"
    assert json.loads(seen["body"]) == {"feed_posts": []}


def test_workflow_upload_failure_is_marked_failed(tmp_path):
    proc, seen = _run_upload_script(tmp_path, status=500, response=b'{"error": "disk full"}')
    assert proc.returncode != 0
    assert "::error::BACKUP FAILED" in proc.stdout
    assert "::notice::BACKUP OK" not in proc.stdout
    assert "body" in seen


@pytest.mark.parametrize("response", [b'{"error": "denied"}', b'{"ok": false}', b"<html>oops</html>"])
def test_workflow_upload_invalid_response_is_marked_failed(tmp_path, response):
    proc, _ = _run_upload_script(tmp_path, status=200, response=response)
    assert proc.returncode != 0
    assert "::error::BACKUP FAILED" in proc.stdout
    assert "::notice::BACKUP OK" not in proc.stdout


@pytest.mark.parametrize("missing", ["PRIVATE_BACKUP_STORAGE_URL", "PRIVATE_BACKUP_UPLOAD_TOKEN"])
def test_workflow_upload_disabled_without_credentials(tmp_path, missing):
    proc, seen = _run_upload_script(tmp_path, env_overrides={missing: ""})
    assert proc.returncode != 0
    assert "::error::BACKUP DISABLED" in proc.stdout
    assert "::notice::BACKUP OK" not in proc.stdout
    assert "body" not in seen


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



def test_private_backup_encrypts_accounts_when_secret_set(monkeypatch):
    from marketing_system.database import _restore_from_backup

    monkeypatch.setenv("BACKUP_SECRET", "unit-test-secret")
    execute(
        "INSERT INTO users (username, email, password_hash, salt, token, is_admin, is_active) "
        "VALUES ('enc_user', 'enc@example.com', 'hash-abc', 'salt-abc', 'tok-abc', 1, 1)"
    )
    execute(
        "INSERT INTO contacts (name, contact, email, message) "
        "VALUES ('秘密客戶', '0912-000-111', 'secret@example.com', 'hi')"
    )

    _dump_to_json()
    raw = cfg.DATABASE_BACKUP_PATH.read_text("utf-8")
    data = json.loads(raw)

    assert "_private" in data
    assert data["_private"]["alg"] == "fernet"
    # 明文個資與密碼雜湊絕不能出現在公開檔案裡
    assert "hash-abc" not in raw
    assert "secret@example.com" not in raw
    assert "secret-token" not in raw
    assert "password_hash" not in raw
    # users / contacts 不可以再以明文表出現在檔頭
    assert "users" not in data
    assert "contacts" not in data

    # 還原回空庫（模擬 Render 重啟）
    execute("DELETE FROM users")
    execute("DELETE FROM contacts")
    _restore_from_backup()

    user = fetch_one("SELECT * FROM users WHERE username='enc_user'")
    assert user is not None
    assert user["password_hash"] == "hash-abc"
    assert user["token"] == "tok-abc"
    contact = fetch_one("SELECT * FROM contacts WHERE name='秘密客戶'")
    assert contact is not None


def test_private_backup_skipped_without_secret(monkeypatch):
    from marketing_system.database import _restore_from_backup

    monkeypatch.delenv("BACKUP_SECRET", raising=False)
    execute(
        "INSERT INTO users (username, password_hash, salt, is_active) "
        "VALUES ('nosecret', 'h', 's', 1)"
    )
    _dump_to_json()
    data = json.loads(cfg.DATABASE_BACKUP_PATH.read_text("utf-8"))

    assert "_private" not in data
    assert "users" not in data
    # 沒有 secret 時還原不能炸，只是沒有帳號
    execute("DELETE FROM users")
    _restore_from_backup()
    assert fetch_one("SELECT id FROM users WHERE username='nosecret'") is None


def test_private_backup_wrong_secret_does_not_crash(monkeypatch):
    from marketing_system.database import _restore_from_backup

    monkeypatch.setenv("BACKUP_SECRET", "first-secret")
    execute(
        "INSERT INTO users (username, password_hash, salt, is_active) "
        "VALUES ('rotated', 'h', 's', 1)"
    )
    _dump_to_json()

    monkeypatch.setenv("BACKUP_SECRET", "different-secret")
    execute("DELETE FROM users")
    _restore_from_backup()  # 不該丟例外
    assert fetch_one("SELECT id FROM users WHERE username='rotated'") is None

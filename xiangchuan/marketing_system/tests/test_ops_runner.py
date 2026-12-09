import json
import sqlite3
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from marketing_system import ops_runner


def _write_config(tmp_path, jobs, schedules=None):
    path = tmp_path / "jobs.json"
    path.write_text(json.dumps({"jobs": jobs, "schedules": schedules or []}), encoding="utf-8")
    return str(path)


def test_load_config_allows_valid(tmp_path):
    config = ops_runner.load_config(
        _write_config(
            tmp_path,
            {
                "health": {"kind": "http", "url": "https://example.com/health"},
                "db": {"kind": "sqlite_read", "db": "~/x.db", "query": "SELECT 1"},
            },
            [{"job": "health", "every_seconds": 60}],
        )
    )
    assert set(config["jobs"]) == {"health", "db"}


@pytest.mark.parametrize(
    "job",
    [
        {"kind": "shell", "cmd": "rm -rf /"},
        {"kind": "http", "url": "file:///etc/passwd"},
        {"kind": "sqlite_read", "db": "~/x.db", "query": "DELETE FROM users"},
        {"kind": "telegram_audit"},
    ],
)
def test_load_config_rejects_unsafe(tmp_path, job):
    with pytest.raises(ValueError):
        ops_runner.load_config(_write_config(tmp_path, {"bad": job}))


def test_load_config_rejects_unknown_schedule(tmp_path):
    with pytest.raises(ValueError):
        ops_runner.load_config(
            _write_config(tmp_path, {"health": {"kind": "http", "url": "https://example.com"}},
                          [{"job": "nope", "every_seconds": 60}])
        )


def test_sqlite_read_job(tmp_path):
    db = tmp_path / "test.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE ops_requests (id INTEGER PRIMARY KEY, status TEXT, target TEXT)")
    conn.executemany("INSERT INTO ops_requests (status, target) VALUES (?, ?)",
                     [("pending", "1.1.1.1"), ("done", "8.8.8.8")])
    conn.commit()
    conn.close()

    result = ops_runner.run_job(
        "waf",
        {"kind": "sqlite_read", "db": str(db),
         "query": "SELECT id, status, target FROM ops_requests WHERE status='pending'"},
    )
    assert result["ok"] is True
    assert result["count"] == 1
    assert result["rows"][0]["target"] == "1.1.1.1"


def test_sqlite_read_missing_table_is_not_fatal(tmp_path):
    db = tmp_path / "empty.db"
    sqlite3.connect(db).close()
    result = ops_runner.run_job(
        "waf", {"kind": "sqlite_read", "db": str(db), "query": "SELECT * FROM ops_requests"}
    )
    assert result["ok"] is False
    assert "error" in result


def test_http_job_ok():
    class Ok(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}')

    server = ThreadingHTTPServer(("127.0.0.1", 0), Ok)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        result = ops_runner.run_job(
            "local", {"kind": "http", "url": f"http://127.0.0.1:{server.server_port}/health"}
        )
    finally:
        server.shutdown()
        server.server_close()
    assert result["ok"] is True
    assert result["status"] == 200
    assert '"ok"' in result["body"]


def test_server_auth_and_run(tmp_path):
    db = tmp_path / "test.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE ops_requests (id INTEGER PRIMARY KEY, status TEXT)")
    conn.execute("INSERT INTO ops_requests (status) VALUES ('pending')")
    conn.commit()
    conn.close()

    config = {
        "bind": "127.0.0.1",
        "port": 0,
        "jobs": {
            "waf": {"kind": "sqlite_read", "db": str(db),
                    "query": "SELECT * FROM ops_requests"},
        },
        "schedules": [],
    }
    store = ops_runner.JobStore(config)
    token = "test-token"
    server = ThreadingHTTPServer(("127.0.0.1", 0), ops_runner.make_handler(store, token))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with urllib.request.urlopen(base + "/health", timeout=5) as resp:
            assert json.loads(resp.read())["ok"] is True

        req = urllib.request.Request(base + "/run/waf", method="POST")
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req, timeout=5)
        assert exc.value.code == 401

        req = urllib.request.Request(
            base + "/run/waf", method="POST", headers={"Authorization": f"Bearer {token}"}
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = json.loads(resp.read())
        assert payload["ok"] is True
        assert payload["count"] == 1
    finally:
        server.shutdown()
        server.server_close()


def test_unknown_job_returns_error(tmp_path):
    config = {"jobs": {"health": {"kind": "http", "url": "https://example.com"}}, "schedules": []}
    store = ops_runner.JobStore(config)
    assert store.run("nope")["ok"] is False

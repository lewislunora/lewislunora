"""輕量本機 ops runner：免費、低資源的 n8n 替代品。

設計原則
- 只用 Python 標準庫，不需要 Docker／Node／雲端帳號。
- 只執行 jobs.json 內 allowlist 的工作種類（http / sqlite_read / telegram_audit）。
- 不執行任意 shell；不接受使用者輸入的命令字串。
- 只綁 127.0.0.1；POST 需要 Bearer token（自動產生在本機、不寫入 log）。

啟動：
    python3 -m marketing_system.ops_runner --config ops/runner/jobs.json

API：
    GET  /health          免驗證，確認 runner 活著
    GET  /status          需驗證，回最近一次各工作結果
    POST /run/<job_name>  需驗證，立即執行指定工作
"""
from __future__ import annotations

import argparse
import hmac
import json
import logging
import os
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

logger = logging.getLogger("ops_runner")

ALLOWED_KINDS = {"http", "sqlite_read", "telegram_audit"}
DEFAULT_TOKEN_PATH = "~/.config/lunora/ops_token"
RESULT_HISTORY = 50


def _expand(path: str) -> Path:
    return Path(os.path.expanduser(os.path.expandvars(path))).resolve()


def load_config(path: str) -> dict[str, Any]:
    with open(_expand(path), "r", encoding="utf-8") as fh:
        config = json.load(fh)
    jobs = config.get("jobs") or {}
    if not isinstance(jobs, dict) or not jobs:
        raise ValueError("config.jobs 必須是非空物件")
    for name, spec in jobs.items():
        kind = (spec or {}).get("kind")
        if kind not in ALLOWED_KINDS:
            raise ValueError(f"job {name!r} 的 kind 不允許：{kind!r}")
        if kind == "http" and not str(spec.get("url", "")).startswith(("http://", "https://")):
            raise ValueError(f"job {name!r} 需要 http(s) url")
        if kind == "sqlite_read":
            query = str(spec.get("query", "")).strip().lower()
            if not query.startswith(("select", "with")):
                raise ValueError(f"job {name!r} 只允許 SELECT 查詢")
        if kind == "telegram_audit" and not spec.get("script"):
            raise ValueError(f"job {name!r} 需要 telegram_admin.py 路徑")
    schedules = config.get("schedules") or []
    for entry in schedules:
        if entry.get("job") not in jobs:
            raise ValueError(f"schedules 指向不存在的 job：{entry.get('job')!r}")
        if int(entry.get("every_seconds", 0)) < 30:
            raise ValueError("every_seconds 不可小於 30 秒")
    return config


def _read_token(token_path: str) -> str:
    env_token = os.getenv("LUNORA_OPS_TOKEN", "").strip()
    if env_token:
        return env_token
    path = _expand(token_path)
    if path.exists():
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    path.write_text(token + "\n", encoding="utf-8")
    os.chmod(path, 0o600)
    logger.info("已建立本機 ops token：%s（不要在聊天貼出）", path)
    return token


def run_job(name: str, spec: dict[str, Any]) -> dict[str, Any]:
    """執行單一 allowlisted 工作，回傳可序列化的結果。"""
    started = time.time()
    try:
        kind = spec.get("kind")
        if kind == "http":
            req = urllib.request.Request(
                spec["url"],
                headers={"User-Agent": "lunora-ops-runner/1.0"},
            )
            with urllib.request.urlopen(req, timeout=float(spec.get("timeout", 10))) as resp:
                body = resp.read(int(spec.get("max_bytes", 4000))).decode("utf-8", "replace")
                result = {
                    "ok": 200 <= int(resp.status) < 400,
                    "status": int(resp.status),
                    "body": body[:2000],
                }
        elif kind == "sqlite_read":
            db_path = _expand(spec["db"])
            if not db_path.exists():
                raise FileNotFoundError(f"DB 不存在：{db_path}")
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
            conn.row_factory = sqlite3.Row
            try:
                rows = [dict(row) for row in conn.execute(spec["query"]).fetchmany(int(spec.get("limit", 20)))]
            finally:
                conn.close()
            result = {"ok": True, "count": len(rows), "rows": rows}
        elif kind == "telegram_audit":
            script = _expand(spec["script"])
            if not script.exists():
                raise FileNotFoundError(f"script 不存在：{script}")
            proc = subprocess.run(
                [sys.executable, str(script), "audit"],
                capture_output=True,
                text=True,
                timeout=float(spec.get("timeout", 30)),
                check=False,
            )
            result = {
                "ok": proc.returncode == 0,
                "returncode": proc.returncode,
                "stdout": (proc.stdout or "")[-2000:].strip(),
                "stderr": (proc.stderr or "")[-500:].strip(),
            }
        else:  # pragma: no cover - load_config 已擋住
            raise ValueError(f"不支援的 kind：{kind}")
    except Exception as exc:
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    result["job"] = name
    result["duration_ms"] = int((time.time() - started) * 1000)
    result["ran_at"] = int(time.time())
    return result


class JobStore:
    def __init__(self, config: dict[str, Any]):
        self.config = config
        self.jobs = config["jobs"]
        self.lock = threading.Lock()
        self.last: dict[str, dict[str, Any]] = {}
        self.history: list[dict[str, Any]] = []

    def run(self, name: str) -> dict[str, Any]:
        if name not in self.jobs:
            return {"ok": False, "job": name, "error": "unknown job"}
        result = run_job(name, self.jobs[name])
        with self.lock:
            self.last[name] = result
            self.history.append(result)
            del self.history[:-RESULT_HISTORY]
        level = logging.INFO if result.get("ok") else logging.WARNING
        logger.log(level, "job=%s ok=%s duration_ms=%s", name, result.get("ok"), result.get("duration_ms"))
        return result

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {"jobs": sorted(self.jobs), "last": dict(self.last)}


def _scheduler(store: JobStore, stop: threading.Event):
    entries = store.config.get("schedules") or []
    next_run = {id(entry): time.time() for entry in entries}
    while not stop.is_set():
        now = time.time()
        for entry in entries:
            if now >= next_run[id(entry)]:
                store.run(entry["job"])
                next_run[id(entry)] = now + int(entry["every_seconds"])
        stop.wait(1.0)


def make_handler(store: JobStore, token: str):
    class Handler(BaseHTTPRequestHandler):
        server_version = "LunoraOpsRunner/1.0"

        def log_message(self, fmt, *args):  # noqa: D401 - 靜音預設 access log
            logger.debug("http %s", fmt % args)

        def _json(self, status: int, payload: dict[str, Any]):
            body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self) -> bool:
            header = self.headers.get("Authorization", "")
            if not header.startswith("Bearer "):
                return False
            return hmac.compare_digest(header[7:].strip(), token)

        def do_GET(self):  # noqa: N802
            if self.path == "/health":
                self._json(200, {"ok": True, "ts": int(time.time()), "jobs": sorted(store.jobs)})
                return
            if self.path == "/status":
                if not self._authorized():
                    self._json(401, {"ok": False, "error": "unauthorized"})
                    return
                self._json(200, store.snapshot())
                return
            self._json(404, {"ok": False, "error": "not found"})

        def do_POST(self):  # noqa: N802
            if not self._authorized():
                self._json(401, {"ok": False, "error": "unauthorized"})
                return
            if not self.path.startswith("/run/"):
                self._json(404, {"ok": False, "error": "not found"})
                return
            name = self.path[len("/run/"):].split("?", 1)[0].strip()
            self._json(200, store.run(name))

    return Handler


def serve(config: dict[str, Any], token_path: str = DEFAULT_TOKEN_PATH, token: str | None = None):
    logging.basicConfig(
        level=os.getenv("LUNORA_OPS_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    store = JobStore(config)
    token = token or _read_token(token_path)
    bind = config.get("bind", "127.0.0.1")
    port = int(config.get("port", 8787))
    server = ThreadingHTTPServer((bind, port), make_handler(store, token))
    stop = threading.Event()
    thread = threading.Thread(target=_scheduler, args=(store, stop), daemon=True, name="ops-scheduler")
    thread.start()
    logger.info("ops runner listening on http://%s:%s（token 不顯示）", bind, port)
    try:
        server.serve_forever()
    finally:
        stop.set()
        server.server_close()


def main(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(description="Lunora lightweight ops runner")
    parser.add_argument("--config", default="ops/runner/jobs.json")
    parser.add_argument("--token-path", default=DEFAULT_TOKEN_PATH)
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args(argv)
    config = load_config(args.config)
    if args.port:
        config["port"] = args.port
    serve(config, token_path=args.token_path)


if __name__ == "__main__":
    main()

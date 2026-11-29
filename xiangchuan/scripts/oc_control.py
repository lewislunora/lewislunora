#!/usr/bin/env python3
"""OpenCode 控制台同步器：把 Render DB 裡的部署請求套用到兩站共用的靜態設定。

資料流：
  控制台 → /api/site-settings → Render DB
        → scheduler/_dump_to_json → docs/data/db_backup.json（Backup Bot 自動 push）
        → 本腳本讀 origin/main 上的快照 → docs/data/site-config.json
          + docs/data/control-status.json → push → 兩站同時更新

安全性：用暫存 index + git plumbing 產生 commit，不 pull / rebase，
因此不會動到使用者目前的工作區或與 Backup Bot 的 db_backup.json 衝突。
只使用 Python 標準庫。同一個 deploy_id 只會套用一次。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
BACKUP = "docs/data/db_backup.json"
CONFIG = "docs/data/site-config.json"
STATUS = "docs/data/control-status.json"
LOCAL_CONFIG = REPO / CONFIG
LOCAL_STATUS = REPO / STATUS

DEFAULT_CONFIG: dict[str, Any] = {
    "version": 1,
    "announcement": "🕐 先把下面的客服玩一玩 · 真的會回你",
    "hero_line1": "員工下班了，客戶沒下班",
    "hero_line2": "AI 幫你值這班機",
    "hero_desc": "我是 <b>Lewis Lunora</b> — 10+ 年 DevOps 架構師 × AI 整合。",
    "character_intro": "輸入一個名字，馬上知道你今天是什麼角色。",
    "showcase_captions": [
        "你以為，深夜的店，關了。",
        "但客人還在打字。",
        "凌晨兩點，有一台 AI，替他回了這一班機。",
        "天亮，訂單已經坐在桌上。",
        "他不知道，是它值了夜班。",
        "員工下班了，客戶沒下班。",
    ],
    "share_text": "《凌晨兩點的情書》👉 https://lewislunora.onrender.com/showcase.html",
    "footer_copy": "© 2026 翔川 Neo｜曜科技",
}

ALLOWED_KEYS = set(DEFAULT_CONFIG)


def run(
    args: list[str],
    *,
    input_text: str | None = None,
    env: dict[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        args,
        cwd=str(REPO),
        input=input_text,
        capture_output=True,
        text=True,
        timeout=180,
        env=env,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"指令失敗: {' '.join(args)}\n{proc.stdout.strip()}\n{proc.stderr.strip()}"
        )
    return proc


def _setting(rows: list[dict[str, Any]], key: str) -> dict[str, Any] | None:
    for row in rows:
        if row.get("key") != key:
            continue
        raw = row.get("value")
        if not raw:
            return None
        try:
            value = json.loads(raw)
        except (TypeError, ValueError):
            return None
        return value if isinstance(value, dict) else None
    return None


def build_config(incoming: dict[str, Any]) -> dict[str, Any]:
    """只接受白名欄位，缺的用預設值補齊，避免控制台誤刪整個設定檔。"""
    result = json.loads(json.dumps(DEFAULT_CONFIG))  # deep copy
    for key, value in incoming.items():
        if key not in ALLOWED_KEYS or key == "version":
            continue
        if isinstance(value, str):
            value = value.strip()
        result[key] = value
    captions = result.get("showcase_captions")
    if not isinstance(captions, list):
        captions = list(DEFAULT_CONFIG["showcase_captions"])
    result["showcase_captions"] = [str(x).strip() for x in captions if str(x).strip()][:12]
    result["version"] = 1
    return result


def load_status() -> dict[str, Any]:
    if not LOCAL_STATUS.exists():
        return {}
    try:
        return json.loads(LOCAL_STATUS.read_text("utf-8"))
    except (ValueError, OSError):
        return {}


def read_request(*, use_origin: bool = True) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """優先讀 origin/main 上的快照（Backup Bot 剛推的），失敗時退回本機檔案。"""
    raw = ""
    if use_origin:
        proc = run(["git", "show", f"origin/main:{BACKUP}"], check=False)
        if proc.returncode == 0:
            raw = proc.stdout
    if not raw:
        path = REPO / BACKUP
        if not path.exists():
            raise RuntimeError(f"找不到 DB 快照: {path}")
        raw = path.read_text("utf-8")
    data = json.loads(raw)
    rows = data.get("site_settings") or []
    return _setting(rows, "control_deploy"), _setting(rows, "control_static")


def render(deploy: dict[str, Any], static: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    cfg = build_config(static)
    note = str(deploy.get("note") or "管理員")
    status = {
        "deploy_id": deploy.get("id"),
        "applied_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "requested_at": deploy.get("requested_at"),
        "note": note,
        "state": "done",
        "sites": {
            "render": "https://lewislunora.onrender.com/showcase.html",
            "github": "https://lewislunora.github.io/lewislunora/showcase.html",
        },
    }
    config_text = json.dumps(cfg, ensure_ascii=False, indent=2) + "\n"
    status_text = json.dumps(status, ensure_ascii=False, indent=2) + "\n"
    return config_text, status_text, status


def write_local(config_text: str, status_text: str) -> None:
    for path, text in ((LOCAL_CONFIG, config_text), (LOCAL_STATUS, status_text)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, "utf-8")


def push_files(config_text: str, status_text: str, deploy_id: Any) -> str:
    """在暫存 index 上以 origin/main 為父節點建立 commit 並推送，不動工作區。"""
    origin = run(["git", "rev-parse", "origin/main"]).stdout.strip()
    head = run(["git", "rev-parse", "HEAD"], check=False).stdout.strip()

    def blob(text: str) -> str:
        return run(["git", "hash-object", "-w", "--stdin"], input_text=text).stdout.strip()

    config_blob = blob(config_text)
    status_blob = blob(status_text)

    with tempfile.NamedTemporaryFile(prefix="oc-control-index-", delete=False) as fh:
        index_path = Path(fh.name)
    try:
        env = dict(os.environ, GIT_INDEX_FILE=str(index_path))
        run(["git", "read-tree", origin], env=env)
        for sha, rel in ((config_blob, CONFIG), (status_blob, STATUS)):
            run(["git", "update-index", "--add", "--cacheinfo", f"100644,{sha},{rel}"], env=env)
        tree = run(["git", "write-tree"], env=env).stdout.strip()
    finally:
        index_path.unlink(missing_ok=True)

    commit = run(
        [
            "git",
            "commit-tree",
            tree,
            "-p",
            origin,
            "-m",
            f"control: apply site config deploy {deploy_id}",
        ]
    ).stdout.strip()
    run(["git", "push", "origin", f"{commit}:refs/heads/main"])

    # 本機沒有額外 commit 時，把分支指標同步過去，讓 git status 保持乾淨。
    if head == origin:
        run(["git", "update-ref", "refs/heads/main", commit])
    return commit[:7]


def main() -> int:
    parser = argparse.ArgumentParser(description="翔川雙站控制台同步器")
    parser.add_argument("--dry-run", action="store_true", help="只檢查，不寫檔不推送")
    parser.add_argument("--local-backup", action="store_true", help="讀本機快照而非 origin/main")
    args = parser.parse_args()

    run(["git", "fetch", "origin", "main"])

    deploy, static = read_request(use_origin=not args.local_backup)
    if not deploy or not deploy.get("id"):
        print("沒有待處理的部署請求。")
        return 0
    if not static:
        print("⚠️ 有部署請求但找不到 control_static 設定，略過。")
        return 0

    last = load_status().get("deploy_id")
    if last == deploy["id"]:
        print(f"部署 {deploy['id']} 已套用過，略過。")
        return 0
    config_text, status_text, status = render(deploy, static)
    if args.dry_run:
        print(f"[dry-run] 將部署 {deploy['id']}：{len(json.loads(config_text)['showcase_captions'])} 格字幕")
        return 0

    write_local(config_text, status_text)
    commit = push_files(config_text, status_text, deploy["id"])
    print(
        f"✅ 已部署 {deploy['id']} ({commit})\n"
        f"   Render  : {status['sites']['render']}\n"
        f"   GH Pages: {status['sites']['github']}"
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 - CLI 需要清楚顯示任何失敗
        print(f"❌ 同步失敗: {exc}", file=sys.stderr)
        sys.exit(1)

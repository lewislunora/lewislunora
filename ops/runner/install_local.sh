#!/usr/bin/env bash
set -euo pipefail

# 安裝輕量 ops runner 到使用者目錄並用 launchd 常駐。
# 不需 sudo、不裝 Docker/Node、不改系統設定。

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
SRC="$REPO_ROOT/xiangchuan/marketing_system/ops_runner.py"
TARGET="$HOME/.local/share/lunora/ops-runner"
TOKEN_PATH="$HOME/.config/lunora/ops_token"
PLIST="$HOME/Library/LaunchAgents/com.lunora.ops-runner.plist"
PYTHON="$(command -v python3)"

if [[ ! -f "$SRC" ]]; then
  echo "找不到 $SRC" >&2
  exit 1
fi

mkdir -p "$TARGET/logs" "$(dirname "$TOKEN_PATH")" "$(dirname "$PLIST")"
cp "$SRC" "$TARGET/ops_runner.py"
if [[ ! -f "$TARGET/jobs.json" ]]; then
  cp "$SCRIPT_DIR/jobs.example.json" "$TARGET/jobs.json"
fi
chmod 700 "$TARGET"
chmod 600 "$TARGET/jobs.json"

# 若本機 DB 已存在但還沒有 ops_requests（新功能上線前），補建空表；不動其他資料。
DB_PATH="$HOME/Downloads/lewislunora/xiangchuan/marketing_system/data/marketing.db"
if [[ -f "$DB_PATH" ]]; then
  "$PYTHON" - "$DB_PATH" <<'PY'
import sqlite3
import sys
conn = sqlite3.connect(sys.argv[1])
try:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS ops_requests ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " chat_id TEXT DEFAULT '',"
        " action TEXT DEFAULT '',"
        " target TEXT DEFAULT '',"
        " note TEXT DEFAULT '',"
        " status TEXT DEFAULT 'pending',"
        " created_at TEXT DEFAULT (datetime('now'))"
        ")"
    )
    conn.commit()
finally:
    conn.close()
PY
fi

# 產生本機 API token（只寫在本機，不印出）
if [[ ! -s "$TOKEN_PATH" ]]; then
  "$PYTHON" - <<'PY'
import secrets
from pathlib import Path
p = Path.home() / ".config/lunora/ops_token"
p.parent.mkdir(parents=True, exist_ok=True)
p.write_text(secrets.token_urlsafe(32) + "\n")
p.chmod(0o600)
PY
  echo "已建立本機 token：$TOKEN_PATH"
fi

cat > "$PLIST" << PLIST_EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.lunora.ops-runner</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON}</string>
    <string>${TARGET}/ops_runner.py</string>
    <string>--config</string>
    <string>${TARGET}/jobs.json</string>
    <string>--token-path</string>
    <string>${TOKEN_PATH}</string>
  </array>
  <key>WorkingDirectory</key><string>${TARGET}</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>${TARGET}/logs/stdout.log</string>
  <key>StandardErrorPath</key><string>${TARGET}/logs/stderr.log</string>
</dict>
</plist>
PLIST_EOF

launchctl bootout "gui/$(id -u)" "$PLIST" >/dev/null 2>&1 || true
launchctl bootstrap "gui/$(id -u)" "$PLIST" 2>/dev/null || launchctl load -w "$PLIST"

sleep 1
PORT="$("$PYTHON" -c 'import json,sys;print(json.load(open(sys.argv[1])).get("port",8787))' "$TARGET/jobs.json")"
if curl -fsS "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1; then
  echo "ops runner 已啟動：http://127.0.0.1:${PORT}/health"
else
  echo "ops runner 尚未回應，請看 $TARGET/logs/stderr.log" >&2
  exit 1
fi

echo "查狀態：$SCRIPT_DIR/status.sh"
echo "手動執行：$SCRIPT_DIR/run_job.sh site_health"
echo "停止：$SCRIPT_DIR/uninstall_local.sh"

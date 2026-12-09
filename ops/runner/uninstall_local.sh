#!/usr/bin/env bash
set -euo pipefail

PLIST="$HOME/Library/LaunchAgents/com.lunora.ops-runner.plist"

if [[ -f "$PLIST" ]]; then
  launchctl bootout "gui/$(id -u)" "$PLIST" >/dev/null 2>&1 || launchctl unload -w "$PLIST" >/dev/null 2>&1 || true
  rm -f "$PLIST"
  echo "已移除 launchd 服務：com.lunora.ops-runner"
else
  echo "launchd 服務不存在，略過。"
fi

echo "程式與 log 仍保留在 ~/.local/share/lunora/ops-runner（可自行刪除）。"
echo "token 仍在 ~/.config/lunora/ops_token（可自行刪除）。"

#!/usr/bin/env bash
set -euo pipefail

# 方案A（免費）：手機 -> (Tailscale) -> Mac SSH/tmux + 本機 AI CLI
# 不會寫入任何密鑰，不會自動開啟遠端登入（需要你在系統設定手動開）。

ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
SESSION="${LUNORA_TMUX_SESSION:-lunora-ops}"

echo "== Lunora mobile ChatOps (free) =="
echo "repo: $ROOT"
echo

echo "[1/6] SSH 服務"
if nc -G 2 -z localhost 22 >/dev/null 2>&1; then
  echo "  OK: localhost:22 已開"
else
  echo "  TODO: macOS 系統設定 > 一般 > 共享 > 遠端登入(或遠端管理/SSH) 開啟"
fi

echo "[2/6] Tailscale"
if command -v tailscale >/dev/null 2>&1; then
  tailscale status 2>/dev/null | head -5 || echo "  TODO: 請在 Tailscale app 登入同一帳號（Mac+iPhone）"
else
  echo "  TODO: brew install --cask tailscale-app  (免費個人用)"
fi

echo "[3/6] tmux"
if command -v tmux >/dev/null 2>&1; then
  echo "  OK: $(tmux -V)"
else
  echo "  TODO: brew install tmux"
fi

echo "[4/6] AI CLI"
if command -v opencode >/dev/null 2>&1; then echo "  OK: opencode $(opencode --version 2>/dev/null | tail -1)"; else echo "  TODO: install opencode"; fi
if command -v aider >/dev/null 2>&1; then echo "  OK: aider $(aider --version 2>/dev/null | tail -1)"; else echo "  TODO: uv tool install --python 3.12 aider-chat"; fi

echo "[5/6] 建議的手機 SSH 指令（Termius）"
USER_NAME="$(whoami)"
TS_IP="$(tailscale ip -4 2>/dev/null | head -1 || true)"
LAN_IP="$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || true)"
echo "  user: $USER_NAME"
echo "  tailscale ip: ${TS_IP:-<登入 Tailscale 後會出現>}"
echo "  lan ip: ${LAN_IP:-<同 Wi-Fi 才能用>}"
echo "  command: ssh ${USER_NAME}@${TS_IP:-<tailscale-ip>} -t 'tmux attach -t ${SESSION} || tmux new -s ${SESSION}'"

echo "[6/6] 啟動/附加本機 tmux session（可選）"
if [[ "${1:-}" == "--start" ]]; then
  if ! command -v tmux >/dev/null 2>&1; then echo "tmux not installed"; exit 1; fi
  if tmux has-session -t "$SESSION" 2>/dev/null; then
    echo "  session exists: $SESSION"
  else
    tmux new-session -d -s "$SESSION" -c "$ROOT"
    echo "  created: $SESSION"
  fi
  echo "  attach: tmux attach -t $SESSION"
else
  echo "  run: $0 --start"
fi

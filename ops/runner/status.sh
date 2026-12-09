#!/usr/bin/env bash
set -euo pipefail
TOKEN_FILE="${LUNORA_OPS_TOKEN_FILE:-$HOME/.config/lunora/ops_token}"
PORT="${LUNORA_OPS_PORT:-8787}"
curl -fsS "http://127.0.0.1:${PORT}/status" \
  -H "Authorization: Bearer $(cat "$TOKEN_FILE")"
echo

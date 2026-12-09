#!/usr/bin/env bash
set -euo pipefail
JOB="${1:?用法: run_job.sh <job_name>}"
TOKEN_FILE="${LUNORA_OPS_TOKEN_FILE:-$HOME/.config/lunora/ops_token}"
PORT="${LUNORA_OPS_PORT:-8787}"
curl -fsS -X POST "http://127.0.0.1:${PORT}/run/${JOB}" \
  -H "Authorization: Bearer $(cat "$TOKEN_FILE")"
echo

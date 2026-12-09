# 輕量本機 Ops Runner（免費、低資源）

這是 n8n 的轻量替代：只用 Python 標準庫，適合 8GB RAM / 無 Docker 的 Mac。

## 已實作
- allowlist 工作種類：`http`、`sqlite_read`、`telegram_audit`
- 只綁 `127.0.0.1`，`POST /run/<job>` 需 Bearer token
- token 自動產生在 `~/.config/lunora/ops_token`（600），不寫入 log、不印出
- 內建排程：每 5 分鐘 site health、每小時 status、每 10 分鐘 pending WAF 工單、每日 Telegram 稽核
- launchd 常駐（登入後自動啟動）

## 安裝（已可重跑）
```bash
bash ops/runner/install_local.sh
```

安裝位置：
- 程式與設定：`~/.local/share/lunora/ops-runner/`
- token：`~/.config/lunora/ops_token`
- launchd：`~/Library/LaunchAgents/com.lunora.ops-runner.plist`
- log：`~/.local/share/lunora/ops-runner/logs/`

## 使用
```bash
bash ops/runner/status.sh                 # 最近結果
bash ops/runner/run_job.sh site_health    # 立即執行
bash ops/runner/run_job.sh waf_pending
bash ops/runner/run_job.sh telegram_audit
curl -s http://127.0.0.1:8787/health      # 免驗證健康檢查
```

## 修改排程/工作
編輯 `~/.local/share/lunora/ops-runner/jobs.json` 後重跑 install：
```bash
bash ops/runner/install_local.sh
```
只允許 `kind` 為 `http` / `sqlite_read` / `telegram_audit`；`sqlite_read` 只接受 `SELECT`/`WITH`。故意不支援任意 shell。

## 移除
```bash
bash ops/runner/uninstall_local.sh
```

## 為什麼不用 n8n
n8n 需要 Docker/Colima（記憶體與磁碟較重）。本機只有 8GB RAM，先用輕量 runner 覆蓋固定需求；`ops/n8n/` 仍保留範本，要用再啟動。

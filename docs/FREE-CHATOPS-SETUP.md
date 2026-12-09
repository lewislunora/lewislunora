# 免費 ChatOps / 手機控制方案（A/B/C）

目標：不用付費 SaaS，也能用手機控 Mac、用 Telegram/LINE 查狀態、做安全的 DevOps 工單流程。

## 方案 A（手機 -> Mac，免費，建議先做）

**已可立即用（本機已有）**
- `opencode` 已安裝
- `aider` 已安裝
- `cloudflared` / `ngrok` 已安裝（備用）
- 腳本：`xiangchuan/marketing_system/scripts/mobile_chatops_setup.sh`

**你需要手動做（需要 macOS UI / 登入）**
1. Mac 開 SSH：`系統設定 > 一般 > 共享 > 遠端登入` 打開（只允許你的帳號）。
2. 安裝 Tailscale（免費個人版）並在 Mac + iPhone 登同一帳號：
   - `brew install --cask tailscale-app`
3. iPhone 安裝 `Termius`（免費可用 SSH）。
4. Termius 新增 Host：
   - Host = Mac 的 Tailscale IP（`tailscale ip -4`）
   - User = 你的 Mac 帳號
   - Auth = SSH key（建議）或密碼
5. 連線後執行：
   ```bash
   tmux attach -t lunora-ops || tmux new -s lunora-ops
   cd ~/Downloads/lewislunora
   opencode   # 或 aider
   ```

本機檢查：
```bash
bash xiangchuan/marketing_system/scripts/mobile_chatops_setup.sh
bash xiangchuan/marketing_system/scripts/mobile_chatops_setup.sh --start
```

## 方案 B（Telegram / LINE ChatOps，免費）

已在 repo 實作（安全預設）：
- Telegram 管理指令（僅 admin chat）：`/status` `/audit` `/seo` `/waf_request` `/waf_list` `/help`
- `/waf_request allow|block <IP> [原因]` **只建工單，不會直接改 Cloudflare**
- LINE webhook：`POST /api/line/webhook`（需 `LINE_CHANNEL_SECRET` 驗簽；只回應 `LINE_ADMIN_USER_ID` 的 slash 指令）
- 所有出站訊息仍經 content_guard 審核。

必要 env（Render/本機）：
- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_WEBHOOK_SECRET`
- `TELEGRAM_ADMIN_CHAT_IDS=626453598`（可選，預設含 notify chat）
- `LINE_CHANNEL_SECRET`（要接 LINE 才設）
- `LINE_CHANNEL_ACCESS_TOKEN`（要接 LINE 才設）
- `LINE_ADMIN_USER_ID`（要接 LINE 才設）

## 方案 C（DevOps 自動化，免費/自架）

### C1. n8n 自架（免費）
```bash
cd ops/n8n
cp .env.example .env   # 自己填，本檔不提交真實密鑰
docker compose up -d
```
預設只綁 `127.0.0.1:5678`。手機要連可用 Tailscale 或 Cloudflare Tunnel（需你自己登入）。

### C2. Cloudflare Tunnel（免費方案可用於臨時暴露）
本機已有 `cloudflared`。正式使用需你自己的 Cloudflare 帳號登入：
```bash
cloudflared tunnel login
cloudflared tunnel create lunora-ops
```
臨時測試（不建帳號資產設定時再評估）：`cloudflared tunnel --url http://localhost:5678`

### C3. WAF/Cloudflare 變更原則
- Bot 只收需求單（`ops_requests`）
- 真正 Cloudflare 變更由你本機用已授權的 `wrangler`/API 執行（不把 CF token 放 bot）

## 安全注意
- 不要把 token/API key 貼到聊天。
- 之前若有在聊天曝光 Render API key / webhook secret：請到 Render/Telegram 立即 rotate/revoke（新 secret 已在用，但舊的仍應作廢）。
- `TELEGRAM_PUSH_CHAT_IDS` 目前未設；排程推播目標需你確認後再設定。

---

## 本機已實作（2026-12-09）

- 方案 A：`tmux` session `lunora-ops` 已建立；`opencode`、`aider` 已可用；SSH/Tailscale 仍需你開 UI/登入。
- 方案 C：已安裝輕量 ops runner（launchd 常駐，`127.0.0.1:8787`），不需 Docker。
  - `bash ops/runner/status.sh`
  - `bash ops/runner/run_job.sh site_health`
  - 說明：`ops/runner/README.md`
- n8n 範本保留在 `ops/n8n/`，資源足夠或想用視覺化流程再啟動。

# 發文資安審核與防詐（Content Guard）

最後更新：2026-12-06

這份文件說明兩件事：

1. 為什麼 `curl .../bot<BOT_TOKEN>/getMe` 會回 404，以及正確的 Telegram 操作方式。
2. 所有對外發文（Telegram / Bluesky / Threads / 官網動態 / AI 回覆）如何先過資安與防詐審核。

---

## 1. Telegram 404 的原因

```bash
curl -s "https://api.telegram.org/bot<BOT_TOKEN>/getMe"
```

`<BOT_TOKEN>` 是文件裡的**佔位符**，不是真 token。這行會把字面上的
`<BOT_TOKEN>` 送給 Telegram，所以回：

```json
{"ok": false, "error_code": 404, "description": "Not Found"}
```

另外，Telegram 對「格式不對／不存在的 token」也是回 404，不是 401，
所以不能只用 404 判斷 token 過期。

不要把真 token 貼在命令列，它會留在：

- shell history（`~/.zsh_history`）
- 終端機 scrollback
- 截圖、共用的 log

### 正確做法

在 `xiangchuan` 目錄執行：

```bash
python3 marketing_system/scripts/telegram_admin.py me
python3 marketing_system/scripts/telegram_admin.py webhook
python3 marketing_system/scripts/telegram_admin.py updates
python3 marketing_system/scripts/telegram_admin.py audit
```

腳本會從環境變數或 `marketing_system/.env` 讀 `TELEGRAM_BOT_TOKEN`，
不會把 token 印出來。

若 token 曾經外流（貼到聊天、commit、公開 log），到
[@BotFather](https://t.me/BotFather) → `/revoke` 換一組，並更新：

- 本機 `marketing_system/.env`
- Render 環境變數 `TELEGRAM_BOT_TOKEN`
- GitHub Secrets（如果有用到）

### Render 正式站檢查

```bash
curl -s https://lewislunora.onrender.com/api/status | jq '.telegram_bot_token_set'
```

回 `false` 表示 Render 沒有 `TELEGRAM_BOT_TOKEN`，此時：

- bot 本身仍可用（本機 token 有效）
- 但正式站不會回覆 Telegram 訊息，webhook 也不會註冊

到 Render Dashboard → `neo-marketing-system` → Environment 補上：

| 變數 | 用途 |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | bot token（必填） |
| `TELEGRAM_WEBHOOK_SECRET` | webhook 驗證字串，有設才會自動註冊 webhook |
| `TELEGRAM_PUSH_CHAT_IDS` | 排程／免費管道推播目標（逗號分隔，未填就不推） |
| `TELEGRAM_INTERNAL_CHAT_IDS` | 內部群，預設 `-1003739611959,626453598` |
| `TELEGRAM_LINKED_CHANNEL_IDS` | 連動頻道，預設 `-1003937328575` |

儲存後重新部署，再確認：

```bash
python3 marketing_system/scripts/telegram_admin.py webhook
```

`url` 應該變成 `https://lewislunora.onrender.com/api/telegram/webhook`。若仍是
`(empty)`，先看 Render log 有沒有 `setWebhook` 失敗訊息。

---

## 2. 群組盤點與清理

```bash
# 只預覽，不改任何東西
python3 marketing_system/scripts/telegram_admin.py purge

# 真的刪除 DB 裡的無效／重複群組紀錄
python3 marketing_system/scripts/telegram_admin.py purge --apply

# 額外讓 bot 退出標題像詐騙的群組
python3 marketing_system/scripts/telegram_admin.py purge --apply --leave-risky
```

保護規則：

- `TELEGRAM_INTERNAL_CHAT_IDS`、`TELEGRAM_LINKED_CHANNEL_IDS` 內的 chat 不會被退出。
- 標題含 `lewislunora` 的公開頻道不會被退出。
- 重複的 chat_id 只保留最舊一筆 DB 紀錄。
- `getChat` 回 `chat not found` 的紀錄會被視為無效並刪除。

> 注意：Bot API 只能刪除自己送出、且還在 48 小時內的訊息，且需要訊息 id。
> 本專案沒有保存所有歷史訊息 id，所以「下架舊貼文」只能在 Telegram App
> 手動刪除；這支工具負責的是「不再發到有問題的群組」與「清掉無效設定」。

2026-12-06 實際盤點結果：

- bot：`@ailunora_bot`（id `8653211794`）
- webhook：空（正常，改用 polling／手動）
- DB 原有 5 筆 `telegram_chat`：
  - `-999888777`（Test）×2 → `chat not found`，已刪除
  - `-1003937328575` 公開頻道 `@lewislunora` → 保留
  - `-1003739611959` 內部超級群 → 保留（重複的一筆已刪除）
- 沒有發現標題含賭博／投資／借貸等關鍵字的群組，因此沒有執行 `leaveChat`。

---

## 3. 內容審核（content_guard）

程式：`xiangchuan/marketing_system/services/content_guard.py`

每次發文前會檢查：

| 類別 | 例子 |
| --- | --- |
| 賭博／博彩 | BETLY、娛樂城、百家樂、運彩、首儲送 |
| 投資詐騙 | 保證獲利、帶單、飆股、零風險 |
| 加密詐騙 | 空投領取、私鑰、助記詞、連接錢包 |
| 借貸詐騙 | 免保人、當日撥款、身分證借款 |
| 釣魚／假客服 | 帳號異常、重新驗證、官方客服加 LINE |
| 成人／個資 | 外約、包養、查個資、定位找人 |
| 憑證外洩 | Telegram token、GitHub token、`sk-...`、私鑰 |
| 站外導流 | 短網址，或站外連結搭配優惠碼／限時話術 |

允許清單預設包含自家網域與常用平台：

```
lewislunora.com, lewislunora.onrender.com, lewislunora.github.io,
github.com, t.me, bsky.app, threads.net, instagram.com, facebook.com, line.me
```

可用環境變數調整：

```bash
CONTENT_GUARD_MODE=block        # block（預設）| warn | off
CONTENT_GUARD_ALLOW_DOMAINS=example.org,cdn.example.com
```

- `block`：命中就不送出。
- `warn`：只記錄與告警，仍然送出（`would_block=true`）。
- `off`：完全停用（不建議）。

### 已接入的發文路徑

| 路徑 | 檔案 |
| --- | --- |
| Telegram 廣播 `/api/telegram/broadcast` | `api/server.py` |
| 立即發佈 `/api/content/{id}/publish` | `api/server.py` |
| Threads 促銷 `/api/auto-promote/post/{id}` | `api/server.py` |
| Threads 促銷生成 `/api/auto-promote` | `api/server.py` |
| 短文同步 `/api/short-content/publish/{id}` | `api/server.py` |
| 排程發佈 `scheduler._publish` | `scheduler.py` |
| 免費管道 `channels.push_telegram` / `push_bluesky` | `services/channels.py` |
| 短文自動發布 `_publish_to_platforms` | `services/short_content.py` |
| AI 動態／聚落／私訊 | `services/ai_social.py` |
| Telegram bot 即時回覆 | `api/server.py`（`telegram_webhook`） |

審核結果寫入 `content_reviews` 表：

```
source, platform, target, text_hash, preview,
allowed, blocked, score, categories, reasons, mode, created_at
```

只存前 240 字預覽與 hash，不存完整長文。

### 手動檢查與查詢

需要管理員登入 cookie：

```bash
# 檢查一段文字
curl -s -X POST https://lewislunora.onrender.com/api/security/content-check \
  -H 'Content-Type: application/json' \
  -H 'Cookie: token=<ADMIN_TOKEN>' \
  -d '{"text":"BETLY 新戶輸入 BETLY50 領 $50 https://betly.to/x"}'

# 最近 50 筆審核紀錄
curl -s "https://lewislunora.onrender.com/api/security/content-reviews?limit=50" \
  -H 'Cookie: token=<ADMIN_TOKEN>'
```

### 測試

```bash
cd xiangchuan
python -m pytest marketing_system/tests/test_content_guard.py -q
python -m pytest marketing_system/tests -q
```

---

## 4. 操作建議

1. **Bot token 只在 `.env` 與 Render 環境變數**，不要貼進聊天或 commit。
2. 新群組要發文前，先跑 `telegram_admin.py audit` 確認 chat_id 正確。
3. 定期看 `/api/security/content-reviews`，如果有 `blocked=1` 表示有內容被擋，
   可依 `reasons` 調整文案或允許網域。
4. 若遇到誤擋，先把 `CONTENT_GUARD_MODE=warn` 觀察一天，確認原因後再修正規則，
   不要直接改成 `off`。

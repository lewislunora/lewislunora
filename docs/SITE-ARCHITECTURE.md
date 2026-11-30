# 翔川 Neo｜雙站合一架構

兩網址共用同一套帳號、同一份資料，但角色不同：

| 網址 | 角色 | 能做什麼 |
|---|---|---|
| `https://lewislunora.onrender.com/` | **主站／前台／唯一 API + DB** | 所有公開頁面、註冊登入、讀寫、排程、控制訊息 |
| `https://lewislunora.github.io/lewislunora/` | **副站／靜態後台 UI** | 管理後台、雙站控制台、主站內容的只讀鏡像 |

> GitHub Pages **只能放靜態檔**，不能跑 Python、不能存 DB、不能接收 OAuth callback。
> 所以它是「後台介面」，不是第二個後端伺服器。真正的 API 只有 Render 一個。

## 資料流

```
訪客 / 管理員
   │
   ├── Render 主站 ───────────► SQLite（唯一真相）
   │                              │  db_backup.json snapshot
   │                              ▼
   └── GH Pages 後台 ─Bearer─► Render API ─► GitHub repo ─► 兩站共用 site-config.json
          │
          └─ 離線時：操作暫存 localStorage，回線後 replay
```

`docs/js/site-bridge.js` 是兩站共用的串接層：

- token 存 `localStorage.neo_token`，用 `Authorization: Bearer` 送 API。**不依賴第三方 Cookie**，所以 GH Pages 後台不會再被瀏覽器擋。
- Render 休眠或短暫 503 時，寫入操作放進 `localStorage.neo_offline_queue`，網路恢復自動重送。
- 左側後台會顯示「API 連線正常／離線」。

## 登入方式（全部寫入同一個 `users` 表）

| 方式 | 狀態 | 需要的設定 |
|---|---|---|
| Email + 密碼 | 已可用 | 無 |
| Google / Gmail | 程式已備妥，待填憑證 | `GOOGLE_CLIENT_ID`、`GOOGLE_CLIENT_SECRET` |
| LINE | 程式已備妥，待填憑證 | `LINE_LOGIN_CHANNEL_ID`、`LINE_LOGIN_CHANNEL_SECRET`（**LINE Login**，不是 LINE Notify） |
| Telegram | 程式已備妥，待填憑證 | `TELEGRAM_BOT_TOKEN`、`TELEGRAM_BOT_USERNAME` |
| 世界各國手機 | 程式已備妥，待填憑證 | `SMS_PROVIDER=twilio` + `TWILIO_*`，或 `SMS_PROVIDER=webhook` + `SMS_WEBHOOK_URL` |

Callback URI 一律填 Render 網域（GH Pages 收不到）：

```
https://lewislunora.onrender.com/api/auth/oauth/google/callback
https://lewislunora.onrender.com/api/auth/oauth/line/callback
https://lewislunora.onrender.com/api/auth/telegram/callback
```

在 Render → 你的服務 → Environment 加上面變數，`sync: false` 的項目不會寫進 repo。填完不用改程式，`/api/auth/providers` 會自動列出按鈕；沒填的按鈕不會出現，也不會報錯。

### 手機號碼（OTP）

- 接受 `+886912345678`、`886912345678`、`0912345678`（後者用 `PHONE_DEFAULT_COUNTRY`，預設 `+886`）以及 `00` 前綴。
- 統一轉成 E.164（最長 15 位），存入 `users.phone_e164`，唯一索引避免重複綁定。
- 驗證碼 5 分鐘有效、最多試 5 次、60 秒才能重寄、同一 IP 每小時最多 20 則。
- 驗證碼只透過簡訊送出，API 回應永不包含驗證碼。
- 已有帳號可呼叫 `POST /api/auth/phone/link`（需登入）把手機綁到原帳號，不會另外建立使用者。
- Twilio 依簡訊計費；想換供應商只要改 `SMS_PROVIDER=webhook` 並提供 `SMS_WEBHOOK_URL`，程式碼不用動。webhook 會收到 `{to, code, message}`。

## 互相備援

| 情況 | 結果 |
|---|---|
| Render 正常 | 兩站讀寫同一份 DB，群組／文章／排程共用 |
| Render 休眠（免費方案） | GitHub Actions `keep-alive.yml` 每 10 分鐘 ping `/api/health`；冷啟動約 30–60 秒 |
| Render 短暫掛掉 | GH Pages 仍顯示靜態內容；後台寫入排隊，回線自動重送 |
| GH Pages 掛掉 | Render 主站完全不受影響 |
| DB 損毀 | `backup-db.yml` 每 30 分鐘把 snapshot 推上 GitHub，可回溯 |

## 驗收

1. `GET https://lewislunora.onrender.com/api/auth/providers` → 填了憑證的項目會出現。
2. 沒填憑證時，登入頁不會顯示「設定錯誤」，手機登入入口自動隱藏。
3. 從 GH Pages 後台登入後，重新整理仍保持登入（Bearer token，非第三方 Cookie）。
4. 把 Render 網址短暫改錯，後台操作會進佇列；改回後自動送達。
5. `pytest marketing_system/tests/test_phone_auth.py` 全綠。

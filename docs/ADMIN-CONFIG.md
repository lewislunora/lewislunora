# 站內金鑰與 Bot 內容（/admin/config.html）

控制總後台新增一頁，讓管理員不必進 Render 就能改所有 API 金鑰與 bot 文案。
入口：`https://lewislunora.onrender.com/admin/config.html`（或 master.html 右上角「🔑 金鑰與 Bot 內容」）。

## 一、先啟用金庫（只要做一次）

Render → 你的服務 → **Environment** → 新增：

| 變數 | 值 |
| --- | --- |
| `VAULT_SECRET` | 任意長字串（建議 40 字以上） |

存檔後 Render 會重新部署。`VAULT_SECRET` **設好就不要再改**：改了之後舊的密文都解不開，
金庫裡的值必須重新輸入一次。這個值也不要和其他專案共用。

沒有 `VAULT_SECRET` 時，金庫整個停用：`/admin/config.html` 只能看狀態、不能存；
網站照舊讀 Render 環境變數，不會壞。

## 二、可以編輯什麼

| 分頁 | 內容 | API |
| --- | --- | --- |
| 🔑 金鑰 | 44 個 API 金鑰／token（Google、Meta、LINE、Telegram、Groq、SMTP、備份…） | `/api/admin/vault` |
| 🤖 Bot 對話 | 預設 persona（語氣）與招呼語 | `/api/admin/bot-settings` |
| 🔔 通知模板 | 預約、留言、發案、回覆、反應、進站訊息的通知主旨與內容 | `/api/admin/notify-templates` |
| 🧩 AI 模板 | 發文／回覆用的 prompt 模板 CRUD | `/api/admin/templates` |

知識庫／FAQ 仍在舊後台「📚 知識庫」分頁編輯（Bot 分頁有直達按鈕）。

### 金鑰的優先順序

```
站內金庫（有設定時） > Render 環境變數 > 程式預設值
```

- 儲存或刪除後會**立即**套用到目前的服務行程，排程器與 connectors 也會重建。
- 刪除「站內覆寫」後，會回到 Render 環境變數的值（若環境變數也沒有，就變成未設定）。
- 只接受大寫環境變數格式的名稱；`PATH`、`PORT`、`VAULT_SECRET` 等會影響服務本身的名稱禁止修改。

### 安全設計

- 值以 Fernet（金鑰由 `VAULT_SECRET` 派生）加密後才寫進 `secret_vault` 表。
- 所有 API **只回布林與來源**（`vault` / `env`），不回值、長度或前綴；頁面上也看不到舊值。
- 備份中的金庫欄位只有密文；`secret_vault` 只進加密私有備份，不會出現在公開的 `docs/data/db_backup.json`。
- 每次新增／修改／刪除都寫 `admin_audit`（只記名稱與動作，不記值）。
- 這一頁需要管理員登入；未登入會看到登入提示，API 回 401／403。

## 三、這次一起補的安全洞

| 端點 | 之前 | 現在 |
| --- | --- | --- |
| `GET /api/site-settings/{key}` | 任何 key 都公開 | 只有 `control_static`、`monetize`、`affiliate_shop` 公開，其餘需管理員 |
| `GET /api/backup` | 匿名可觸發、含帳號憑證 | 需管理員，且不再匯出 `accounts` |
| `GET /api/notify/test` | 匿名可觸發對外通知 | 需管理員 |
| `GET /api/accounts` | 一般會員能看到平台清單 | 需管理員 |

## 四、驗證

```bash
curl -s -o /dev/null -w '%{http_code}\n' https://lewislunora.onrender.com/admin/config.html   # 200
curl -s -o /dev/null -w '%{http_code}\n' https://lewislunora.onrender.com/api/admin/vault      # 401
```

登入管理員後，`GET /api/admin/vault` 應回 `vault_enabled: true`、`counts.vault` 為目前站內覆寫數量。

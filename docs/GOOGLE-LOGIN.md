# Google 登入與管理員開通

目的：用 Google 帳號登入 `/admin/master`（控制總後台），並在**沒有任何管理員**的情況下
安全地把自己升為管理員一次。這份文件記錄實際行為與可驗證的檢查方式。

---

## 一、站上已經有什麼

| 元件 | 位置 | 說明 |
|---|---|---|
| OAuth 授權／回呼 | `GET /api/auth/oauth/google/authorize`、`/callback` | Server-side code flow，scope `openid email profile` |
| 登入方式清單 | `GET /api/auth/providers` | 只有 `GOOGLE_CLIENT_ID` **和** `GOOGLE_CLIENT_SECRET` 都有值時才會列出 `google` |
| 公開設定 | `GET /api/config` | 只回 `google_client_id`（本來就是公開資訊），不回 secret |
| 登入頁按鈕 | `docs/login.html` | 依 `/api/auth/providers` 自動產生「使用 Google 登入」 |
| 控制總後台按鈕 | `docs/admin/master.html` | 未登入時顯示「用 Google 登入」 |
| 一次性管理員開通 | `POST /api/admin/bootstrap` | 需 `ADMIN_BOOTSTRAP_TOKEN`，見第三節 |
| 授權總覽頁 | `/admin/keys.html` | 所有金鑰「有沒有設」與去哪設定；只回布林，不含值 |
| 管理員判斷 | DB `users.is_admin` | `_require_admin()` 會查這個欄位，不看 email 網域 |

流程：`master.html` → Render `/api/auth/oauth/google/authorize?next=/admin/master.html`
→ Google 選帳號 → `/api/auth/oauth/google/callback` → 設 `token` cookie → 回 `next`。

GitHub Pages 版本（`/lewislunora/admin/master.html`）會把登入導到 Render 完成，
因為 cookie 只在 Render 網域有效；登入後在 Render 後台操作。

---

## 二、設定（需要業主的 Google 帳號）

### 步驟 1：建立 OAuth 用戶端

1. <https://console.cloud.google.com/> → 建立或選擇專案
2. 「API 和服務」→「OAuth 同意畫面」
   - User type：External
   - App name、支援 email 填自己的
   - Scopes 用預設即可（`openid`、`email`、`profile`）
   - **Test users** 加入自己的 Gmail（測試模式只有清單內帳號能登入）
3. 「憑證」→ 建立憑證 → **OAuth 用戶端 ID** → 應用程式類型 **網頁應用程式**
4. 授權重新導向 URI（必須完全一致，不能有結尾斜線）：

```
https://lewislunora.onrender.com/api/auth/oauth/google/callback
```

取得 `Client ID`（`xxxx.apps.googleusercontent.com`）與 `Client secret`。

> 不需要設定「已授權的 JavaScript 來源」——本站在伺服器端完成 code 交換，沒有用 GIS 前端 SDK。

### 步驟 2：Render 環境變數

Render → 服務 `lewislunora` → Environment：

| 變數 | 值 | 必要性 |
|---|---|---|
| `GOOGLE_CLIENT_ID` | 步驟 1 的 Client ID | 必要 |
| `GOOGLE_CLIENT_SECRET` | 步驟 1 的 Client secret | 必要 |
| `ADMIN_BOOTSTRAP_TOKEN` | 自己產生，建議 32 字元以上（`openssl rand -hex 32`） | 只在需要開通管理員時 |

存檔後 Render 會自動重啟；`render.yaml` 已宣告這三個變數（`sync: false`，值只存在 Render）。

### 步驟 3：把自己升為管理員（一次性）

1. 打開 <https://lewislunora.onrender.com/admin/master>
2. 按「用 Google 登入」，選你的帳號
3. 回來後若顯示「你已登入 … 但沒有管理員權限」，在「第一次設定管理員」填入
   你的 email 與 `ADMIN_BOOTSTRAP_TOKEN` → 開通
4. 成功後回到 Render 把 `ADMIN_BOOTSTRAP_TOKEN` **刪除**

刪除後 `/api/admin/bootstrap` 會回 404（等於端點不存在），這是預期行為。

---

## 三、`POST /api/admin/bootstrap` 的行為（安全邊界）

```bash
curl -s -X POST https://lewislunora.onrender.com/api/admin/bootstrap \
  -H 'Content-Type: application/json' \
  -d '{"email":"you@gmail.com","token":"<ADMIN_BOOTSTRAP_TOKEN>"}'
```

| 情況 | 回應 |
|---|---|
| `ADMIN_BOOTSTRAP_TOKEN` 未設定 | `404`（不透露端點存在） |
| 設定碼錯誤或空白 | `403`，每次失敗都計數 |
| 同一 IP 10 次失敗 / 10 分鐘內 | `429` |
| email 不存在 | `404`，**不會建立帳號** |
| 已經是管理員 | `200`，`already: true` |
| 成功升級 | `200`，`is_admin: true`，寫入 `admin_audit`（actor=`bootstrap`） |

設計上刻意限制：只能升級「已經存在」的帳號 —— 陌生人拿到設定碼也不能憑空造管理員。

### 之後的管理員異動

- 已登入的管理員：`POST /api/admin/set-admin?email=<email>&is_admin=true`（有稽核紀錄）
- 本機（有 DB 檔時）：`python -m marketing_system.scripts.ops_rollback --grant --email <email>`
- 稽核：`GET /api/admin/audit`

---

## 四、驗證清單

```bash
# 1. client id 有沒有進到服務（空字串＝還沒設或沒重啟）
curl -s https://lewislunora.onrender.com/api/config

# 2. 登入方式清單裡有沒有 google
curl -s https://lewislunora.onrender.com/api/auth/providers

# 3. 開通端點在未設 token 時應該是 404
curl -s -o /dev/null -w '%{http_code}\n' -X POST \
  -H 'Content-Type: application/json' -d '{"email":"a@b.com","token":"x"}' \
  https://lewislunora.onrender.com/api/admin/bootstrap

# 4. 已登入後（瀏覽器帶 cookie）應回 admin: true
curl -s https://lewislunora.onrender.com/api/admin/check -b 'token=<你的 token>'
```

前端檢查：`/admin/master` 在未登入時要看到登入表單與「用 Google 登入」；
`GOOGLE_CLIENT_ID` 沒設時按鈕顯示「Google 登入尚未設定」並指出缺哪個變數。

所有金鑰的即時狀態集中在 `/admin/keys.html`（需管理員）：已設定／未設定、必要或選用、
去哪個後台設定、一鍵複製變數名稱。它只讀布林，不會回傳任何金鑰內容。

---

## 五、疑難排解

| 症狀 | 原因與處理 |
|---|---|
| `redirect_uri_mismatch` | Console 的授權重新導向 URI 與 `.../api/auth/oauth/google/callback` 不完全一致（`http`/`https`、結尾斜線、自訂網域） |
| `access_blocked` / `403: access_denied` | 同意畫面還在測試模式，登入的帳號不在 Test users；或同意畫面沒填完 |
| 按鈕一直是「Google 登入尚未設定」 | `/api/config` 的 `google_client_id` 是空的：變數沒存到正確服務，或存了但沒重啟 |
| `/api/auth/providers` 沒有 `google` | `GOOGLE_CLIENT_ID` 或 `GOOGLE_CLIENT_SECRET` 缺一個（必須兩個都有） |
| 登入成功但後台說沒有管理員權限 | 這是正確的：帳號存在但 `is_admin=0`，用第三節的一次性開通 |
| 登入後又跳回登入頁 | 瀏覽器擋第三方 cookie（用 GH Pages 開後台時常見）；請直接用 Render 網址操作 |
| GitHub Pages 按 Google 登入後停在 Render | 預期行為：cookie 只在 Render，登入完成後在 Render 後台操作 |
| 換了網域 | Google Console 的 redirect URI、`BASE_URL`、`links.json` 的 `utm.base` 都要一起改 |

---

## 六、安全注意

- `GOOGLE_CLIENT_SECRET`、`ADMIN_BOOTSTRAP_TOKEN` 只放在 Render 環境變數，**不要**寫進 repo、
  不要貼進 issue、不要放進網頁（頁面只會出現變數名稱，不會出現值）。
- OAuth 同意畫面如果之後改為「已發布」，任何 Google 帳號都能「登入」本站 ——
  但只會拿到一般使用者帳號，`is_admin` 仍為 0，管理權限不會因此外流。
- 一次性開通碼用完就刪；懷疑外流時直接換一個新值（舊值立即失效）。
- 相關程式：`xiangchuan/marketing_system/services/social_auth.py`、
  `api/server.py`（`oauth_authorize` / `oauth_callback` / `admin_bootstrap`）、
  `docs/admin/master.html`。

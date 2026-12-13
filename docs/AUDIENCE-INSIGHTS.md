# 受眾洞察（Phase 0 + 1）

目的：把「網站、社群、分潤、興趣調查」的數字收斂成同一份報表，用同一組指標決定
要寫什麼、賣什麼、把網站定位往哪裡修。不是看單一平台的讚數。

## 現在就能用（Phase 0，不需要任何金鑰）

### 1. UTM 歸因
`page_views` 新增 `utm_source / utm_medium / utm_campaign`。`analytics-beacon.js`
會自動從網址讀取，也可以在 payload 直接帶：

```
https://lewislunora.onrender.com/shop.html?utm_source=threads&utm_medium=social&utm_campaign=shop_launch
```

建議固定寫法：

| 平台 | utm_source | utm_medium |
|---|---|---|
| Threads | `threads` | `social` |
| Instagram | `instagram` | `social` / `bio` |
| X | `x` | `social` |
| Facebook | `facebook` | `social` |
| Dcard | `dcard` | `forum` |
| YouTube | `youtube` | `video` |
| Telegram | `telegram` | `channel` |
| LINE | `line` | `oa` |
| momo / Coupang | `momoshop` / `coupang` | `affiliate` |

活動名稱統一用 `shop_launch`、`novel_s1`、`ops_guide` 這種「主題_階段」格式。

### 2. 公開連結頁 `/links`
`docs/links.html` + `docs/data/links.json`。

- 把 IG / Threads 的 bio 連結指到 `https://lewislunora.onrender.com/links?utm_source=instagram`。
- 頁面上的站內連結會自動沿用來源，訪客點「選物」時仍帶著 `utm_source=instagram`，
  所以可以分辨「IG 來的人最後有沒有去買」。
- 社交平台的個人頁網址在 `links.json` 的 `social[].url`；空白就不會顯示。
- 頁面內建 3 題興趣調查（最多選 3 個主題＋自由補充＋意圖）。

### 3. 興趣調查
`POST /api/survey`（公開、每 IP 每小時 10 次）

只存：主題代號、意圖、來源、頁面、不可逆訪客雜湊（`SURVEY_HASH_SALT`）。
不存 IP、不存姓名、不要求登入。自由輸入欄位放在加密私有備份，不會進公開備份。

### 4. 管理員報表
- 頁面：`/admin/audience.html`
- API：`GET /api/insights/audience?days=30`
- 內容：瀏覽／訪客、UTM 來源、媒介、活動、外部網域、熱門頁、分潤平台與活動、
  調查主題與意圖、漏斗、平台指標。

## Phase 1：填金鑰就自動抓（其餘留手動）

| 平台 | 環境變數 | 抓什麼 | 備註 |
|---|---|---|---|
| Telegram | `TELEGRAM_BOT_TOKEN`、`TELEGRAM_CHANNEL_ID` | 頻道訂閱數 | bot 需是頻道管理員 |
| YouTube | `YOUTUBE_API_KEY`、`YOUTUBE_CHANNEL_ID` | 訂閱、總觀看、影片數 | `YOUTUBE_CHANNEL_ID` 可用 `@handle` |
| LINE OA | `LINE_CHANNEL_ACCESS_TOKEN` | 好友數、人口統計 | 好友 <20 或非 TW/JP/TH 不給人口統計 |

`POST /api/insights/refresh`（管理員）會跑一輪；缺金鑰的平台回 `skipped`，不當失敗。

### 自動累積（不需要手動按）
- 服務啟動時先跑一次，之後由 `ContentScheduler` 每 **6 小時**跑一次 `auto_refresh()`。
- 每次都會：
  1. 回補最近 30 天的站內每日數字（`platform=website`）：瀏覽、不重複訪客、分潤點擊。
  2. 抓 Telegram／YouTube／LINE 的當日指標（有金鑰才抓）。
- 站內快照是「回補」而不是只寫今天，所以 Render 休眠、排程延遲或錯過一天都不會留空洞。
- 外部平台 API 多半不提供歷史，錯過的那天無法補；但從上線後每天會有一列。
- 同一平台同一天重跑是 upsert，不會重複累加。
- 狀態可在 `/api/status` 的 `auto_engine.hooks / ticks` 看到 `platform_metrics`。

### 手動輸入（Dcard、momo、IG、FB、Threads、X、Coupang）
`POST /api/insights/manual` 或在 `/admin/audience.html` 下方表單填：
追蹤數、觸及／瀏覽、互動、點擊。每天一列，同日重送會覆蓋。

平台帳號清單用 `POST /api/insights/platforms`（platform / handle / label），
只存帳號識別，不存 token。

## 指標怎麼算

單篇／單平台：

```
互動率 = (讚 + 留言 + 分享 + 收藏) / 觸及
導流率 = 從該平台進站人次 / 該平台觸及
轉換率 = 分潤點擊（或訂閱）/ 進站人次
RPM    = 分潤收益 / 觸及 × 1000
喜好度 = 0.3×互動率標準化 + 0.3×導流率標準化 + 0.4×轉換率標準化
```

目前 Phase 0 只能算「站內來源佔比」，所以 `interest_index` 先標成關注度，
等平台指標累積 4–8 週再換成上面公式。**樣本 <100 次瀏覽只看方向，不做結論。**

## 隱私與備份

- `page_views.ip / user_agent`、`affiliate_clicks.ip / user_agent` 不會進公開備份。
- `audience_survey` 屬加密私有段，需 `BACKUP_SECRET` 才會跨重啟保存。
- `platform_accounts.config_json` 會從公開備份移除。
- 只接官方 API；Dcard 不爬登入後內容。

## 上線檢查

1. Render 設 `BACKUP_SECRET`（否則調查與帳號不會跨重啟）。
2. 需要自動指標的平台補上表內環境變數。
3. 把各平台 bio 連結改成 `/links?utm_source=<平台>`。
4. 一週後打開 `/admin/audience.html`，先看「來源」與「調查主題」是否一致：
   如果流量都來自 A 平台、但調查都選 B 主題，就是定位要修的地方。

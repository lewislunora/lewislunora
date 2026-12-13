# 分潤選物（全球電商聯盟）

選物頁：`/shop.html`　管理頁：`/admin/affiliate.html`（需管理員）

## 架構

```
docs/data/affiliate-programs.json   平台目錄（靜態、公開，含申請網址與概略分潤）
site_settings['affiliate_shop']     站長設定：各平台聯盟網址、備註、精選商品
GET  /api/affiliate/shop            公開：目錄 + 已合作標記 + 精選
GET  /go/<program>?c=<campaign>     302 轉到聯盟網址，並在伺服器端記錄點擊
GET  /api/affiliate/stats?days=30   管理員：各平台／活動／來源頁點擊報表
```

- 只有「已填連結且啟用」的平台會走 `/go/`，也才會出現在精選商品。
- 未設定的平台只連到官方首頁，**不產生任何回饋，也不會被記成可收款點擊**。
- `/go/` 只轉向管理員設定的 http(s) 網址，沒有開放轉址風險；回應帶 `X-Robots-Tag: noindex`。
- 點擊記錄存 `affiliate_clicks`（program、campaign、page、referrer、UA、IP）。
  公開備份會移除 IP 與 UA，只保留計數用欄位。

## 上線步驟

1. 到 `docs/data/affiliate-programs.json` 所列平台的官方申請頁註冊（管理頁每列都有「申請」連結）。
2. 通過後把含追蹤參數的網址貼進 `/admin/affiliate.html`，勾選啟用、存檔。
3. 想放特定商品，在「精選商品」新增：標題、平台、商品網址（含追蹤）、價格、備註。
4. 選物頁會自動更新；分享時用 `/shop.html`，個別平台可用 `/go/<id>` 當短連結。

## 推薦原則（避免變成內容農場）

- 只推實際用過或有明確需求的平台／商品；不為了回饋推薦不適合的東西。
- 公開頁一律顯示聯盟揭露；價格與優惠以平台頁面為準。
- 保健、醫療、金融類商品請注意台灣法規用語，避免療效與保證收益字樣。

## 目前目錄涵蓋

台灣（蝦皮、樂天）、日本／美國（Amazon）、東南亞（Lazada）、中國跨境（AliExpress、淘寶）、
全球（eBay、Etsy、Temu、SHEIN、iHerb）、韓國（Coupang）、拉美（Mercado Libre）、
印度（Flipkart）、中東（noon）、非洲（Jumia）、旅遊（Booking、Agoda、Klook）。
分潤比例為概略值，實際以各平台公告為準。

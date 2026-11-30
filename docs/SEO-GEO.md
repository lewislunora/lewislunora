# SEO + GEO 全自動說明

本站不是 WordPress / Webflow 那類平台，而是自己寫的 FastAPI + 靜態 HTML 全端系統。
SEO/GEO 由 `marketing_system/services/seo_geo.py` 統一處理，**新增頁面不必手動改中繼資料**。

## 它自動做什麼

| 項目 | 做法 | 位置 |
|---|---|---|
| canonical | 一律指向 Render 主站，GH Pages 鏡像自動正規化 | 每個 HTML `<head>` |
| description | 優先保留手動寫的；沒有就從內文第一段自動產生（155 字） | 每個 HTML `<head>` |
| Open Graph | 補 `og:title` / `og:description` / `og:image` / `og:url` / `og:type` | 每個 HTML `<head>` |
| Twitter Card | `summary_large_image` | 每個 HTML `<head>` |
| JSON-LD | `@graph` 含 `WebSite`、`Organization`、`WebPage`／`Article`，有 FAQ 區塊時加 `FAQPage` | 每個 HTML `<head>` |
| AI 索引 | `llms.txt`（精簡）、`llms-full.txt`（含 FAQ 與摘要） | 兩站根目錄 |
| AI 爬蟲 | robots.txt 明確允許 GPTBot / ClaudeBot / Google-Extended / CCBot / PerplexityBot | 兩站 `robots.txt` |
| 新文章 | Render 的 `/llms.txt`、`/llms-full.txt` 路由即時讀 DB，文章一產生就進索引 | Render API |
| 每日更新 | GitHub Actions `site-ai-tuner.yml` 的 `seo-geo` job 自動 commit + 部署 | `.github/workflows/` |

所有自動插入的內容包在：

```html
<!-- seo-geo:auto:start -->
...
<!-- seo-geo:auto:end -->
```

重跑只會覆寫這塊，**不會動你手動寫的 meta、樣式或內文**；已手動寫的 description / og:* 優先。

## 手動執行

在 `xiangchuan/` 目錄下：

```bash
./marketing_system/venv/bin/python marketing_system/scripts/seo_geo.py            # 預覽
./marketing_system/venv/bin/python marketing_system/scripts/seo_geo.py --apply    # 寫入
./marketing_system/venv/bin/python marketing_system/scripts/seo_geo.py --apply --pull-api
```

`--pull-api` 會從 `https://lewislunora.onrender.com/api/seo-articles` 拉最新文章放進靜態
`llms-full.txt`；即使 Render 休眠或離線也不會中斷，只是當次不帶新文章。

## 線上驗證

```bash
curl https://lewislunora.onrender.com/llms.txt | head -30
curl https://lewislunora.onrender.com/llms-full.txt | head -30
curl https://lewislunora.onrender.com/robots.txt
curl https://lewislunora.github.io/lewislunora/llms.txt | head -10
```

結構化資料可用 Google Rich Results Test 或 JSON-LD Validator 檢查任一頁面。

## 與 AI tuner 的關係

`site-ai-tuner.yml` 每天 08:23 UTC（台北 16:23）執行：

1. `analyze` job：收集流量 → Groq 提出建議 → 產出報告。
2. `apply` job：只自動套用**低風險**建議；中高風險只進報告，不自動改站。
3. `seo-geo` job：確定性的中繼資料／索引更新，永遠執行，只提交自己產生的檔案。
4. `verify` job：等 Render 上線後驗證首頁、beacon 與 `llms*.txt`。

`seo-geo` 排在 `apply` **之後**：一方面避免注入的 JSON-LD 區塊讓 AI 提案的
`old_text` 比對失效，另一方面讓 SEO 描述反映 AI 剛套用的新文案。兩個 job 先後 checkout，
不會同時 push 造成衝突。

## 測試

```bash
./marketing_system/venv/bin/python -m pytest marketing_system/tests/test_seo_geo.py -q
```

包含冪等性（跑兩次結果相同）、手動 meta 不被覆蓋、noindex 跳過、
JSON-LD 型別正確、FAQ 抽出、llms.txt 端點等檢查。

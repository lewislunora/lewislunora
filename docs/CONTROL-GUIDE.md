# 翔川雙站控制台 · 操作指南

一個控制台管兩個站：

| 站 | 網址 | 內容來源 |
|---|---|---|
| Render 主站 | https://lewislunora.onrender.com | `docs/` 靜態檔 ＋ Render SQLite DB |
| GitHub Pages 鏡站 | https://lewislunora.github.io/lewislunora/ | `docs/` 靜態檔 |

兩站共用同一個 `docs/` 資料夾，**`git push` 一次兩邊都更新**。

控制台網址：**https://lewislunora.onrender.com/control.html**（請用主站登入，鏡站的第三方 Cookie 可能被擋）

---

## 資料流（為什麼要 OpenCode）

瀏覽器不能 `git push`，所以改成「控制台寫 DB → OpenCode 在本機推送」：

```
① 控制台改內容
   └─ PUT /api/site-settings（控制 static / deploy 兩個 key）

② POST /api/control/snapshot
   └─ Render 立刻把 DB 快照寫回 docs/data/db_backup.json
   └─ Render 上的 GITHUB_TOKEN 自動 commit + push（DB Backup Bot）

③ OpenCode 排程巡邏（每 15 分鐘）
   └─ git pull → 讀 db_backup.json → 比對 deploy_id
   └─ 用暫存 index + git plumbing 寫 site-config.json / control-status.json
   └─ push 到 main（不 pull、不 rebase，不動你目前的工作區）→ 兩站同時更新

④ 控制台輪詢 /data/control-status.json 顯示「已部署」
```

同一個 `deploy_id` 只會套用一次，重複執行安全。

---

## 四個分頁

### 1. ✍️ 共用文案（需要 OpenCode 推送）

會寫進 `docs/data/site-config.json`，由 `docs/site-config.js` 套用到頁面：

| 欄位 | 影響的位置 |
|---|---|
| 首頁公告條 | `index.html` hero 上方 |
| 標題第一／二行 | `index.html` hero `<h1>` |
| 首頁主文案 | `index.html` hero `<p>` |
| 角色卡頁說明 | `play.html` |
| 短劇六格字幕 | `showcase.html` 漫畫＋30 秒分鏡 |
| 分享文案 | `showcase.html` 的一鍵複製 |
| 頁尾版權 | `index.html` |

- **💾 只存檔**：只進 Render DB，網站還沒變。
- **🚀 存檔並部署到兩站**：存檔＋建立部署請求＋觸發快照＋等 OpenCode 推送（最多等 60 秒）。

### 2. 🗂 頁面／文章（不需要 OpenCode）

直接操作 Render SQLite DB，跟既有 `/admin/panel.html` 同一套 API。可新增、編輯、發佈、下架、刪除。

⚠️ 這些是 **Render DB 的動態內容**，不會出現在 GH Pages 靜態鏡站。鏡站要改請用第 1 分頁。

### 3. 📣 社群排程（不需要 OpenCode）

寫入 `contents` 佇列，由 Render 既有的 `ContentScheduler` 準時貼到設定平台。這裡只管寫入，不管實際發送。

### 4. 🤖 OpenCode

顯示自動化說明與可直接貼到 OpenCode 對話的指令。

---

## 兩種觸發方式

### A. 我下令才動

在 OpenCode 對話貼：

```
執行雙站部署巡邏
```

OpenCode 會執行：

```bash
cd /Users/wesley/Downloads/lewislunora
python3 xiangchuan/scripts/oc_control.py
```

### B. 排程巡邏

已建立 OpenCode automation，每 15 分鐘跑一次上面那行。沒有待部署請求時會直接結束，不會產生 commit。

---

## 常見問題

**Q：按了部署，狀態一直沒更新？**

1. 確認 Render 有 `GITHUB_TOKEN`（`/api/control/snapshot` 回傳 `auto_push: true`）。沒有的話快照只在本機，不會進 repo。
2. 到 GitHub repo 看有沒有 `DB Backup Bot` 的新 commit。
3. 手動跑一次同步器看錯誤訊息。

**Q：完全是為了解決什麼？**

之前 `/admin/panel.html` 只能改 Render DB，改不到 GH Pages 的靜態文案。現在共用文案走 `site-config.json`，一次推送兩站都變。

**Q：可以直接在控制台改 HTML 嗎？**

不行，也不建議。控制台改的是「有標記的欄位」。要改結構請直接改 `docs/*.html` 並走正常 git 流程。

---

## 給未來的我

- 後端橋樑端點：`xiangchuan/marketing_system/api/server.py` 的 `/api/control/snapshot`、`/api/control/state`
- 同步器：`xiangchuan/scripts/oc_control.py`（只用標準庫）
- 測試：`marketing_system/tests/test_oc_control.py`
- 若 Render 的自動 backup 停止，`docs/data/db_backup.json` 就不會更新，整條鏈會斷。巡邏時順手確認最後一個 `DB Backup Bot` commit 時間。

# 貼出去就能用｜《凌晨兩點的情書》分享文案

連結：<https://lewislunora.onrender.com/showcase.html>
（本機預覽：<http://localhost:8000/showcase.html>）

## 1. 朋友／同事群組（最適合第一波）

> 我讓 AI 寫了支 30 秒短劇，最後一格有點戳 😮‍💨
> 《凌晨兩點的情書》👉 https://lewislunora.onrender.com/showcase.html
> 你猜客人半夜在幹嘛？看完跟我說你喜歡第幾格。

為何這樣寫：不要說「我的網站上線了」，要給一個**謎題**。人會為了回答而點進去。

## 2. Threads（短、留白、邀請回覆）

> 你以為店關了。
> 但客人還在打字。
>
> 我讓 AI 把這句話變成 30 秒短劇和 6 格漫畫 👉 連結在 bio
> 你喜歡第幾格？我押第 3 格。

## 3. FB 社團（給一點背景，別像業配）

> 最近在玩 AI 短劇，把「小老闆半夜被客人私訊」寫成一支 30 秒的片子。
> 完全用提示卡組出來的：劇本 → 分鏡 → 圖 → 旁白字幕。
> 想看的人這邊 👉 https://lewislunora.onrender.com/showcase.html
> 想問我怎麼做的也歡迎留言，我公開提示卡。

## 4. 私訊／一對一（最容易得到真實回饋）

> 剛剛做了個小東西，你幫我看 30 秒就好：
> https://lewislunora.onrender.com/showcase.html
> 只問一件事——你會想按「分享」嗎？會／不會都跟我說，我不會烏煩你。

## 貼完之後看什麼

貼完 24 小時，打開這兩個網址看有沒有人真的來：

- <https://lewislunora.onrender.com/api/analytics/top-pages> → 找 `/showcase.html` 的 pv
- <https://lewislunora.onrender.com/api/analytics/affiliate-summary> → 有沒有人順手點工具

**決策點：**

| 24 小時結果 | 下一步 |
|---|---|
| showcase pv ≥ 20，有人回覆第幾格 | 做第 2 支，同題材再一組 |
| pv 5–19，但有人私訊 | 改文案再貼一次，不要急著做新片 |
| pv < 5 且沒人回 | 停。問題在通路，不在內容，別再生產第 2 支 |

⚠️ 紀律：在看到上面的數字之前，**不要再生成任何新漫畫或新片**。這次的重點是驗證會不會有人看，不是讓作品變多。

---

## 技術備註（給未來的我）

- 劇本與 7 格提示卡：`xiangchuan/marketing_system/scripts/drama_generator.py`
- 完整 9 部劇提示卡：`docs/drama/short-drama-all.md`
- 展示頁：`docs/showcase.html`（漫畫用 SVG 繪製，短劇是 30 秒動態分鏡，零 API 成本）
- 若要升級成真正 AI 影片：在有憑證的機器上把提示卡貼進可灵／海螺，影片存成 `docs/assets/showcase/drama-1.mp4`，再把 `<video>` 放回 `showcase.html` 的短劇分頁
- 本次環境的 `generate_image` 回 `Invalid credential`、`generate_video` 回 `Missing API key`，故改用零成本版

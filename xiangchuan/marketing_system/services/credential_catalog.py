"""授權與金鑰總覽：只回「有沒有設」，永遠不回傳值。

控制總後台 `/admin/master` 的「平台與授權」分頁只涵蓋社群平台指標；
這份清單把登入、發布、通知、SEO、備份、部署用到的環境變數集中起來，
讓業主知道每個缺少的東西要去哪個後台補。

設計原則：
- 值只存在 Render 環境變數（或平台的 developer console），本模組只讀 `os.environ`。
- 對外只輸出布林（`set`），不輸出長度、前綴、雜湊，避免側通道。
- 新增環境變數時，順手在 `CREDENTIAL_GROUPS` 加一筆，就會自動出現在頁面上。
"""
import os

# 每個 group：
#   id / title / icon / note
#   needs：全部都有才算「可用」的變數（空清單代表不需判斷）
#   ready_label：可用時要顯示什麼功能名稱
#   items：key / label / where（哪個後台）/ url（直接連過去）/ note / optional
CREDENTIAL_GROUPS = [
    {
        "id": "login",
        "title": "登入與管理員",
        "icon": "🔐",
        "note": "控制總後台與一般會員共用同一套帳號。金鑰只放 Render → Environment。",
        "needs": ["GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"],
        "ready_label": "Google 登入",
        "items": [
            {
                "key": "GOOGLE_CLIENT_ID",
                "label": "Google OAuth Client ID",
                "where": "Google Cloud Console → 憑證",
                "url": "https://console.cloud.google.com/apis/credentials",
                "note": "OAuth 用戶端類型要選「網頁應用程式」；重新導向 URI 見下方。",
            },
            {
                "key": "GOOGLE_CLIENT_SECRET",
                "label": "Google OAuth Client Secret",
                "where": "Google Cloud Console → 憑證",
                "url": "https://console.cloud.google.com/apis/credentials",
                "note": "只放在 Render，不要寫進 repo 或貼進對話。",
            },
            {
                "key": "ADMIN_BOOTSTRAP_TOKEN",
                "label": "一次性管理員開通碼",
                "where": "Render → Environment",
                "url": "https://dashboard.render.com/",
                "optional": True,
                "note": "只在「第一次把自己升為管理員」時需要；開通成功後請刪掉，端點會變回 404。",
            },
            {
                "key": "LINE_LOGIN_CHANNEL_ID",
                "label": "LINE 登入 Channel ID",
                "where": "LINE Developers → Login channel",
                "url": "https://developers.line.biz/console/",
                "optional": True,
                "note": "要做「用 LINE 登入」才需要，和 LINE 官方帳號的 Messaging API 是不同 channel。",
            },
            {
                "key": "LINE_LOGIN_CHANNEL_SECRET",
                "label": "LINE 登入 Channel Secret",
                "where": "LINE Developers → Login channel",
                "url": "https://developers.line.biz/console/",
                "optional": True,
                "note": "",
            },
            {
                "key": "GITHUB_CLIENT_ID",
                "label": "GitHub OAuth Client ID",
                "where": "GitHub → Settings → Developer settings → OAuth Apps",
                "url": "https://github.com/settings/developers",
                "optional": True,
                "note": "免費；Callback URL 見 /api/auth/providers 唯讀盤點。",
            },
            {
                "key": "GITHUB_CLIENT_SECRET",
                "label": "GitHub OAuth Client Secret",
                "where": "GitHub → OAuth Apps",
                "url": "https://github.com/settings/developers",
                "optional": True,
                "note": "只放站內金庫或 Render → Environment，不進 repo。",
            },
            {
                "key": "DISCORD_CLIENT_ID",
                "label": "Discord OAuth Client ID",
                "where": "Discord Developer Portal → OAuth2",
                "url": "https://discord.com/developers/applications",
                "optional": True,
                "note": "免費；需啟用 identify / email scope。",
            },
            {
                "key": "DISCORD_CLIENT_SECRET",
                "label": "Discord OAuth Client Secret",
                "where": "Discord Developer Portal → OAuth2",
                "url": "https://discord.com/developers/applications",
                "optional": True,
                "note": "只放站內金庫或 Render → Environment，不進 repo。",
            },
            {
                "key": "MICROSOFT_CLIENT_ID",
                "label": "Microsoft Entra ID Client ID",
                "where": "Microsoft Entra → App registrations",
                "url": "https://portal.azure.com/#blade/Microsoft_AAD_RegisteredApps/ApplicationsListBlade",
                "optional": True,
                "note": "免費；支援個人與組織帳號（common tenant）。",
            },
            {
                "key": "MICROSOFT_CLIENT_SECRET",
                "label": "Microsoft Entra ID Client Secret",
                "where": "Microsoft Entra → App registrations → Certificates & secrets",
                "url": "https://portal.azure.com/",
                "optional": True,
                "note": "只放站內金庫或 Render → Environment，不進 repo。",
            },
        ],
    },
    {
        "id": "phone",
        "title": "手機簡訊登入（選用）",
        "icon": "📱",
        "note": "沒設就自動關閉，不影響其他登入方式。SMS_PROVIDER 可選 twilio 或 webhook。",
        "needs": ["SMS_PROVIDER"],
        "ready_label": "手機登入",
        "items": [
            {
                "key": "SMS_PROVIDER",
                "label": "簡訊服務商",
                "where": "Render → Environment",
                "url": "https://dashboard.render.com/",
                "optional": True,
                "note": "填 twilio 或 webhook；留空＝關閉手機登入。",
            },
            {
                "key": "TWILIO_ACCOUNT_SID",
                "label": "Twilio Account SID",
                "where": "Twilio Console",
                "url": "https://console.twilio.com/",
                "optional": True,
                "note": "",
            },
            {
                "key": "TWILIO_AUTH_TOKEN",
                "label": "Twilio Auth Token",
                "where": "Twilio Console",
                "url": "https://console.twilio.com/",
                "optional": True,
                "note": "",
            },
            {
                "key": "TWILIO_FROM",
                "label": "Twilio 發話號碼",
                "where": "Twilio Console",
                "url": "https://console.twilio.com/",
                "optional": True,
                "note": "格式 +886xxxxxxxxx。",
            },
            {
                "key": "SMS_WEBHOOK_URL",
                "label": "自架簡訊 Webhook",
                "where": "Render → Environment",
                "url": "https://dashboard.render.com/",
                "optional": True,
                "note": "不想用 Twilio 時，改成你自己的簡訊服務。",
            },
            {
                "key": "SMS_WEBHOOK_TOKEN",
                "label": "簡訊 Webhook 驗證碼",
                "where": "Render → Environment",
                "url": "https://dashboard.render.com/",
                "optional": True,
                "note": "",
            },
        ],
    },
    {
        "id": "publish",
        "title": "社群發布與指標",
        "icon": "📣",
        "note": "有金鑰的平台才會自動抓指標與自動發布；其餘用手動輸入。/admin/platforms.html 也能把憑證存在資料庫（給排程器用）。",
        "needs": [],
        "ready_label": "",
        "items": [
            {
                "key": "TELEGRAM_BOT_TOKEN",
                "label": "Telegram Bot Token",
                "where": "Telegram → @BotFather",
                "url": "https://t.me/BotFather",
                "note": "同時用於網站登入（/api/auth/telegram）與頻道發布。",
            },
            {
                "key": "TELEGRAM_CHANNEL_ID",
                "label": "Telegram 頻道 ID",
                "where": "Telegram 頻道",
                "url": "https://web.telegram.org/",
                "optional": True,
                "note": "抓頻道指標用，格式 -100xxxxxxxxxx。",
            },
            {
                "key": "TELEGRAM_PUSH_CHAT_IDS",
                "label": "推播聊天室 ID（逗號分隔）",
                "where": "Render → Environment",
                "url": "https://dashboard.render.com/",
                "optional": True,
                "note": "自動推送到多個聊天室／頻道時使用。",
            },
            {
                "key": "LINE_CHANNEL_ACCESS_TOKEN",
                "label": "LINE Messaging API Token",
                "where": "LINE Developers → Messaging API channel",
                "url": "https://developers.line.biz/console/",
                "optional": True,
                "note": "LINE 官方帳號發布與指標。",
            },
            {
                "key": "LINE_CHANNEL_SECRET",
                "label": "LINE Channel Secret",
                "where": "LINE Developers → Messaging API channel",
                "url": "https://developers.line.biz/console/",
                "optional": True,
                "note": "Webhook 簽章驗證用。",
            },
            {
                "key": "META_ACCESS_TOKEN",
                "label": "Meta 存取權杖（FB／IG）",
                "where": "Meta for Developers",
                "url": "https://developers.facebook.com/apps/",
                "optional": True,
                "note": "Facebook 粉專與 Instagram 共用；到期需更新。",
            },
            {
                "key": "INSTAGRAM_ACCOUNT_ID",
                "label": "Instagram 商業帳號 ID",
                "where": "Meta for Developers",
                "url": "https://developers.facebook.com/apps/",
                "optional": True,
                "note": "",
            },
            {
                "key": "FACEBOOK_PAGE_ID",
                "label": "Facebook 粉專 ID",
                "where": "Meta for Developers",
                "url": "https://developers.facebook.com/apps/",
                "optional": True,
                "note": "",
            },
            {
                "key": "THREADS_ACCESS_TOKEN",
                "label": "Threads 存取權杖",
                "where": "Meta for Developers",
                "url": "https://developers.facebook.com/apps/",
                "optional": True,
                "note": "也可在 /admin/promo.html 設定。",
            },
            {
                "key": "TWITTER_BEARER_TOKEN",
                "label": "X（Twitter）Bearer Token",
                "where": "X Developer Portal",
                "url": "https://developer.x.com/",
                "optional": True,
                "note": "只讀指標用；發文需要另外的 API Key／Secret。",
            },
            {
                "key": "YOUTUBE_API_KEY",
                "label": "YouTube Data API Key",
                "where": "Google Cloud Console → 憑證",
                "url": "https://console.cloud.google.com/apis/credentials",
                "optional": True,
                "note": "",
            },
            {
                "key": "YOUTUBE_CHANNEL_ID",
                "label": "YouTube 頻道 ID",
                "where": "YouTube 工作室",
                "url": "https://studio.youtube.com/",
                "optional": True,
                "note": "頻道 ID 不是 @handle，在「進階設定」裡。",
            },
            {
                "key": "BLUESKY_HANDLE",
                "label": "Bluesky Handle",
                "where": "Bluesky",
                "url": "https://bsky.app/",
                "optional": True,
                "note": "",
            },
            {
                "key": "BLUESKY_APP_PASSWORD",
                "label": "Bluesky App Password",
                "where": "Bluesky → 設定 → App Passwords",
                "url": "https://bsky.app/settings/app-passwords",
                "optional": True,
                "note": "不要用主帳號密碼，用 App Password。",
            },
        ],
    },
    {
        "id": "notify",
        "title": "Email 與通知",
        "icon": "✉️",
        "note": "聯絡表單、電子報與系統通知。Gmail 要用「應用程式密碼」，不是登入密碼。",
        "needs": ["SMTP_USER", "SMTP_PASS"],
        "ready_label": "SMTP 寄信",
        "items": [
            {
                "key": "SMTP_HOST",
                "label": "SMTP 主機",
                "where": "Render → Environment",
                "url": "https://dashboard.render.com/",
                "optional": True,
                "note": "預設 smtp.gmail.com。",
            },
            {
                "key": "SMTP_PORT",
                "label": "SMTP 埠",
                "where": "Render → Environment",
                "url": "https://dashboard.render.com/",
                "optional": True,
                "note": "預設 587。",
            },
            {
                "key": "SMTP_USER",
                "label": "SMTP 帳號",
                "where": "Render → Environment",
                "url": "https://dashboard.render.com/",
                "note": "",
            },
            {
                "key": "SMTP_PASS",
                "label": "SMTP 密碼（Gmail 應用程式密碼）",
                "where": "Google 帳號 → 安全性 → 應用程式密碼",
                "url": "https://myaccount.google.com/apppasswords",
                "note": "",
            },
            {
                "key": "CONTACT_TO",
                "label": "聯絡表單收件人",
                "where": "Render → Environment",
                "url": "https://dashboard.render.com/",
                "optional": True,
                "note": "留空預設寄給 SMTP 帳號。",
            },
        ],
    },
    {
        "id": "ai",
        "title": "AI 生成",
        "icon": "🤖",
        "note": "文章、短文、客服回覆用到。沒有金鑰時相關功能會停用，不會假裝成功。",
        "needs": ["GROQ_API_KEY"],
        "ready_label": "AI 文案",
        "items": [
            {
                "key": "GROQ_API_KEY",
                "label": "Groq API Key",
                "where": "Groq Console",
                "url": "https://console.groq.com/keys",
                "note": "預設模型 openai/gpt-oss-120b；未設定時 AI 功能停用。",
            },
            {
                "key": "GROQ_MODEL",
                "label": "Groq 模型（選用）",
                "where": "站內金庫或 Render → Environment",
                "url": "https://console.groq.com/docs/models",
                "optional": True,
                "note": "預設 openai/gpt-oss-120b；想更省額度可改 openai/gpt-oss-20b。",
            },
            {
                "key": "GROQ_MAX_TOKENS",
                "label": "Groq 單次 max_tokens（選用）",
                "where": "站內金庫或 Render → Environment",
                "url": "https://console.groq.com/settings/limits",
                "optional": True,
                "note": "預設 1024（128–2048）；降低可避免撞到免費方案 8,000 TPM。",
            },
            {
                "key": "OPENAI_API_KEY",
                "label": "OpenAI API Key（選用）",
                "where": "OpenAI Platform",
                "url": "https://platform.openai.com/api-keys",
                "optional": True,
                "note": "語音轉文字／圖片生成用。",
            },
        ],
    },
    {
        "id": "seo",
        "title": "搜尋引擎驗證",
        "icon": "🚀",
        "note": "在 /seo-setup.html 精靈填寫會自動寫進兩站 <head>；這裡顯示目前狀態。",
        "needs": ["INDEXNOW_KEY"],
        "ready_label": "IndexNow",
        "items": [
            {
                "key": "GOOGLE_SITE_VERIFICATION",
                "label": "Google Search Console 驗證碼",
                "where": "/seo-setup.html",
                "url": "/seo-setup.html",
                "optional": True,
                "note": "也可以用 HTML 檔案驗證。",
            },
            {
                "key": "BING_SITE_VERIFICATION",
                "label": "Bing Webmaster 驗證碼",
                "where": "/seo-setup.html",
                "url": "/seo-setup.html",
                "optional": True,
                "note": "",
            },
            {
                "key": "YANDEX_SITE_VERIFICATION",
                "label": "Yandex 驗證碼",
                "where": "/seo-setup.html",
                "url": "/seo-setup.html",
                "optional": True,
                "note": "",
            },
            {
                "key": "BAIDU_SITE_VERIFICATION",
                "label": "Baidu 驗證碼",
                "where": "/seo-setup.html",
                "url": "/seo-setup.html",
                "optional": True,
                "note": "",
            },
            {
                "key": "PINTEREST_SITE_VERIFICATION",
                "label": "Pinterest 驗證碼",
                "where": "/seo-setup.html",
                "url": "/seo-setup.html",
                "optional": True,
                "note": "",
            },
            {
                "key": "SEZNAM_SITE_VERIFICATION",
                "label": "Seznam 驗證碼",
                "where": "/seo-setup.html",
                "url": "/seo-setup.html",
                "optional": True,
                "note": "",
            },
            {
                "key": "INDEXNOW_KEY",
                "label": "IndexNow Key",
                "where": "/seo-setup.html",
                "url": "/seo-setup.html",
                "optional": True,
                "note": "Bing／Yandex／Seznam／Naver 共用；沒填時 API 會即時產生。",
            },
        ],
    },
    {
        "id": "ops",
        "title": "備份、部署與自動化",
        "icon": "🛠",
        "note": "沒有這些也能跑，但備份還原、Sel-Deploy 與 GitHub 自動化會停用。",
        "needs": [],
        "ready_label": "",
        "items": [
            {
                "key": "BACKUP_SECRET",
                "label": "加密備份金鑰",
                "where": "Render → Environment",
                "url": "https://dashboard.render.com/",
                "optional": True,
                "note": "沒設時私有備份不會產出（公開備份已停用）。",
            },
            {
                "key": "BACKUP_PULL_TOKEN",
                "label": "備份下載權杖",
                "where": "Render → Environment",
                "url": "https://dashboard.render.com/",
                "optional": True,
                "note": "",
            },
            {
                "key": "RENDER_DEPLOY_HOOK",
                "label": "Render Deploy Hook",
                "where": "Render → Settings → Deploy Hook",
                "url": "https://dashboard.render.com/",
                "optional": True,
                "note": "沒設時 /deploy 會回不可用。",
            },
            {
                "key": "GITHUB_TOKEN",
                "label": "GitHub Token",
                "where": "GitHub → Settings → Developer settings",
                "url": "https://github.com/settings/tokens",
                "optional": True,
                "note": "給自動化腳本 push／開 PR 用，只給必要 repo 權限。",
            },
            {
                "key": "TELEGRAM_WEBHOOK_SECRET",
                "label": "Telegram Webhook Secret",
                "where": "Render → Environment",
                "url": "https://dashboard.render.com/",
                "optional": True,
                "note": "驗證 Telegram 推來的 webhook 真的是 Telegram。",
            },
        ],
    },
    {
        "id": "affiliate",
        "title": "電商分潤（Coupang Partners）",
        "icon": "🛒",
        "note": "Partners（分潤）API，不是 WING 卖家 API。請先在 Partners 後台登記推廣管道（網站／Threads），再張貼分潤連結；金鑰請填站內金庫或 Render Environment，絕不進 Git。",
        "needs": ["COUPANG_PARTNERS_ACCESS_KEY", "COUPANG_PARTNERS_SECRET_KEY"],
        "ready_label": "Coupang Partners API",
        "items": [
            {
                "key": "COUPANG_PARTNERS_ACCESS_KEY",
                "label": "Coupang Partners Access Key",
                "where": "站內金庫 /admin/config.html 或 Render → Environment",
                "url": "https://partners.tw.coupang.com/",
                "optional": True,
                "note": "已曝光的金鑰請先到 Partners 後台 Regenerate 再填入；填寫前先登記推廣管道，避免分潤被沒收。",
            },
            {
                "key": "COUPANG_PARTNERS_SECRET_KEY",
                "label": "Coupang Partners Secret Key",
                "where": "站內金庫 /admin/config.html 或 Render → Environment",
                "url": "https://partners.tw.coupang.com/",
                "optional": True,
                "note": "與 Access Key 成對使用；只回「是否已設定」，永遠不回傳值。",
            },
        ],
    },
]

# 顯示在頁面上的固定提示（不涉及秘密）
OAUTH_REDIRECT_URI = "https://lewislunora.onrender.com/api/auth/oauth/google/callback"


def _is_set(name: str) -> bool:
    return bool((os.environ.get(name) or "").strip())


def credential_status() -> dict:
    groups = []
    total = 0
    filled = 0
    for g in CREDENTIAL_GROUPS:
        items = []
        for it in g["items"]:
            total += 1
            is_set = _is_set(it["key"])
            if is_set:
                filled += 1
            items.append({
                "key": it["key"],
                "label": it["label"],
                "where": it.get("where", ""),
                "url": it.get("url", ""),
                "note": it.get("note", ""),
                "optional": bool(it.get("optional")),
                "set": is_set,
            })
        needs = g.get("needs") or []
        ready = all(_is_set(k) for k in needs) if needs else None
        missing = [k for k in needs if not _is_set(k)]
        groups.append({
            "id": g["id"],
            "title": g["title"],
            "icon": g["icon"],
            "note": g.get("note", ""),
            "ready": ready,
            "ready_label": g.get("ready_label", ""),
            "missing": missing,
            "items": items,
        })
    return {
        "groups": groups,
        "counts": {"set": filled, "total": total},
        "oauth_redirect_uri": OAUTH_REDIRECT_URI,
        "where_to_set": "Render → 你的服務 → Environment（存檔後自動重啟）",
    }

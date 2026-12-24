import os
from pathlib import Path

BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
DOCS_DIR = BASE_DIR.parent.parent / "docs"
BACKUP_DIR = BASE_DIR.parent.parent / "docs" / "data"
DATA_DIR.mkdir(exist_ok=True)
BACKUP_DIR.mkdir(exist_ok=True)

DATABASE_PATH = DATA_DIR / "marketing.db"
DATABASE_BACKUP_PATH = BACKUP_DIR / "db_backup.json"

SCHEDULER_CHECK_INTERVAL = 60
PORT = int(os.environ.get("PORT", "8742"))

PLATFORMS = {
    "telegram": {"enabled": True, "name": "Telegram", "icon": "✈️"},
    "line": {"enabled": True, "name": "Line", "icon": "💬"},
    "facebook": {"enabled": True, "name": "Facebook", "icon": "📘"},
    "instagram": {"enabled": True, "name": "Instagram", "icon": "📸"},
    "twitter": {"enabled": False, "name": "X/Twitter", "icon": "🐦"},
    "threads": {"enabled": False, "name": "Threads", "icon": "🧵"},
    "dcard": {"enabled": False, "name": "Dcard", "icon": "🦴"},
    "xiaohongshu": {"enabled": False, "name": "小紅書", "icon": "📕"},
}

GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")
try:
    # 免費方案 8,000 TPM：預設 1024 避免單次回覆就把每分鐘額度吃光
    GROQ_MAX_TOKENS = int(os.environ.get("GROQ_MAX_TOKENS", "1024"))
except ValueError:
    GROQ_MAX_TOKENS = 1024

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
LINE_CHANNEL_ACCESS_TOKEN = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "")
LINE_CHANNEL_SECRET = os.environ.get("LINE_CHANNEL_SECRET", "")
LINE_NOTIFY_TOKEN = os.environ.get("LINE_NOTIFY_TOKEN", "")
FACEBOOK_PAGE_TOKEN = os.environ.get("FACEBOOK_PAGE_TOKEN", "")
INSTAGRAM_ACCESS_TOKEN = os.environ.get("INSTAGRAM_ACCESS_TOKEN", "")
TWITTER_API_KEY = os.environ.get("TWITTER_API_KEY", "")
TWITTER_API_SECRET = os.environ.get("TWITTER_API_SECRET", "")
TWITTER_BEARER_TOKEN = os.environ.get("TWITTER_BEARER_TOKEN", "")

FB_WEBHOOK_VERIFY_TOKEN = os.environ.get("FB_WEBHOOK_VERIFY_TOKEN", "")

GMAIL_CLIENT_ID = os.environ.get("GMAIL_CLIENT_ID", "")
GMAIL_CLIENT_SECRET = os.environ.get("GMAIL_CLIENT_SECRET", "")
GMAIL_REFRESH_TOKEN = os.environ.get("GMAIL_REFRESH_TOKEN", "")
GMAIL_USER = os.environ.get("GMAIL_USER", "")

BASE_URL = os.environ.get("BASE_URL", "http://localhost:8742").rstrip("/")

GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "")
FACEBOOK_APP_ID = os.environ.get("FACEBOOK_APP_ID", "")
FACEBOOK_APP_SECRET = os.environ.get("FACEBOOK_APP_SECRET", "")
INSTAGRAM_APP_ID = os.environ.get("INSTAGRAM_APP_ID", "")
INSTAGRAM_APP_SECRET = os.environ.get("INSTAGRAM_APP_SECRET", "")
LINE_LOGIN_CHANNEL_ID = os.environ.get("LINE_LOGIN_CHANNEL_ID", "")
LINE_LOGIN_CHANNEL_SECRET = os.environ.get("LINE_LOGIN_CHANNEL_SECRET", "")
TELEGRAM_BOT_USERNAME = os.environ.get("TELEGRAM_BOT_USERNAME", "")

# 國際手機登入：SMS_PROVIDER 可選 twilio / webhook / none（未設定即關閉）
SMS_PROVIDER = os.environ.get("SMS_PROVIDER", "twilio").strip().lower()
TWILIO_ACCOUNT_SID = os.environ.get("TWILIO_ACCOUNT_SID", "")
TWILIO_AUTH_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN", "")
TWILIO_FROM = os.environ.get("TWILIO_FROM", "")
SMS_WEBHOOK_URL = os.environ.get("SMS_WEBHOOK_URL", "")
SMS_WEBHOOK_TOKEN = os.environ.get("SMS_WEBHOOK_TOKEN", "")
PHONE_DEFAULT_COUNTRY = os.environ.get("PHONE_DEFAULT_COUNTRY", "+886")

# 搜尋引擎驗證碼：填了會由 seo_geo 引擎自動寫進兩站每個頁面的 <head>
GOOGLE_SITE_VERIFICATION = os.environ.get("GOOGLE_SITE_VERIFICATION", "")
BING_SITE_VERIFICATION = os.environ.get("BING_SITE_VERIFICATION", "")
YANDEX_SITE_VERIFICATION = os.environ.get("YANDEX_SITE_VERIFICATION", "")
BAIDU_SITE_VERIFICATION = os.environ.get("BAIDU_SITE_VERIFICATION", "")
PINTEREST_SITE_VERIFICATION = os.environ.get("PINTEREST_SITE_VERIFICATION", "")
SEZNAM_SITE_VERIFICATION = os.environ.get("SEZNAM_SITE_VERIFICATION", "")

# IndexNow：Bing / Yandex / Seznam / Naver / Yep / DuckDuckGo / Brave 共用
# key 檔固定放在 /indexnow-<key>.txt，所以 key 一律加前綴，避免遮到 robots.txt
_indexnow = os.environ.get("INDEXNOW_KEY", "").strip()
INDEXNOW_KEY = (
    _indexnow if _indexnow.startswith("indexnow-") else f"indexnow-{_indexnow}" if _indexnow else ""
)

BROWSER_HEADLESS = True
BROWSER_TIMEOUT = 30000

DEFAULT_SCHEDULE_TIME = "09:00"
MAX_CONTENT_LENGTH = 2000
LANGUAGES = ["zh-TW", "zh-CN", "en"]

# 免費社群推廣管道（Telegram 公開頻道／Bluesky）
TELEGRAM_PUSH_CHAT_IDS = os.environ.get("TELEGRAM_PUSH_CHAT_IDS", "")
BLUESKY_HANDLE = os.environ.get("BLUESKY_HANDLE", "")
BLUESKY_APP_PASSWORD = os.environ.get("BLUESKY_APP_PASSWORD", "")

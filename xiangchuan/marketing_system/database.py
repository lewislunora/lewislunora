import os
import json
import sqlite3
import logging
import threading
import time
from datetime import datetime
from pathlib import Path
from .config import DATABASE_PATH, DATABASE_BACKUP_PATH, DATA_DIR

logger = logging.getLogger(__name__)

_commit_lock = threading.Lock()

DB_TABLES = [
    "accounts", "contents", "schedules", "analytics",
    "ai_templates", "kb_entries", "kb_pending", "bot_chat_habits", "contacts", "users",
    "page_views", "geo_cache",
    "comments", "reactions", "feed_posts", "community_threads",
    "community_replies", "article_views", "promo_queue",
    "social_identities", "user_identities", "sessions",
    "conversations", "messages", "follows",
    "incoming_messages", "pages",
    "novels", "novel_chapters",
    "seo_articles",
    "site_settings",
    "site_settings_history",
    "admin_audit",
    "notes", "reminders",
    "ai_bot_actions",
    "subscribers",
    "gov_catalog", "gov_datasets", "gov_rows",
    "affiliate_clicks",
    # 站內加密金庫與 bot 設定；金鑰內容永遠只放加密私有備份
    "secret_vault", "bot_settings", "notify_templates",
]

# 備份檔放在公開的 docs/data/ 底下，會被 Render / GitHub Pages 直接下載，
# 所以只允許「公開內容」進備份。帳號、使用者、聯絡人、訊息、稽核紀錄、
# 訂閱名單、金流相關資料一律不寫入；少了這些資料也不能影響網站內容還原。
PUBLIC_BACKUP_TABLES = (
    "contents", "analytics",
    "ai_templates", "kb_entries", "kb_pending",
    "page_views", "geo_cache",
    "comments", "reactions", "feed_posts", "community_threads",
    "community_replies", "article_views", "promo_queue",
    "affiliate_clicks",
    "platform_accounts", "platform_metrics_daily",
    "pages",
    "novels", "novel_chapters",
    "seo_articles",
    "site_settings", "site_settings_history",
    "gov_catalog", "gov_datasets", "gov_rows",
)

# 帳號、聯絡人、訊息等需要跨重啟保存，但絕不能以明文放在公開備份裡。
# 設定 BACKUP_SECRET（Render 環境變數）後，這些表會用 Fernet 加密成
# `_private` 區塊；沒有設定時不備份（退化成與修正前相同的公開內容備份）。
PRIVATE_BACKUP_TABLES = (
    "users", "contacts", "accounts", "social_identities", "user_identities", "sessions",
    "conversations", "messages", "follows", "incoming_messages",
    "schedules", "bot_chat_habits", "ai_bot_actions",
    "admin_audit", "notes", "reminders", "subscribers",
    # 興趣調查的自由輸入欄位可能被訪客寫進個資，只放加密私有段。
    "audience_survey",
    # 站內金庫（Fernet 加密後的密文）與 bot 設定（可能含內部指示）
    "secret_vault", "bot_settings", "notify_templates",
)

PRIVATE_BACKUP_FIELD = "_private"
_PRIVATE_BACKUP_SALT = "lewislunora-private-backup:v1:"

# 即使是公開內容，也不能把訪客 IP / UA 寫進可下載的備份。
BACKUP_PII_COLUMNS = {
    "page_views": ("ip", "user_agent"),
    "affiliate_clicks": ("ip", "user_agent"),
    "geo_cache": ("ip",),
    "audience_survey": ("visitor",),
    # 公開備份不需要平台連接設定（可能含 chat id 等內部識別）。
    "platform_accounts": ("config_json",),
}

# 明顯是測試資料或 AI 失敗訊息，不該出現在公開站上。
TEST_NOVEL_TITLES = ("測試", "卡死測試", "自癒驗證-7001")


def _conn():
    conn = sqlite3.connect(str(DATABASE_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _backup_exists():
    return DATABASE_BACKUP_PATH.exists() and DATABASE_BACKUP_PATH.stat().st_size > 10


RENAMED_COLS = {"chapter_no": "chapter_number", "body": "content"}


CONTENT_LIKE_TABLES = (
    "feed_posts", "seo_articles", "novels", "novel_chapters",
    "community_threads", "community_replies", "kb_pending", "contacts",
)


def _content_score(conn) -> int:
    """內容型資料表的 row 總數；用於判斷「現在這個 DB 值不值得留/寫」。"""
    total = 0
    for t in CONTENT_LIKE_TABLES:
        try:
            total += conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        except Exception:
            pass
    return total


def _backup_content_score() -> int:
    try:
        data = json.loads(DATABASE_BACKUP_PATH.read_text("utf-8"))
    except Exception:
        return 0
    return sum(len(data.get(t, [])) for t in CONTENT_LIKE_TABLES)


def _backup_has_more_content(conn) -> bool:
    """backup 是否在任一內容表比現 DB 多？任一 true 就表示現 DB 缺內容，應守備份/回填。"""
    try:
        data = json.loads(DATABASE_BACKUP_PATH.read_text("utf-8"))
    except Exception:
        return False
    for t in CONTENT_LIKE_TABLES:
        bak = len(data.get(t, []) or [])
        cur = 0
        try:
            cur = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        except Exception:
            pass
        if bak > cur:
            return True
    return False


def _migrate_novel_chapters(conn):
    """novel_chapters 曾以 chapter_no/body 命名欄位；統一為 chapter_number/content。

    CREATE TABLE IF NOT EXISTS 不會改舊表，故需手動遷移既有資料庫（本機＋線上）。
    SQLite RENAME COLUMN 會同步更新 composite UNIQUE(index) 裡的欄名。
    """
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(novel_chapters)").fetchall()}
        if "chapter_number" not in cols and "chapter_no" in cols:
            conn.execute("ALTER TABLE novel_chapters RENAME COLUMN chapter_no TO chapter_number")
        if "content" not in cols and "body" in cols:
            conn.execute("ALTER TABLE novel_chapters RENAME COLUMN body TO content")
    except Exception as e:
        logger.warning(f"novel_chapters migrate failed: {e}")


def _private_backup_cipher():
    """BACKUP_SECRET 存在時回傳 Fernet 加密器，否則 None。

    key 由 BACKUP_SECRET 派生（sha256），所以同一組 secret 永遠解同一份備份。
    請把 secret 存進密碼管理器；換掉就解不開舊的 `_private` 區塊。
    """
    secret = os.environ.get("BACKUP_SECRET", "").strip()
    if not secret:
        return None
    try:
        import base64
        import hashlib
        from cryptography.fernet import Fernet
    except Exception as e:
        logger.warning(f"private backup disabled (cryptography unavailable): {e}")
        return None
    digest = hashlib.sha256((_PRIVATE_BACKUP_SALT + secret).encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def _encrypt_private_backup(private: dict):
    cipher = _private_backup_cipher()
    if not cipher:
        return None
    payload = json.dumps(private, ensure_ascii=False, default=str).encode("utf-8")
    return {"v": 1, "alg": "fernet", "data": cipher.encrypt(payload).decode("ascii")}


def _decrypt_private_backup(data: dict) -> dict:
    blob = data.get(PRIVATE_BACKUP_FIELD)
    if not isinstance(blob, dict) or not blob.get("data"):
        return {}
    cipher = _private_backup_cipher()
    if not cipher:
        logger.warning(
            "backup contains encrypted private data but BACKUP_SECRET is not set; "
            "accounts/contacts will not be restored"
        )
        return {}
    try:
        raw = cipher.decrypt(blob["data"].encode("ascii"))
        restored = json.loads(raw)
        return restored if isinstance(restored, dict) else {}
    except Exception as e:
        logger.warning(f"private backup decrypt failed (wrong BACKUP_SECRET?): {e}")
        return {}


def _restore_from_backup():
    logger.info("Restoring database from backup JSON...")
    data = json.loads(DATABASE_BACKUP_PATH.read_text("utf-8"))
    private = _decrypt_private_backup(data)
    data.pop(PRIVATE_BACKUP_FIELD, None)
    for table, rows in private.items():
        if isinstance(rows, list):
            data[table] = rows
    conn = sqlite3.connect(str(DATABASE_PATH))
    conn.execute("PRAGMA foreign_keys=OFF")
    for table in DB_TABLES:
        rows = data.get(table, [])
        if not rows:
            continue
        try:
            conn.execute(f"DELETE FROM {table}")
        except sqlite3.OperationalError as e:
            logger.warning(f"Skipping table {table} during restore: {e}")
            continue
        try:
            table_cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        except Exception:
            continue
        # 只搬 backup 與現表都有的欄位（避免不同時期 schema 差異直接炸掉整表）
        raw_cols = list(rows[0].keys())
        mapped = [RENAMED_COLS.get(c, c) for c in raw_cols]
        cols = [m for m in mapped if m in table_cols]
        if not cols:
            continue
        src_idx = {m: raw_cols[i] for i, m in enumerate(mapped)}
        placeholders = ",".join("?" for _ in cols)
        colnames = ",".join(f'"{c}"' for c in cols)
        for row in rows:
            try:
                conn.execute(
                    f"INSERT INTO {table} ({colnames}) VALUES ({placeholders})",
                    [row.get(src_idx[col]) for col in cols],
                )
            except Exception as e:
                logger.warning(f"restore skip row {table}: {e}")
    conn.commit()
    conn.close()
    logger.info(f"Restored {sum(len(v) for v in data.values())} rows from backup")


def _dump_to_json():
    conn = sqlite3.connect(str(DATABASE_PATH))
    # 保護：只要 backup 在任一內容表比現 DB 多，就表示現 DB 缺內容
    # （比如剛 deploy／sleep 後檔案系統重置的新空庫），不得覆寫備份。
    if _backup_has_more_content(conn):
        conn.close()
        logger.info("skip dump: backup holds content missing from current db")
        return
    conn.row_factory = sqlite3.Row
    data = {}
    for table in PUBLIC_BACKUP_TABLES:
        if table in ("gov_catalog", "gov_datasets", "gov_rows"):
            continue
        try:
            rows = conn.execute(f"SELECT * FROM {table}").fetchall()
        except Exception:
            data[table] = []
            continue
        drop = set(BACKUP_PII_COLUMNS.get(table, ()))
        data[table] = [
            {k: v for k, v in dict(r).items() if k not in drop}
            for r in rows
        ]

    private = {}
    for table in PRIVATE_BACKUP_TABLES:
        try:
            rows = conn.execute(f"SELECT * FROM {table}").fetchall()
        except Exception:
            continue
        private[table] = [dict(r) for r in rows]
    conn.close()

    blob = _encrypt_private_backup(private) if private else None
    if blob:
        data[PRIVATE_BACKUP_FIELD] = blob
    else:
        # 沒有 BACKUP_SECRET 時，若舊備份已有加密區塊，保留它而不是清掉，
        # 避免一次沒設好環境變數的部署就把已加密的帳號資料覆蓋掉。
        try:
            prev = json.loads(DATABASE_BACKUP_PATH.read_text("utf-8"))
            if isinstance(prev, dict) and isinstance(prev.get(PRIVATE_BACKUP_FIELD), dict):
                data[PRIVATE_BACKUP_FIELD] = prev[PRIVATE_BACKUP_FIELD]
                logger.warning(
                    "BACKUP_SECRET is not set: keeping the existing encrypted "
                    "private block, but new accounts/contacts will not be saved"
                )
        except Exception:
            pass
        if PRIVATE_BACKUP_FIELD not in data:
            logger.warning(
                "BACKUP_SECRET is not set: accounts, contacts and messages "
                "are NOT included in the backup and will be lost on restart"
            )

    DATABASE_BACKUP_PATH.parent.mkdir(parents=True, exist_ok=True)
    DATABASE_BACKUP_PATH.write_text(
        json.dumps(data, ensure_ascii=False, default=str, indent=2),
        encoding="utf-8",
    )
    _try_git_push()


def _try_git_push():
    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        return
    try:
        import subprocess
        repo_dir = str(DATABASE_BACKUP_PATH.parent.parent)
        rel = os.path.relpath(str(DATABASE_BACKUP_PATH), repo_dir)
        subprocess.run(
            ["git", "-C", repo_dir, "config", "user.name", "AI Backup"],
            capture_output=True, timeout=10,
        )
        subprocess.run(
            ["git", "-C", repo_dir, "config", "user.email", "bot@example.com"],
            capture_output=True, timeout=10,
        )
        subprocess.run(
            ["git", "-C", repo_dir, "add", rel],
            capture_output=True, timeout=10,
        )
        subprocess.run(
            ["git", "-C", repo_dir, "commit", "-m", f"auto-backup {datetime.now().isoformat()}"],
            capture_output=True, timeout=10,
        )
        subprocess.run(
            ["git", "-C", repo_dir, "push",
             f"https://x-access-token:{token}@github.com/lewislunora/lewislunora.git",
             "main"],
            capture_output=True, timeout=30,
        )
    except Exception as e:
        logger.warning(f"Git backup push failed: {e}")


def _cleanup_public_content():
    """移除不該公開的測試資料（可重複執行）。

    - 測試小說（測試／卡死測試／自癒驗證-7001）與其章節
    - 內容是 AI 失敗訊息（RateLimitError／[AI 診斷]）的章節
    - 標題為「第N章」且內容為空的佔位章節
    """
    try:
        conn = _conn()
        try:
            marks = ",".join("?" for _ in TEST_NOVEL_TITLES)
            ids = [
                r[0] for r in conn.execute(
                    f"SELECT id FROM novels WHERE title IN ({marks})",
                    TEST_NOVEL_TITLES,
                ).fetchall()
            ]
            if ids:
                q = ",".join("?" for _ in ids)
                conn.execute(f"DELETE FROM novel_chapters WHERE novel_id IN ({q})", ids)
                conn.execute(f"DELETE FROM novels WHERE id IN ({q})", ids)
            conn.execute(
                "DELETE FROM novel_chapters WHERE content LIKE '%RateLimitError%' "
                "OR content LIKE '%[AI 診斷]%' OR content LIKE '%[AI 诊断]%'"
            )
            conn.execute(
                "DELETE FROM novel_chapters WHERE content IS NULL OR trim(content)=''"
            )
            # 剩下的佔位標題改成真正的章節名。
            conn.execute(
                "UPDATE novel_chapters SET title = '第' || chapter_number || '章' "
                "WHERE title = '第N章' AND chapter_number IS NOT NULL"
            )
            conn.execute(
                "UPDATE novel_chapters SET title = '第' || chapter_number || '章' "
                "WHERE title IN ('（續）', '（续）') AND chapter_number IS NOT NULL"
            )
            conn.commit()
            try:
                conn.execute(
                    "UPDATE novels SET chapter_count = "
                    "(SELECT COUNT(*) FROM novel_chapters c WHERE c.novel_id = novels.id)"
                )
                conn.commit()
            except sqlite3.OperationalError:
                pass
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"cleanup public content failed: {e}")


def init_db():
    db_exists = DATABASE_PATH.exists() and DATABASE_PATH.stat().st_size > 100
    backup_ok = _backup_exists()
    conn = _conn()
    # 只要 backup 存在且「任一內容表比現 DB 多」，就還原（含檔案被重置後的新空 DB）
    restore = backup_ok and (not db_exists or _backup_has_more_content(conn))

    if restore:
        conn.execute("PRAGMA foreign_keys=OFF")

    conn.executescript("""
        CREATE TABLE IF NOT EXISTS accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL,
            label TEXT DEFAULT '',
            credentials TEXT DEFAULT '{}',
            enabled INTEGER DEFAULT 1,
            created_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS contents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            platforms TEXT DEFAULT '[]',
            scheduled_at TEXT,
            status TEXT DEFAULT 'draft',
            language TEXT DEFAULT 'zh-TW',
            category TEXT DEFAULT '',
            media_urls TEXT DEFAULT '[]',
            ai_generated INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now')),
            published_at TEXT
        );

        CREATE TABLE IF NOT EXISTS novels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            summary TEXT DEFAULT '',
            genre TEXT DEFAULT '玄幻',
            status TEXT DEFAULT 'serializing',
            chapter_count INTEGER DEFAULT 0,
            last_summary TEXT DEFAULT '',
            next_available_at TEXT DEFAULT (datetime('now')),
            created_at TEXT DEFAULT (datetime('now')),
            UNIQUE(title)
        );

CREATE TABLE IF NOT EXISTS novel_chapters (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            novel_id INTEGER NOT NULL,
            chapter_number INTEGER NOT NULL,
            title TEXT DEFAULT '',
            content TEXT DEFAULT '',
            tokens INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now')),
            UNIQUE(novel_id, chapter_number)
        );

        CREATE TABLE IF NOT EXISTS seo_articles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slug TEXT UNIQUE,
            title TEXT NOT NULL,
            category TEXT DEFAULT '維運',
            summary TEXT DEFAULT '',
            content_html TEXT DEFAULT '',
            keyword TEXT DEFAULT '',
            status TEXT DEFAULT 'published',
            view_count INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now')),
            updated_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS schedules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            content_id INTEGER NOT NULL,
            platform TEXT NOT NULL,
            scheduled_at TEXT NOT NULL,
            status TEXT DEFAULT 'pending',
            error TEXT,
            retry_count INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now')),
            FOREIGN KEY (content_id) REFERENCES contents(id)
        );

        CREATE TABLE IF NOT EXISTS analytics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            content_id INTEGER NOT NULL,
            platform TEXT NOT NULL,
            views INTEGER DEFAULT 0,
            likes INTEGER DEFAULT 0,
            shares INTEGER DEFAULT 0,
            comments INTEGER DEFAULT 0,
            recorded_at TEXT DEFAULT (datetime('now')),
            FOREIGN KEY (content_id) REFERENCES contents(id)
        );

        CREATE TABLE IF NOT EXISTS page_views (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            page TEXT NOT NULL,
            referrer TEXT DEFAULT '',
            user_agent TEXT DEFAULT '',
            ip TEXT DEFAULT '',
            country TEXT DEFAULT '',
            visited_at TEXT DEFAULT (datetime('now'))
        );

        -- 分潤追蹤：每一次聯盟連結點擊（program = vultr/porkbun/...）
        CREATE TABLE IF NOT EXISTS affiliate_clicks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            program TEXT NOT NULL,
            campaign TEXT DEFAULT '',
            page TEXT DEFAULT '',
            referrer TEXT DEFAULT '',
            user_agent TEXT DEFAULT '',
            ip TEXT DEFAULT '',
            clicked_at TEXT DEFAULT (datetime('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_aff_clicks_program
            ON affiliate_clicks(program, clicked_at);

        -- 受眾調查：只存主題/意圖等聚合欄位與不可逆訪客雜湊，不存個資。
        CREATE TABLE IF NOT EXISTS audience_survey (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            topics TEXT DEFAULT '[]',
            interest TEXT DEFAULT '',
            intent TEXT DEFAULT '',
            source TEXT DEFAULT '',
            page TEXT DEFAULT '',
            visitor TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_audience_survey_created
            ON audience_survey(created_at);

        -- 各平台帳號與每日指標。金鑰一律放環境變數，不寫進這張表。
        CREATE TABLE IF NOT EXISTS platform_accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL,
            handle TEXT DEFAULT '',
            label TEXT DEFAULT '',
            status TEXT DEFAULT 'manual',
            config_json TEXT DEFAULT '{}',
            last_sync TEXT DEFAULT '',
            last_error TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now')),
            UNIQUE(platform, handle)
        );
        CREATE TABLE IF NOT EXISTS platform_metrics_daily (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL,
            day TEXT NOT NULL,
            followers INTEGER DEFAULT 0,
            reach INTEGER DEFAULT 0,
            engagement INTEGER DEFAULT 0,
            clicks INTEGER DEFAULT 0,
            revenue_cents INTEGER DEFAULT 0,
            extra_json TEXT DEFAULT '{}',
            source TEXT DEFAULT 'manual',
            created_at TEXT DEFAULT (datetime('now')),
            UNIQUE(platform, day)
        );
        CREATE INDEX IF NOT EXISTS idx_platform_metrics_day
            ON platform_metrics_daily(platform, day);

        CREATE TABLE IF NOT EXISTS geo_cache (
            ip TEXT PRIMARY KEY,
            country TEXT DEFAULT '',
            city TEXT DEFAULT '',
            cached_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS ai_templates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            prompt_template TEXT NOT NULL,
            platform TEXT DEFAULT '',
            category TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS kb_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            keywords TEXT NOT NULL,
            answer TEXT NOT NULL,
            language TEXT DEFAULT 'zh-TW',
            created_at TEXT DEFAULT (datetime('now')),
            updated_at TEXT DEFAULT (datetime('now'))
        );

        INSERT OR IGNORE INTO kb_entries (id, keywords, answer, language) VALUES
        (1, '["方案","價格","費用","多少錢","pricing","plan","price","cost"]', '我們提供三種方案：\\n\\n① 入門版：免費，50次/天\\n② 專業版：NT$890/月，無限次數\\n③ 企業版：NT$5,990/月，無限次數+私有部署\\n\\n詳細比較請看 👉 https://lewislunora.onrender.com/product/#pricing', 'zh-TW'),
        (2, '["方案","價格","費用","多少錢","pricing","plan","price","cost"]', 'We offer 3 plans:\\n① Starter: Free, 50 chats/day\\n② Pro: $29/mo, unlimited\\n③ Enterprise: $199/mo, unlimited+private deployment\\n\\nSee details 👉 https://lewislunora.onrender.com/product/#pricing', 'en'),
        (3, '["功能","能做什麼","features","capabilities"]', '主要功能包括：\\n• AI 智能客服（24/7）\\n• 自動內容生成（文章+社群）\\n• 知識庫自增長\\n• 多平台分發\\n• 數據驅動優化\\n• AI 短劇創作', 'zh-TW'),
        (4, '["功能","能做什麼","features","capabilities"]', 'Key features:\\n• AI Customer Service (24/7)\\n• Auto Content Generation\\n• Self-Growing Knowledge Base\\n• Multi-Platform Distribution\\n• Data-Driven Optimization', 'en'),
        (5, '["平台","支援","platform","support","整合"]', '目前已支援：Telegram、Line、Facebook、Instagram。更多平台持續新增中。', 'zh-TW'),
        (6, '["平台","支援","platform","support","整合"]', 'Supported platforms: Telegram, Line, Facebook, Instagram. More coming soon.', 'en'),
        (7, '["開始","試用","註冊","start","trial","begin","signup"]', '開始很簡單：\\n1. 點擊「免費試用」按鈕\\n2. 加入我們的 Telegram 頻道\\n3. 設定你的知識庫\\n4. AI 立即上線\\n\\n立即開始 👉 https://lewislunora.onrender.com/product/', 'zh-TW'),
        (8, '["開始","試用","註冊","start","trial","begin","signup"]', 'Getting started:\\n1. Click "Free Trial"\\n2. Join our Telegram\\n3. Set up your knowledge base\\n4. AI goes live instantly', 'en'),
        (9, '["客服","customer service","support"]', 'AI 客服可以 24/7 自動回覆客戶問題。支援多語言、知識庫自增長、串接多平台。專業版每月只要 NT$890。企業版含私有部署。', 'zh-TW'),
        (10, '["客服","customer service","support"]', 'AI customer service works 24/7. Multi-language, self-growing KB, multi-platform. Pro $29/mo. Enterprise includes private deployment.', 'en'),
        (11, '["內容","content","文章","生成"]', '自動內容生成系統可以產出：品牌文章、社群貼文、行銷文案、電子報、短劇劇本。支援中英雙語。', 'zh-TW'),
        (12, '["內容","content","文章","生成"]', 'Auto content system generates: blog posts, social posts, marketing copy, newsletters, drama scripts. Chinese + English.', 'en'),
        (13, '["知識庫","knowledge base","kb"]', '知識庫是 AI 客服的核心。好的回答會自動保存，不好的會被淘汰。支援 👍/👎 回饋機制，越用越聰明。你現在就可以在 Dashboard 中編輯知識庫內容。', 'zh-TW'),
        (14, '["知識庫","knowledge base","kb"]', 'The knowledge base is the core. Good answers auto-save, bad ones get淘汰. 👍/👎 feedback system. You can edit KB entries in the Dashboard.', 'en'),
        (15, '["品牌","brand","app","應用"]', '品牌 App 使用 Flutter 開發，同時支援 iOS、Android 和 Web。內容從 JSON 讀取，無需後端即可更新。', 'zh-TW'),
        (16, '["品牌","brand","app","應用"]', 'Brand app built with Flutter. iOS + Android + Web. Content from JSON, no backend needed.', 'en'),
        (17, '["聯絡","contact","email","電話","line"]', '歡迎聯絡我們：\\n📧 lewislunora@gmail.com\\n✈️ Telegram 頻道：https://t.me/+QgAyWlVyIxFjNmRl\\n🤖 客服機器人：@ailunora_bot', 'zh-TW'),
        (18, '["聯絡","contact","email","電話","line"]', 'Contact us:\\n📧 lewislunora@gmail.com\\n✈️ Telegram: https://t.me/+QgAyWlVyIxFjNmRl\\n🤖 Bot: @ailunora_bot', 'en'),
        (19, '["展示","demo","演示"]', '觀看即時展示 👉 前往商品頁 https://lewislunora.onrender.com/product/ 直接體驗 AI 客服回覆。', 'zh-TW'),
        (20, '["展示","demo","演示"]', 'Live demo 👉 Visit https://lewislunora.onrender.com/product/ to try AI customer service.', 'en'),
        (21, '["ai","llm","groq","人工智慧"]', '系統使用 Groq Llama 3 LLM 驅動，支援智慧對話、內容生成、情感分析等功能。', 'zh-TW'),
        (22, '["ai","llm","groq","人工智慧"]', 'Powered by Groq Llama 3 LLM. Smart conversations, content generation, sentiment analysis.', 'en');

        CREATE TABLE IF NOT EXISTS kb_pending (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            question TEXT NOT NULL,
            language TEXT DEFAULT 'zh-TW',
            count INTEGER DEFAULT 1,
            ai_suggest TEXT DEFAULT '',
            status TEXT DEFAULT 'pending',
            created_at TEXT DEFAULT (datetime('now')),
            updated_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS bot_chat_habits (
            chat_id TEXT PRIMARY KEY,
            samples INTEGER DEFAULT 0,
            avg_chars REAL DEFAULT 0,
            avg_lines REAL DEFAULT 1,
            questions INTEGER DEFAULT 0,
            mentions INTEGER DEFAULT 0,
            topics TEXT DEFAULT '{}',
            updated_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS contacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            company TEXT DEFAULT '',
            contact TEXT NOT NULL,
            email TEXT DEFAULT '',
            industry TEXT DEFAULT '',
            message TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            email TEXT DEFAULT '',
            password_hash TEXT NOT NULL,
            salt TEXT DEFAULT '',
            token TEXT DEFAULT '',
            plan TEXT DEFAULT 'free',
            api_key TEXT UNIQUE,
            is_active INTEGER DEFAULT 1,
            name TEXT DEFAULT '',
            avatar TEXT DEFAULT '',
            bio TEXT DEFAULT '',
            is_bot INTEGER DEFAULT 0,
            persona TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now'))
        );

CREATE TABLE IF NOT EXISTS social_identities (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            provider TEXT NOT NULL,
            provider_id TEXT NOT NULL,
            UNIQUE(provider, provider_id)
        );

        -- 統一帳號身分：同一 provider 的 provider_user_id 只能綁定一個使用者。
        -- 不同平台即使回傳相同 Email，也不會自動合併；需透過 OAuth 明確綁定。
        CREATE TABLE IF NOT EXISTS user_identities (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            provider TEXT NOT NULL,
            provider_user_id TEXT NOT NULL,
            created_at TEXT DEFAULT (datetime('now')),
            UNIQUE(provider, provider_user_id)
        );

        -- 跨平台統一 session：token 對映到單一使用者，保留登入來源與建立時間。
        CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            provider TEXT DEFAULT 'email',
            created_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS phone_otps (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            phone TEXT NOT NULL,
            code_hash TEXT NOT NULL,
            salt TEXT NOT NULL,
            ip TEXT DEFAULT '',
            attempts INTEGER DEFAULT 0,
            consumed INTEGER DEFAULT 0,
            expires_at TEXT NOT NULL,
            created_at TEXT DEFAULT (datetime('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_phone_otps_phone ON phone_otps(phone, created_at);

        CREATE TABLE IF NOT EXISTS licenses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL UNIQUE,
            plan TEXT NOT NULL,
            duration_days INTEGER NOT NULL DEFAULT 30,
            max_uses INTEGER NOT NULL DEFAULT 1,
            note TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now')),
            redeemed_by TEXT DEFAULT '',
            redeemed_at TEXT DEFAULT NULL,
            expires_at TEXT DEFAULT NULL
        );

        CREATE TABLE IF NOT EXISTS ai_usage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            tool TEXT NOT NULL,
            action TEXT DEFAULT '',
            count INTEGER DEFAULT 0,
            day TEXT DEFAULT '',
            updated_at TEXT DEFAULT (datetime('now')),
            UNIQUE(user_id, tool, day)
        );

        CREATE TABLE IF NOT EXISTS promo_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT DEFAULT 'threads',
            body TEXT NOT NULL,
            status TEXT DEFAULT 'pending',
            error TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now')),
            posted_at TEXT DEFAULT NULL
        );

        CREATE TABLE IF NOT EXISTS channel_pushes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            item_key TEXT NOT NULL,
            channel TEXT NOT NULL,
            title TEXT DEFAULT '',
            ok INTEGER DEFAULT 0,
            detail TEXT DEFAULT '',
            pushed_at TEXT DEFAULT (datetime('now'))
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_channel_pushes_key
            ON channel_pushes(item_key, channel);

        CREATE TABLE IF NOT EXISTS daily_slots (
            kind TEXT NOT NULL,
            slot TEXT NOT NULL,
            day TEXT NOT NULL,
            at TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (kind, slot, day)
        );

        CREATE TABLE IF NOT EXISTS site_settings (
            key TEXT PRIMARY KEY,
            value TEXT DEFAULT '',
            updated_at TEXT DEFAULT (datetime('now'))
        );

        -- 設定改動保留前一版，誤改可從 /api/site-settings/{key}/history 還原
        CREATE TABLE IF NOT EXISTS site_settings_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            key TEXT NOT NULL,
            value TEXT NOT NULL,
            changed_at TEXT DEFAULT (datetime('now')),
            changed_by TEXT DEFAULT ''
        );

        -- 管理員權限變動 audit trail；本機 ops_rollback.py 可 break-glass 修復
        CREATE TABLE IF NOT EXISTS admin_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            actor TEXT DEFAULT '',
            target TEXT NOT NULL,
            action TEXT NOT NULL,
            at TEXT DEFAULT (datetime('now'))
        );

        -- 個人筆記：owner = user:<id>（網站）/ chat:<chat_id>（Telegram）
        CREATE TABLE IF NOT EXISTS notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner TEXT NOT NULL,
            content TEXT NOT NULL,
            tags TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now')),
            updated_at TEXT DEFAULT (datetime('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_notes_owner ON notes(owner, updated_at);

        -- 提醒：chat_id 有值時由背景 dispatcher 發 Telegram；網站提醒由前端輪詢通知
        CREATE TABLE IF NOT EXISTS reminders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner TEXT NOT NULL,
            chat_id TEXT DEFAULT '',
            text TEXT NOT NULL,
            due_at TEXT NOT NULL,
            status TEXT DEFAULT 'pending',
            attempts INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now')),
            sent_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders(status, due_at);

        CREATE TABLE IF NOT EXISTS gov_catalog (
            nid TEXT PRIMARY KEY,
            title TEXT DEFAULT '',
            agency TEXT DEFAULT '',
            category TEXT DEFAULT '',
            topic TEXT DEFAULT '',
            freq TEXT DEFAULT '',
            charge TEXT DEFAULT '',
            license TEXT DEFAULT '',
            formats TEXT DEFAULT '',
            dl_url TEXT DEFAULT '',
            qty TEXT DEFAULT '',
            description TEXT DEFAULT '',
            view_times INTEGER DEFAULT 0,
            synced_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS gov_datasets (
            nid TEXT PRIMARY KEY,
            title TEXT DEFAULT '',
            agency TEXT DEFAULT '',
            columns_json TEXT DEFAULT '[]',
            row_count INTEGER DEFAULT 0,
            status TEXT DEFAULT '',
            note TEXT DEFAULT '',
            sample_json TEXT DEFAULT '[]',
            ingested_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS gov_rows (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nid TEXT NOT NULL,
            row_idx INTEGER NOT NULL,
            payload TEXT NOT NULL,
            UNIQUE(nid, row_idx)
        );

        CREATE TABLE IF NOT EXISTS comments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            page_path TEXT NOT NULL,
            author_name TEXT DEFAULT '匿名',
            content TEXT NOT NULL,
            parent_id INTEGER DEFAULT 0,
            user_id INTEGER DEFAULT NULL,
            created_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS reactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            page_path TEXT NOT NULL,
            emoji TEXT NOT NULL,
            user_id INTEGER DEFAULT NULL,
            created_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS feed_posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER DEFAULT NULL,
            content TEXT NOT NULL,
            post_type TEXT DEFAULT 'note',
            author TEXT DEFAULT '翔川',
            created_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS ai_bot_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bot_user_id INTEGER NOT NULL,
            action TEXT NOT NULL,
            ref TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS subscribers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT NOT NULL UNIQUE,
            source TEXT DEFAULT 'direct',
            unsubscribed_at TEXT DEFAULT NULL,
            created_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_a INTEGER NOT NULL,
            user_b INTEGER NOT NULL,
            last_message_at TEXT DEFAULT (datetime('now')),
            created_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER NOT NULL,
            sender_id INTEGER NOT NULL,
            body TEXT NOT NULL,
            read_at TEXT DEFAULT NULL,
            created_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS follows (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            follower_id INTEGER NOT NULL,
            following_id INTEGER NOT NULL,
            created_at TEXT DEFAULT (datetime('now')),
            UNIQUE(follower_id, following_id)
        );

        CREATE TABLE IF NOT EXISTS community_threads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            author_name TEXT DEFAULT '匿名',
            is_anonymous INTEGER DEFAULT 1,
            view_count INTEGER DEFAULT 0,
            reply_count INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS community_replies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            thread_id INTEGER NOT NULL,
            content TEXT NOT NULL,
            author_name TEXT DEFAULT '匿名',
            is_anonymous INTEGER DEFAULT 1,
            created_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS article_views (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            page_path TEXT NOT NULL,
            created_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS incoming_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL,
            external_id TEXT DEFAULT '',
            sender TEXT DEFAULT '',
            text TEXT DEFAULT '',
            raw TEXT DEFAULT '{}',
            handled INTEGER DEFAULT 0,
            is_spam INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now')),
            UNIQUE(platform, external_id)
        );

        CREATE TABLE IF NOT EXISTS matching_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            birth_datetime TEXT NOT NULL,
            gender TEXT NOT NULL,
            bazi_data TEXT DEFAULT '{}',
            ai_result TEXT DEFAULT '{}',
            preferences TEXT DEFAULT '[]',
            personality TEXT DEFAULT '[]',
            created_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS pages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slug TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            description TEXT DEFAULT '',
            body TEXT DEFAULT '',
            meta_title TEXT DEFAULT '',
            meta_description TEXT DEFAULT '',
            meta_image TEXT DEFAULT '',
            layout TEXT DEFAULT 'default',
            status TEXT DEFAULT 'draft',
            sort_order INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now')),
            updated_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS content_reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT DEFAULT '',
            platform TEXT DEFAULT '',
            target TEXT DEFAULT '',
            text_hash TEXT DEFAULT '',
            preview TEXT DEFAULT '',
            allowed INTEGER DEFAULT 1,
            blocked INTEGER DEFAULT 0,
            score INTEGER DEFAULT 0,
            categories TEXT DEFAULT '[]',
            reasons TEXT DEFAULT '[]',
            mode TEXT DEFAULT 'block',
            created_at TEXT DEFAULT (datetime('now'))
        );

        -- 站內金庫：只存 Fernet 密文，明文永不落 DB 或備份。
        -- 需要 VAULT_SECRET 才能解密；沒有設定時整個金庫功能停用。
        CREATE TABLE IF NOT EXISTS secret_vault (
            name TEXT PRIMARY KEY,
            cipher TEXT NOT NULL,
            updated_by TEXT DEFAULT '',
            updated_at TEXT DEFAULT (datetime('now'))
        );

        -- bot 內容與通知模板（單一 key/value，管理員可編輯）。
        CREATE TABLE IF NOT EXISTS bot_settings (
            key TEXT PRIMARY KEY,
            value TEXT DEFAULT '',
            updated_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS notify_templates (
            event TEXT PRIMARY KEY,
            subject TEXT DEFAULT '',
            body TEXT DEFAULT '',
            updated_at TEXT DEFAULT (datetime('now'))
        );

        INSERT OR IGNORE INTO ai_templates (name, prompt_template, platform, category) VALUES
        ('社群貼文', '以{language}寫一篇關於{topic}的社群貼文，語氣{style}，長度約{length}字。加入3-5個相關hashtag。', 'facebook', 'social'),
        ('品牌文章', '以{language}寫一篇關於{topic}的品牌部落格文章，字數約{length}字，語氣{style}。包含引言、主體和結語。', 'blog', 'content'),
        ('產品文案', '以{language}寫一段關於{product}的產品推廣文案，字數約{length}字。強調{benefits}。', 'instagram', 'sales'),
        ('短劇劇本', '以{language}創作一個關於{topic}的短劇劇本，約{length}字。包含場景描述、對白和情感節奏。', 'drama', 'creative');
    """)
    _migrate_novel_chapters(conn)
    # 先補上歸因欄位，restore 時才不會因為現表缺欄位而把 UTM/campaign 丟掉。
    for _col in ("utm_source", "utm_medium", "utm_campaign"):
        try:
            conn.execute(f"ALTER TABLE page_views ADD COLUMN {_col} TEXT DEFAULT ''")
        except sqlite3.OperationalError:
            pass
    try:
        conn.execute("ALTER TABLE affiliate_clicks ADD COLUMN campaign TEXT DEFAULT ''")
    except sqlite3.OperationalError:
        pass
    conn.commit()

    if restore:
        conn.close()
        _restore_from_backup()

    conn = _conn()

    # Migration: add missing columns
    for col, col_def in [("email", "TEXT DEFAULT ''"), ("salt", "TEXT DEFAULT ''"), ("token", "TEXT DEFAULT ''"),
                         ("name", "TEXT DEFAULT ''"), ("avatar", "TEXT DEFAULT ''"), ("bio", "TEXT DEFAULT ''"),
                         ("is_bot", "INTEGER DEFAULT 0"), ("persona", "TEXT DEFAULT ''"),
                         ("phone_e164", "TEXT DEFAULT ''"), ("phone_verified", "INTEGER DEFAULT 0")]:
        try:
            conn.execute(f"ALTER TABLE users ADD COLUMN {col} {col_def}")
        except sqlite3.OperationalError:
            pass
    for col, col_def in [("user_id", "INTEGER DEFAULT NULL")]:
        try:
            conn.execute(f"ALTER TABLE feed_posts ADD COLUMN {col} {col_def}")
        except sqlite3.OperationalError:
            pass
    for table in ("comments", "reactions"):
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN user_id INTEGER DEFAULT NULL")
        except sqlite3.OperationalError:
            pass
    # Admin role
    try:
        conn.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    # Incoming message spam flag
    try:
        conn.execute("ALTER TABLE incoming_messages ADD COLUMN is_spam INTEGER DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    # Affiliate click campaign attribution
    try:
        conn.execute("ALTER TABLE affiliate_clicks ADD COLUMN campaign TEXT DEFAULT ''")
    except sqlite3.OperationalError:
        pass
    # UTM 來源歸因（Phase 0：不需要任何平台金鑰就能分來源）
    for col in ("utm_source", "utm_medium", "utm_campaign"):
        try:
            conn.execute(f"ALTER TABLE page_views ADD COLUMN {col} TEXT DEFAULT ''")
        except sqlite3.OperationalError:
            pass
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_phone ON users(phone_e164) WHERE phone_e164 != ''")
    # 統一帳號：把既有 social_identities / users.token 搬進新表（冪等）
    conn.execute("""INSERT OR IGNORE INTO user_identities (user_id, provider, provider_user_id)
                    SELECT user_id, provider, provider_id FROM social_identities""")
    conn.execute("""INSERT OR IGNORE INTO sessions (token, user_id, provider)
                    SELECT token, id, 'legacy' FROM users WHERE token != ''""")
    conn.commit()
    conn.close()

    # 清掉測試小說與 AI 錯誤訊息，避免它們被寫回公開備份或顯示在網站上
    _cleanup_public_content()

    # Seed: 開局連載小說（網站一上線就有內容，第一章由讀者首次瀏覽時 AI 續寫）
    _seed_novels()

    # After init, dump seed data as backup
    _dump_to_json()


def _seed_novels():
    try:
        conn = _conn()
        cur = conn.execute("SELECT COUNT(*) FROM novels")
        if cur.fetchone()[0] == 0:
            conn.executemany(
                "INSERT OR IGNORE INTO novels (title, summary, genre, status) VALUES (?,?,?, 'serializing')",
                [
                    ("重生之我在維運部打雜的日子", "被裁員的 45 歲維運總監，一覺醒來回到二十年前剛入行的第一天。這輩子的目標只有一個：先買對房子。", "都市"),
                    ("開局撿到一台會說話的伺服器", "破產程式員老李在路上撿到一台會吐槽的伺服器，它知道所有股票的漲跌。但前提是：它每天要燒一個祕密。", "奇幻"),
                    ("我在電商帝國賣靈符", "菜鳥網店老闆王小明，靠一張會自動回覆的 AI 符咒，從零開始把一家小店開成帝國。但有個道士警告他：這東西會吃夢。", "玄幻"),
                ],
            )
            conn.commit()
        conn.close()
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(f"seed novels failed: {e}")


_dump_lock = threading.Lock()
_last_dump_at = {"ts": 0.0}
DUMP_DEBOUNCE_SECONDS = 60


def _maybe_dump(force: bool = False):
    """寫入後節流地更新備份快照。

    原本每次 execute() 都整份 dump，寫入量大時（例如 gov_rows 逐列寫入）
    會變成 O(n²) 並拖垮請求；這裡改成最長每 60 秒 dump 一次，
    30 分鐘的 GitHub Action 抓檔時仍拿到接近最新的內容。
    """
    now = time.time()
    with _dump_lock:
        if not force and now - _last_dump_at["ts"] < DUMP_DEBOUNCE_SECONDS:
            return
        _last_dump_at["ts"] = now
    try:
        _dump_to_json()
    except Exception as e:
        logger.warning(f"dump to json failed: {e}")


def execute_many(sql, seq_of_params):
    """批次寫入：整批只 commit 一次、只 dump 一次（給大量列的匯入用）。"""
    rows = list(seq_of_params)
    if not rows:
        return 0
    with _commit_lock:
        conn = _conn()
        cur = conn.executemany(sql, rows)
        conn.commit()
        conn.close()
    _maybe_dump()
    return cur.rowcount


def execute(sql, params=None):
    with _commit_lock:
        conn = _conn()
        cur = conn.execute(sql, params or [])
        conn.commit()
        last_id = cur.lastrowid
        conn.close()
    is_write = sql.strip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
    if is_write:
        _maybe_dump()
    return last_id


def fetch(sql, params=None):
    conn = _conn()
    rows = conn.execute(sql, params or []).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def fetch_one(sql, params=None):
    rows = fetch(sql, params)
    return rows[0] if rows else None

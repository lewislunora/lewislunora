import os
import sys
import json
import pytest
from fastapi.testclient import TestClient
from unittest.mock import patch, MagicMock

# Set test env vars BEFORE any app imports
os.environ["GROQ_API_KEY"] = ""
os.environ["SMTP_USER"] = "test@example.com"
os.environ["SMTP_PASS"] = "test_pass"
os.environ["TELEGRAM_BOT_TOKEN"] = ""
os.environ["TELEGRAM_WEBHOOK_SECRET"] = "test-webhook-secret"
WEBHOOK_HEADERS = {"X-Telegram-Bot-Api-Secret-Token": "test-webhook-secret"}
os.environ["LINE_CHANNEL_ACCESS_TOKEN"] = ""
os.environ["FACEBOOK_PAGE_TOKEN"] = ""
os.environ["DISABLE_INSIGHTS_AUTOREFRESH"] = "1"

# Override DATABASE_PATH before importing app modules
import marketing_system.config as cfg
cfg.DATABASE_PATH = cfg.DATA_DIR / "test_marketing.db"
cfg.DATABASE_BACKUP_PATH = cfg.DATA_DIR / "test_backup.json"

# Clean up any previous test DB + backup
for p in [cfg.DATABASE_PATH, cfg.DATABASE_BACKUP_PATH]:
    if p.exists():
        p.unlink()

from marketing_system.database import init_db, execute, fetch, fetch_one
from marketing_system.api.server import app


@pytest.fixture(autouse=True)
def setup_db():
    """Re-initialize DB before each test"""
    for p in [cfg.DATABASE_PATH, cfg.DATABASE_BACKUP_PATH]:
        if p.exists():
            p.unlink()
    init_db()
    # 重置頻率限制，避免同 IP 連續測試（127.0.0.1）互相干擾
    from marketing_system.api.server import _assistant_hits, _contact_hits, _survey_hits, _bootstrap_fails
    _contact_hits.clear()
    _assistant_hits.clear()
    _survey_hits.clear()
    _bootstrap_fails.clear()
    yield


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def admin_client():
    """通過管理員驗證的獨立 client，供管理端 API 測試使用。

    刻意不共用 `client`，否則在同一個測試裡同時要求兩者時，
    一般 client 會沿用管理員 cookie，測不到 401/403 的情境。
    """
    execute(
        "INSERT OR REPLACE INTO users "
        "(username, email, password_hash, salt, token, is_admin, is_active) "
        "VALUES (?, ?, ?, ?, ?, 1, 1)",
        ["sec_admin", "sec_admin@test.com", "x", "s", "sec-admin-token"],
    )
    admin = TestClient(app)
    admin.cookies.set("token", "sec-admin-token")
    return admin


@pytest.fixture
def sample_content():
    return {
        "title": "Test Post",
        "body": "This is a test content body with sufficient length for testing.",
        "platforms": ["telegram", "line"],
        "language": "zh-TW",
        "category": "social",
    }


@pytest.fixture
def sample_contact():
    return {
        "姓名": "王小明",
        "公司": "新創有限公司",
        "聯絡方式": "0912-345-678",
        "Email": "wang@gmail.com",
        "行業別": "電商",
        "備註": "想了解 AI 客服方案",
    }


@pytest.fixture
def sample_kb_entry():
    return {
        "keywords": ["方案", "價格", "費用"],
        "answer": "我們提供三種方案：入門版免費，專業版NT$890/月，企業版NT$5,990/月",
        "language": "zh-TW",
    }


@pytest.fixture
def sample_account():
    return {
        "platform": "telegram",
        "label": "Test Channel",
        "credentials": {"bot_token": "test:token", "chat_id": "-100123456"},
    }

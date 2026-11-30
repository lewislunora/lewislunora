"""國際手機登入 + 跨站 Bearer token 測試"""
from unittest.mock import patch

import pytest

from marketing_system.database import execute, fetch_one
from marketing_system.services import phone_auth


def _enabled(send_mock=None):
    """同時 patch 啟用狀態與簡訊寄送，避免在測試裡真的發簡訊。"""
    enabled = patch("marketing_system.api.server.phone_auth.is_configured", return_value=True)
    if send_mock is None:
        send_mock = patch("marketing_system.api.server.phone_auth.send_sms", return_value=True)
    return enabled, send_mock


class TestNormalize:
    def test_local_taiwan_number(self):
        assert phone_auth.normalize_phone("0912-345 678") == "+886912345678"

    def test_international_number(self):
        assert phone_auth.normalize_phone("+1 (415) 555-0123") == "+14155550123"

    def test_00_prefix(self):
        assert phone_auth.normalize_phone("00816912345678") == "+816912345678"

    def test_invalid_number(self):
        with pytest.raises(ValueError):
            phone_auth.normalize_phone("abc")

    def test_mask(self):
        assert phone_auth.masked("+886912345678").endswith("5678")
        assert "91234567" not in phone_auth.masked("+886912345678")


class TestPhoneEndpoints:
    def test_disabled_returns_503(self, client):
        assert client.get("/api/auth/phone/config").json()["enabled"] is False
        assert client.post("/api/auth/phone/send", json={"phone": "0912345678"}).status_code == 503

    def test_send_and_verify_creates_account(self, client):
        enabled, send = _enabled()
        with enabled, send as sms:
            resp = client.post("/api/auth/phone/send", json={"phone": "0912345678"})
            assert resp.status_code == 200
            assert "5678" in resp.json()["phone"]
            code = sms.call_args[0][1]
            resp = client.post("/api/auth/phone/verify", json={"phone": "0912345678", "code": code})

        assert resp.status_code == 200
        token = resp.json()["token"]
        assert token

        row = fetch_one("SELECT phone_e164, phone_verified FROM users WHERE token=?", (token,))
        assert row["phone_e164"] == "+886912345678"
        assert row["phone_verified"] == 1

        # Bearer 可用在任何需要登入的端點（GH Pages 後台的關鍵）
        assert client.get("/api/auth/me", headers={"Authorization": "Bearer " + token}).status_code == 200

    def test_wrong_code_and_single_use(self, client):
        enabled, send = _enabled()
        with enabled, send as sms:
            client.post("/api/auth/phone/send", json={"phone": "0912345678"})
            code = sms.call_args[0][1]
            bad = client.post("/api/auth/phone/verify", json={"phone": "0912345678", "code": "000000"})
            if code != "000000":
                assert bad.status_code == 400
            assert client.post("/api/auth/phone/verify", json={"phone": "0912345678", "code": code}).status_code == 200
            again = client.post("/api/auth/phone/verify", json={"phone": "0912345678", "code": code})
            assert again.status_code == 400

    def test_resend_rate_limit(self, client):
        enabled, send = _enabled()
        with enabled, send:
            assert client.post("/api/auth/phone/send", json={"phone": "0912345678"}).status_code == 200
            assert client.post("/api/auth/phone/send", json={"phone": "0912345678"}).status_code == 429

    def test_link_phone_to_existing_account(self, admin_client):
        enabled, send = _enabled()
        with enabled, send as sms:
            admin_client.post("/api/auth/phone/send", json={"phone": "0912345678"})
            code = sms.call_args[0][1]
        resp = admin_client.post("/api/auth/phone/link", json={"phone": "0912345678", "code": code})
        assert resp.status_code == 200
        row = fetch_one("SELECT phone_e164 FROM users WHERE token='sec-admin-token'")
        assert row["phone_e164"] == "+886912345678"

    def test_same_phone_can_log_in_again(self, client, monkeypatch):
        enabled, send = _enabled()
        with enabled, send as sms:
            client.post("/api/auth/phone/send", json={"phone": "0912345678"})
            code = sms.call_args[0][1]
            first = client.post("/api/auth/phone/verify", json={"phone": "0912345678", "code": code}).json()
            monkeypatch.setattr(phone_auth, "RESEND_SECONDS", 0)
            client.post("/api/auth/phone/send", json={"phone": "0912345678"})
            code2 = sms.call_args[0][1]
            second = client.post("/api/auth/phone/verify", json={"phone": "0912345678", "code": code2}).json()
            assert first["token"] == second["token"]
        assert fetch_one("SELECT COUNT(*) AS c FROM users")["c"] == 1


class TestBearerAuth:
    def test_admin_check_with_bearer_header(self, client):
        execute(
            "INSERT INTO users (username, email, password_hash, salt, token, is_admin, is_active) "
            "VALUES ('bearer_admin', 'b@test.com', 'x', 's', 'bearer-token', 1, 1)"
        )
        resp = client.get("/api/admin/check", headers={"Authorization": "Bearer bearer-token"})
        assert resp.status_code == 200
        assert resp.json()["admin"] is True

    def test_invalid_bearer_rejected(self, client):
        assert client.get("/api/admin/check", headers={"Authorization": "Bearer nope"}).json()["admin"] is False

    def test_providers_exposes_phone_flag(self, client):
        with patch("marketing_system.api.server.phone_auth.is_configured", return_value=True):
            data = client.get("/api/auth/providers").json()
        assert data["phone"]["enabled"] is True
        assert data["phone"]["default_country"] == "+886"

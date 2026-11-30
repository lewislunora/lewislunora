"""國際手機登入：E.164 號碼正規化 + OTP + 可替換的簡訊供應商。

Providers:
- twilio  : 全球覆蓋最廣，需 TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN / TWILIO_FROM
- webhook : 任何自家簡訊服務，需 SMS_WEBHOOK_URL（可選 SMS_WEBHOOK_TOKEN）
- none    : 關閉；UI 會顯示「尚未開放」，不會產生錯誤

未設定憑證時 is_configured() 回 False，註冊頁不會顯示手機登入。
"""
import datetime
import hashlib
import hmac
import re
import secrets

import requests

from ..config import (
    SMS_PROVIDER, TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_FROM,
    SMS_WEBHOOK_URL, SMS_WEBHOOK_TOKEN, PHONE_DEFAULT_COUNTRY,
)
from ..database import execute, fetch_one

OTP_TTL_SECONDS = 300
RESEND_SECONDS = 60
MAX_ATTEMPTS = 5
IP_HOUR_LIMIT = 20


def is_configured():
    if SMS_PROVIDER == "twilio":
        return bool(TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN and TWILIO_FROM)
    if SMS_PROVIDER == "webhook":
        return bool(SMS_WEBHOOK_URL)
    return False


def normalize_phone(raw):
    """把各國常見寫法轉成 E.164。沒有 + 或 00 時視為默认國碼（預設 +886）。"""
    if not raw:
        raise ValueError("請輸入手機號碼")
    s = re.sub(r"[\s()\-.]", "", str(raw).strip())
    if s.startswith("00"):
        s = "+" + s[2:]
    elif s.startswith("+"):
        pass
    elif s.startswith("0"):
        s = PHONE_DEFAULT_COUNTRY + s[1:]
    elif s.isdigit():
        s = PHONE_DEFAULT_COUNTRY + s
    if not s.startswith("+"):
        raise ValueError("請輸入含國碼的手機號碼，例：+886912345678")
    digits = s[1:]
    if not digits.isdigit() or not 8 <= len(digits) <= 15:
        raise ValueError("手機號碼格式不正確")
    return "+" + digits


def masked(phone):
    if len(phone) <= 8:
        return phone[:2] + "****"
    return "{}{}{}".format(phone[:4], "*" * (len(phone) - 8), phone[-4:])


def _now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _hash(code, salt):
    return hmac.new(salt.encode("utf-8"), code.encode("utf-8"), hashlib.sha256).hexdigest()


def can_send(phone, ip=""):
    last = fetch_one(
        "SELECT created_at FROM phone_otps WHERE phone=? ORDER BY id DESC LIMIT 1", (phone,)
    )
    if last:
        try:
            sent = datetime.datetime.strptime(last["created_at"], "%Y-%m-%d %H:%M:%S")
            now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
            if (now - sent).total_seconds() < RESEND_SECONDS:
                return False
        except (TypeError, ValueError):
            pass
    if ip:
        row = fetch_one(
            "SELECT COUNT(*) AS c FROM phone_otps "
            "WHERE ip=? AND created_at >= datetime('now', '-1 hour')", (ip,)
        )
        if row and row["c"] >= IP_HOUR_LIMIT:
            return False
    return True


def issue(phone, ip=""):
    """建立一組 OTP 並回傳（只透過簡訊送出，永不放進 API 回應）。"""
    code = "{:06d}".format(secrets.randbelow(1000000))
    salt = secrets.token_hex(8)
    expires = (datetime.datetime.now(datetime.timezone.utc)
               + datetime.timedelta(seconds=OTP_TTL_SECONDS)).strftime("%Y-%m-%d %H:%M:%S")
    execute(
        "INSERT INTO phone_otps (phone, code_hash, salt, ip, expires_at) VALUES (?,?,?,?,?)",
        (phone, _hash(code, salt), salt, ip or "", expires),
    )
    return code


def send_sms(phone, code):
    message = "翔川 Neo 驗證碼：{}（5 分鐘內有效，請勿告訴他人）".format(code)
    if SMS_PROVIDER == "twilio":
        sid = TWILIO_ACCOUNT_SID
        resp = requests.post(
            "https://api.twilio.com/2010-04-01/Accounts/{}/Messages.json".format(sid),
            auth=(sid, TWILIO_AUTH_TOKEN),
            data={"From": TWILIO_FROM, "To": phone, "Body": message},
            timeout=15,
        )
        if resp.status_code >= 300:
            raise RuntimeError("簡訊寄送失敗 ({})".format(resp.status_code))
        return True
    if SMS_PROVIDER == "webhook":
        headers = {"Content-Type": "application/json"}
        if SMS_WEBHOOK_TOKEN:
            headers["Authorization"] = "Bearer " + SMS_WEBHOOK_TOKEN
        resp = requests.post(
            SMS_WEBHOOK_URL,
            json={"to": phone, "code": code, "message": message},
            headers=headers,
            timeout=15,
        )
        if resp.status_code >= 300:
            raise RuntimeError("簡訊寄送失敗 ({})".format(resp.status_code))
        return True
    raise RuntimeError("簡訊服務尚未設定")


def verify(phone, code):
    """回傳 (是否成功, 錯誤訊息)。驗證碼只能用一次。"""
    row = fetch_one(
        "SELECT * FROM phone_otps WHERE phone=? AND consumed=0 ORDER BY id DESC LIMIT 1", (phone,)
    )
    if not row:
        return False, "請先索取驗證碼"
    if row["expires_at"] < _now():
        return False, "驗證碼已過期，請重新索取"
    if row["attempts"] >= MAX_ATTEMPTS:
        return False, "嘗試次數過多，請重新索取"
    execute("UPDATE phone_otps SET attempts=attempts+1 WHERE id=?", (row["id"],))
    if not hmac.compare_digest(row["code_hash"], _hash(str(code).strip(), row["salt"])):
        return False, "驗證碼不正確"
    execute("UPDATE phone_otps SET consumed=1 WHERE id=?", (row["id"],))
    return True, ""

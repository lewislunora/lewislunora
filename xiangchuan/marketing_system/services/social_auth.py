"""Social login (OAuth2 / Telegram Login Widget) helpers.

Providers:
- google   : Gmail / Google 帳號登入 (OAuth2)
- facebook : Facebook 登入 (OAuth2)
- line     : LINE Login (OAuth2, 使用 LINE Login channel)
- telegram : Telegram Login Widget (無 OAuth redirect，驗證 HMAC)

設定請見 README「社群登入」章節。所有 client id/secret 都從環境變數讀取。
"""
import base64
import hashlib
import hmac
import os
import secrets
import urllib.parse

from ..config import (
    BASE_URL,
    GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET,
    FACEBOOK_APP_ID, FACEBOOK_APP_SECRET,
    INSTAGRAM_APP_ID, INSTAGRAM_APP_SECRET,
    LINE_LOGIN_CHANNEL_ID, LINE_LOGIN_CHANNEL_SECRET,
    TELEGRAM_BOT_TOKEN, TELEGRAM_BOT_USERNAME,
)

PROVIDER_LABELS = {
    "google": "Google / Gmail",
    "facebook": "Facebook",
    "instagram": "Instagram",
    "line": "LINE",
    "telegram": "Telegram",
    "github": "GitHub",
    "discord": "Discord",
    "microsoft": "Microsoft",
}

FB_API_VERSION = "v21.0"

# 免費 OAuth 2.0 登入所需的環境變數（可由站內金庫覆寫， hydrate_env 會寫回 os.environ）。
OAUTH_ENV = {
    "google": ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"),
    "line": ("LINE_LOGIN_CHANNEL_ID", "LINE_LOGIN_CHANNEL_SECRET"),
    "facebook": ("FACEBOOK_APP_ID", "FACEBOOK_APP_SECRET"),
    "instagram": ("INSTAGRAM_APP_ID", "INSTAGRAM_APP_SECRET"),
    "github": ("GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET"),
    "discord": ("DISCORD_CLIENT_ID", "DISCORD_CLIENT_SECRET"),
    "microsoft": ("MICROSOFT_CLIENT_ID", "MICROSOFT_CLIENT_SECRET"),
}


def _cred(env_name, fallback):
    """優先讀 env / 金庫覆寫，其次讀模組常數（向後相容既有設定與測試）。"""
    return (os.environ.get(env_name) or "").strip() or (fallback or "")


def oauth_credentials(provider):
    """回傳 (client_id, client_secret)；環境變數或站內金庫皆可使用。"""
    if provider == "google":
        return _cred("GOOGLE_CLIENT_ID", GOOGLE_CLIENT_ID), _cred("GOOGLE_CLIENT_SECRET", GOOGLE_CLIENT_SECRET)
    if provider == "line":
        return _cred("LINE_LOGIN_CHANNEL_ID", LINE_LOGIN_CHANNEL_ID), _cred("LINE_LOGIN_CHANNEL_SECRET", LINE_LOGIN_CHANNEL_SECRET)
    if provider == "facebook":
        return _cred("FACEBOOK_APP_ID", FACEBOOK_APP_ID), _cred("FACEBOOK_APP_SECRET", FACEBOOK_APP_SECRET)
    if provider == "instagram":
        return _cred("INSTAGRAM_APP_ID", INSTAGRAM_APP_ID), _cred("INSTAGRAM_APP_SECRET", INSTAGRAM_APP_SECRET)
    if provider == "github":
        return _cred("GITHUB_CLIENT_ID", ""), _cred("GITHUB_CLIENT_SECRET", "")
    if provider == "discord":
        return _cred("DISCORD_CLIENT_ID", ""), _cred("DISCORD_CLIENT_SECRET", "")
    if provider == "microsoft":
        return _cred("MICROSOFT_CLIENT_ID", ""), _cred("MICROSOFT_CLIENT_SECRET", "")
    return "", ""


def missing_oauth_env(provider):
    """回傳尚未設定的環境變數名稱清單（只回名稱，不回值）。"""
    names = OAUTH_ENV.get(provider, ())
    if not names:
        return []
    cid, csec = oauth_credentials(provider)
    missing = []
    if not cid:
        missing.append(names[0])
    if not csec:
        missing.append(names[1])
    return missing


def is_configured(provider):
    if provider in OAUTH_ENV:
        cid, csec = oauth_credentials(provider)
        return bool(cid and csec)
    if provider == "telegram":
        return bool(_cred("TELEGRAM_BOT_TOKEN", TELEGRAM_BOT_TOKEN) and
                    _cred("TELEGRAM_BOT_USERNAME", TELEGRAM_BOT_USERNAME))
    return False


def configured_providers():
    return [p for p in ("google", "line", "github", "discord", "microsoft",
                        "facebook", "instagram", "telegram") if is_configured(p)]


def callback_uri(provider):
    return f"{BASE_URL}/api/auth/oauth/{provider}/callback"


# 回跳白名單用「精確 host」比對，不用字首比對（避免 github.io.evil.com / github.io@evil.com）
ALLOWED_NEXT_HOSTS = {
    "lewislunora.github.io": ("https",),
    "lewislunora.onrender.com": ("https",),
    "localhost": ("http", "https"),
    "127.0.0.1": ("http", "https"),
    "testserver": ("http", "https"),
}


def _allowed_next(path):
    """允許站內路徑或本站 / GH Pages 完整網址，避免開放轉址。"""
    if not path or path.startswith("//") or "\\" in path or "\r" in path or "\n" in path:
        return False
    if path.startswith("/"):
        return True
    parts = urllib.parse.urlsplit(path)
    schemes = ALLOWED_NEXT_HOSTS.get((parts.hostname or "").lower())
    if not schemes or parts.scheme.lower() not in schemes or "@" in parts.netloc:
        return False
    try:
        port = parts.port
    except ValueError:
        return False
    if parts.hostname in ("localhost", "127.0.0.1", "testserver"):
        return True
    return parts.scheme.lower() == "https" and port in (None, 443)


def _csrf_state(next_path):
    """產生 state (含 CSRF token 與回跳路徑)。"""
    return {
        "state": secrets.token_urlsafe(24),
        "next": next_path if _allowed_next(next_path) else "/login.html",
    }


def encode_next(path):
    """base64url 編碼回跳路徑 (cookie 值不含特殊字元)。"""
    return base64.urlsafe_b64encode(path.encode()).decode()


def decode_next(raw):
    if not raw:
        return "/login.html"
    try:
        path = base64.urlsafe_b64decode(raw.encode()).decode()
    except Exception:
        return "/login.html"
    return path if _allowed_next(path) else "/login.html"


def authorize_url(provider, next_path=None, redirect_uri=None):
    """回傳該 provider 的 OAuth 授權網址 + state cookie 內容。"""
    state = _csrf_state(next_path)
    cid, _ = oauth_credentials(provider)
    cb = redirect_uri or callback_uri(provider)
    if provider == "google":
        params = {
            "client_id": cid,
            "redirect_uri": cb,
            "response_type": "code",
            "scope": "openid email profile",
            "access_type": "online",
            "prompt": "select_account",
            "state": state["state"],
        }
        url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(params)
    elif provider == "facebook":
        params = {
            "client_id": cid,
            "redirect_uri": cb,
            "response_type": "code",
            "scope": "email",
            "state": state["state"],
        }
        url = f"https://www.facebook.com/{FB_API_VERSION}/dialog/oauth?" + urllib.parse.urlencode(params)
    elif provider == "instagram":
        params = {
            "client_id": cid,
            "redirect_uri": cb,
            "response_type": "code",
            "scope": "instagram_business_basic",
            "state": state["state"],
        }
        url = "https://api.instagram.com/oauth/authorize?" + urllib.parse.urlencode(params)
    elif provider == "line":
        params = {
            "client_id": cid,
            "redirect_uri": cb,
            "response_type": "code",
            "scope": "profile openid",
            "state": state["state"],
        }
        url = "https://access.line.me/oauth2/v2.1/authorize?" + urllib.parse.urlencode(params)
    elif provider == "github":
        params = {
            "client_id": cid,
            "redirect_uri": cb,
            "scope": "read:user user:email",
            "state": state["state"],
        }
        url = "https://github.com/login/oauth/authorize?" + urllib.parse.urlencode(params)
    elif provider == "discord":
        params = {
            "client_id": cid,
            "redirect_uri": cb,
            "response_type": "code",
            "scope": "identify email",
            "state": state["state"],
        }
        url = "https://discord.com/oauth2/authorize?" + urllib.parse.urlencode(params)
    elif provider == "microsoft":
        params = {
            "client_id": cid,
            "redirect_uri": cb,
            "response_type": "code",
            "scope": "openid profile email User.Read",
            "response_mode": "query",
            "state": state["state"],
        }
        url = "https://login.microsoftonline.com/common/oauth2/v2.0/authorize?" + urllib.parse.urlencode(params)
    else:
        raise ValueError(f"不支援的登入方式: {provider}")
    return url, state


def _token_exchange(provider, code, token_url, data, redirect_uri=None):
    import requests
    data["code"] = code
    data["redirect_uri"] = redirect_uri or callback_uri(provider)
    data["grant_type"] = "authorization_code"
    resp = requests.post(token_url, data=data,
                         headers={"Accept": "application/json"}, timeout=20)
    if resp.status_code != 200:
        raise RuntimeError(f"Token 交換失敗 ({provider}): {resp.status_code} {resp.text[:200]}")
    try:
        return resp.json()
    except ValueError:
        return {k: v[0] for k, v in urllib.parse.parse_qs(resp.text).items()}


def exchange_and_profile(provider, code, redirect_uri=None):
    """用 authorization code 換取使用者資料。

    回傳 dict: {provider_id, name, email, avatar}
    """
    import requests
    cid, csec = oauth_credentials(provider)
    if provider == "google":
        tokens = _token_exchange("google", code, "https://oauth2.googleapis.com/token", {
            "client_id": cid,
            "client_secret": csec,
        }, redirect_uri=redirect_uri)
        resp = requests.get("https://www.googleapis.com/oauth2/v3/userinfo",
                            headers={"Authorization": f"Bearer {tokens['access_token']}"}, timeout=20)
        resp.raise_for_status()
        u = resp.json()
        return {"provider_id": str(u["sub"]), "name": u.get("name") or u.get("email") or "",
                "email": (u.get("email") or "").lower(), "avatar": u.get("picture") or ""}
    if provider == "facebook":
        tokens = _token_exchange("facebook", code, f"https://graph.facebook.com/{FB_API_VERSION}/oauth/access_token", {
            "client_id": cid,
            "client_secret": csec,
        }, redirect_uri=redirect_uri)
        resp = requests.get(
            f"https://graph.facebook.com/{FB_API_VERSION}/me",
            params={"fields": "id,name,email,picture.type(large)", "access_token": tokens["access_token"]},
            timeout=20)
        resp.raise_for_status()
        u = resp.json()
        avatar = ""
        if u.get("picture") and u["picture"].get("data") and u["picture"]["data"].get("url"):
            avatar = u["picture"]["data"]["url"]
        return {"provider_id": str(u["id"]), "name": u.get("name") or "",
                "email": (u.get("email") or "").lower(), "avatar": avatar}
    if provider == "line":
        tokens = _token_exchange("line", code, "https://api.line.me/oauth2/v2.1/token", {
            "client_id": cid,
            "client_secret": csec,
        }, redirect_uri=redirect_uri)
        resp = requests.get("https://api.line.me/v2/profile",
                            headers={"Authorization": f"Bearer {tokens['access_token']}"}, timeout=20)
        resp.raise_for_status()
        u = resp.json()
        return {"provider_id": str(u["userId"]), "name": u.get("displayName") or "",
                "email": "", "avatar": u.get("pictureUrl") or ""}
    if provider == "instagram":
        tokens = _token_exchange("instagram", code, "https://api.instagram.com/oauth/access_token", {
            "client_id": cid,
            "client_secret": csec,
        }, redirect_uri=redirect_uri)
        ig_user_id = tokens.get("user_id")
        access_token = tokens.get("access_token", "")
        if not ig_user_id:
            raise RuntimeError("Instagram 未回傳 user_id")
        resp = requests.get("https://graph.instagram.com/me",
                            params={"fields": "id,username,account_type,profile_picture_url",
                                    "access_token": access_token}, timeout=20)
        resp.raise_for_status()
        u = resp.json()
        return {"provider_id": str(u.get("id") or ig_user_id),
                "name": u.get("username") or "Instagram 使用者",
                "email": "", "avatar": u.get("profile_picture_url") or ""}
    if provider == "github":
        tokens = _token_exchange("github", code, "https://github.com/login/oauth/access_token", {
            "client_id": cid,
            "client_secret": csec,
        }, redirect_uri=redirect_uri)
        token = tokens.get("access_token")
        if not token:
            raise RuntimeError("GitHub 未回傳 access_token")
        headers = {"Authorization": f"Bearer {token}",
                   "Accept": "application/vnd.github+json"}
        resp = requests.get("https://api.github.com/user", headers=headers, timeout=20)
        resp.raise_for_status()
        u = resp.json()
        email = (u.get("email") or "").lower()
        if not email:
            emails = requests.get("https://api.github.com/user/emails", headers=headers, timeout=20)
            if emails.status_code == 200:
                for row in emails.json():
                    if row.get("primary") and row.get("verified"):
                        email = (row.get("email") or "").lower()
                        break
        return {"provider_id": str(u["id"]),
                "name": u.get("name") or u.get("login") or "",
                "email": email, "avatar": u.get("avatar_url") or ""}
    if provider == "discord":
        tokens = _token_exchange("discord", code, "https://discord.com/api/oauth2/token", {
            "client_id": cid,
            "client_secret": csec,
        }, redirect_uri=redirect_uri)
        resp = requests.get("https://discord.com/api/users/@me",
                            headers={"Authorization": f"Bearer {tokens['access_token']}"}, timeout=20)
        resp.raise_for_status()
        u = resp.json()
        avatar = ""
        if u.get("avatar"):
            avatar = f"https://cdn.discordapp.com/avatars/{u['id']}/{u['avatar']}.png"
        return {"provider_id": str(u["id"]),
                "name": u.get("global_name") or u.get("username") or "",
                "email": (u.get("email") or "").lower(), "avatar": avatar}
    if provider == "microsoft":
        tokens = _token_exchange("microsoft", code,
                                 "https://login.microsoftonline.com/common/oauth2/v2.0/token", {
            "client_id": cid,
            "client_secret": csec,
        }, redirect_uri=redirect_uri)
        resp = requests.get("https://graph.microsoft.com/v1.0/me",
                            headers={"Authorization": f"Bearer {tokens['access_token']}"}, timeout=20)
        resp.raise_for_status()
        u = resp.json()
        return {"provider_id": str(u["id"]),
                "name": u.get("displayName") or "",
                "email": (u.get("mail") or u.get("userPrincipalName") or "").lower(),
                "avatar": ""}
    raise ValueError(f"不支援的登入方式: {provider}")


def verify_telegram(data):
    """驗證 Telegram Login Widget 回傳的表單資料。

    data 為 dict，需包含 id / first_name / auth_date / hash，
    （optionally: last_name / username / photo_url）。
    驗證成功回傳 profile dict，失敗拋出 ValueError。
    """
    received = data.get("hash", "")
    if not received or not data.get("id") or not data.get("auth_date"):
        raise ValueError("Telegram 回傳資料不完整")
    items = [(k, v) for k, v in data.items() if k != "hash"]
    items.sort()
    check_string = "\n".join(f"{k}={v}" for k, v in items)
    secret = hashlib.sha256(_cred("TELEGRAM_BOT_TOKEN", TELEGRAM_BOT_TOKEN).encode()).digest()
    expected = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received):
        raise ValueError("Telegram 資料驗證失敗")
    try:
        if int(data["auth_date"]) < int(__import__("time").time()) - 86400:
            raise ValueError("Telegram 登入已過期")
    except (TypeError, ValueError):
        pass
    photo = data.get("photo_url", "")
    name = " ".join(x for x in [data.get("first_name", ""), data.get("last_name", "")] if x)
    return {"provider_id": str(data["id"]), "name": name,
            "email": "", "avatar": photo, "username": data.get("username", "")}

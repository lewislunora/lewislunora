"""註冊 API：正常註冊、重複 Email、缺欄位。"""


def test_register_login_and_me(client):
    r = client.post("/api/auth/register", json={"email": "NewUser@Example.com", "password": "pw123"})
    assert r.status_code == 200
    data = r.json()
    assert data["email"] == "newuser@example.com"
    assert isinstance(data["token"], str) and len(data["token"]) >= 16

    login = client.post("/api/auth/login", json={"email": "newuser@example.com", "password": "pw123"})
    assert login.status_code == 200
    assert login.json()["token"] == data["token"]

    me = client.get(f"/api/auth/me?token={data['token']}")
    assert me.status_code == 200
    assert me.json()["email"] == "newuser@example.com"


def test_register_duplicate_email_returns_409(client):
    first = client.post("/api/auth/register", json={"email": "dup@example.com", "password": "pw123"})
    assert first.status_code == 200

    dup = client.post("/api/auth/register", json={"email": "DUP@example.com", "password": "pw999"})
    assert dup.status_code == 409
    assert "已經註冊過" in dup.json()["detail"]


def test_register_missing_fields_returns_422(client):
    missing_password = client.post("/api/auth/register", json={"email": "x@example.com"})
    assert missing_password.status_code == 422

    missing_email = client.post("/api/auth/register", json={"password": "pw123"})
    assert missing_email.status_code == 422

    bad_email = client.post("/api/auth/register", json={"email": "not-an-email", "password": "pw123"})
    assert bad_email.status_code == 400

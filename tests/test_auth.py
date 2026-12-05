from conftest import csrf, make_client, signup, user_by_email


def test_signup_login_logout(client):
    r = signup(client)
    assert r.status_code == 303 and r.headers["location"] == "/dashboard"
    u = user_by_email("u@example.com")
    assert u and u.password_hash.startswith("$2") and u.balance_micro == 0
    assert client.get("/dashboard").status_code == 200
    tok = csrf(client, "/dashboard")
    client.post("/logout", data={"csrf_token": tok})
    r = client.get("/dashboard", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
    tok = csrf(client, "/login")
    r = client.post("/login", data={"email": "U@Example.com", "password": "password123",
                                    "csrf_token": tok}, follow_redirects=False)
    assert r.status_code == 303
    assert client.get("/dashboard").status_code == 200


def test_login_wrong_password(client):
    signup(client)
    with make_client() as c2:
        tok = csrf(c2)
        r = c2.post("/login", data={"email": "u@example.com", "password": "nope-nope",
                                    "csrf_token": tok}, follow_redirects=False)
        assert r.status_code == 400
        assert c2.get("/dashboard", follow_redirects=False).status_code == 303


def test_duplicate_email_and_validation(client):
    signup(client)
    with make_client() as c2:
        assert signup(c2).status_code == 400  # taken
        assert signup(c2, email="bad-email").status_code == 400
        assert signup(c2, email="x@y.com", password="short").status_code == 400


def test_csrf_required(client):
    client.get("/signup")
    r = client.post("/signup", data={"email": "a@b.com", "password": "password123"})
    assert r.status_code == 403
    r = client.post("/signup", data={"email": "a@b.com", "password": "password123",
                                     "csrf_token": "forged"})
    assert r.status_code == 403
    assert user_by_email("a@b.com") is None


def test_registration_closed(client):
    from app.db import SessionLocal
    from app.services.settings import set_setting
    with SessionLocal() as s:
        set_setting(s, "registration_open", False)
        s.commit()
    assert signup(client).status_code == 403


def test_login_rate_limited(client):
    signup(client)
    with make_client(ip="5.5.5.5") as c2:
        tok = csrf(c2)
        codes = [c2.post("/login", data={"email": "u@example.com", "password": "bad-bad-bad",
                                         "csrf_token": tok}).status_code for _ in range(12)]
        assert 429 in codes

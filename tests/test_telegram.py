import time

from app.config import config
from app.db import SessionLocal
from app.models import User
from app.security import build_telegram_init_data, verify_telegram_init_data
from conftest import csrf, signup, user_by_email

TG_USER = {"id": 777000111, "first_name": "Ali", "username": "ali_tg", "language_code": "ar"}


def test_verify_valid_initdata():
    init = build_telegram_init_data(TG_USER, config.BOT_TOKEN)
    data = verify_telegram_init_data(init)
    assert data and data["user"]["id"] == TG_USER["id"]


def test_verify_rejects_tampered_wrong_token_and_expired():
    init = build_telegram_init_data(TG_USER, config.BOT_TOKEN)
    tampered = init.replace("ali_tg", "evil_tg")
    assert verify_telegram_init_data(tampered) is None
    assert verify_telegram_init_data(build_telegram_init_data(TG_USER, "999:OTHER")) is None
    old = build_telegram_init_data(TG_USER, config.BOT_TOKEN, auth_date=int(time.time()) - 3 * 86400)
    assert verify_telegram_init_data(old) is None
    assert verify_telegram_init_data("") is None
    assert verify_telegram_init_data("garbage") is None


def test_telegram_endpoint_registers_and_logs_in(client):
    tok = csrf(client, "/")
    init = build_telegram_init_data(TG_USER, config.BOT_TOKEN)
    r = client.post("/auth/telegram", json={"init_data": init}, headers={"X-CSRF-Token": tok})
    assert r.status_code == 200 and r.json()["created"] is True
    assert client.get("/dashboard").status_code == 200
    # second login reuses account
    r = client.post("/auth/telegram", json={"init_data": init}, headers={"X-CSRF-Token": tok})
    assert r.json()["created"] is False
    with SessionLocal() as s:
        assert s.query(User).filter(User.tg_id == TG_USER["id"]).count() == 1


def test_telegram_endpoint_rejects_bad_signature(client):
    tok = csrf(client, "/")
    init = build_telegram_init_data(TG_USER, "999:OTHER")
    r = client.post("/auth/telegram", json={"init_data": init}, headers={"X-CSRF-Token": tok})
    assert r.status_code == 401
    assert client.get("/dashboard", follow_redirects=False).status_code == 303


def test_telegram_start_param_referral(client):
    signup(client, email="inviter@example.com")
    inviter = user_by_email("inviter@example.com")
    from conftest import make_client
    with make_client(ip="8.8.4.4") as c2:
        tok = csrf(c2, "/")
        init = build_telegram_init_data({"id": 42, "first_name": "Bob"}, config.BOT_TOKEN,
                                        extra={"start_param": f"ref_{inviter.ref_code}"})
        r = c2.post("/auth/telegram", json={"init_data": init}, headers={"X-CSRF-Token": tok})
        assert r.status_code == 200
    with SessionLocal() as s:
        assert s.query(User).filter(User.tg_id == 42).first().referrer_id == inviter.id

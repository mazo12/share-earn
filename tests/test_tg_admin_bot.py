import asyncio

from app.config import config
from app.db import SessionLocal
from app.models import Admin, User, Withdrawal
from app.security import build_telegram_init_data
from conftest import csrf, make_client, signup, user_by_email

ADMIN_TG = 81918540


def tg_login(c, tg_id, path="/", extra_payload=None, **extra):
    tok = csrf(c, path)
    init = build_telegram_init_data({"id": tg_id, "first_name": "T"}, config.BOT_TOKEN, extra=extra or None)
    body = {"init_data": init, **(extra_payload or {})}
    return c.post("/auth/telegram", json=body, headers={"X-CSRF-Token": tok})


def test_admin_ids_parsed():
    assert config.ADMIN_TELEGRAM_IDS == {ADMIN_TG}


def test_listed_telegram_user_is_admin_without_password(client):
    assert client.get("/admin", follow_redirects=False).status_code == 303
    r = tg_login(client, ADMIN_TG, path="/admin/login")
    assert r.status_code == 200 and r.json()["admin"] is True
    assert client.get("/admin").status_code == 200
    assert client.get("/admin/withdrawals").status_code == 200
    with SessionLocal() as s:
        a = s.query(Admin).filter(Admin.username == f"tg_{ADMIN_TG}").one()
        assert a.is_super
    tg_login(client, ADMIN_TG)  # second login reuses the same admin row
    with SessionLocal() as s:
        assert s.query(Admin).filter(Admin.username == f"tg_{ADMIN_TG}").count() == 1


def test_unlisted_or_forged_telegram_user_is_not_admin(client):
    r = tg_login(client, 111222333)
    assert r.status_code == 200 and r.json()["admin"] is False
    assert client.get("/admin", follow_redirects=False).status_code == 303
    with make_client(ip="8.8.8.1") as c2:  # forged signature for the admin id
        tok = csrf(c2, "/admin/login")
        init = build_telegram_init_data({"id": ADMIN_TG, "first_name": "X"}, "999:WRONG")
        assert c2.post("/auth/telegram", json={"init_data": init},
                       headers={"X-CSRF-Token": tok}).status_code == 401
        assert c2.get("/admin", follow_redirects=False).status_code == 303


def test_admin_login_page_has_telegram_autologin(client):
    r = client.get("/admin/login")
    assert "telegram-web-app.js" in r.text and "/static/js/app.js" in r.text


def test_bot_button_ref_param_registers_referral(client):
    signup(client, email="inv@example.com")
    code = user_by_email("inv@example.com").ref_code
    with make_client(ip="8.8.8.2") as c2:   # bot opens WEBAPP_URL?ref=<code>; JS forwards ref
        assert tg_login(c2, 555, extra_payload={"ref": code}).status_code == 200
    with make_client(ip="8.8.8.3") as c3:   # or landing ?ref= stores it in the session
        c3.get(f"/?ref={code}")
        assert tg_login(c3, 556).status_code == 200
    inv = user_by_email("inv@example.com")
    with SessionLocal() as s:
        assert s.query(User).filter(User.tg_id == 555).one().referrer_id == inv.id
        assert s.query(User).filter(User.tg_id == 556).one().referrer_id == inv.id


def test_bot_helpers_and_withdrawal_notifications(client):
    import bot
    assert bot.parse_ref("ref_AbC12345") == "AbC12345" and bot.parse_ref("AbC12345") == "AbC12345"
    assert bot.parse_ref("bad code!") is None and bot.parse_ref(None) is None
    kb = bot.start_keyboard("AbC12345")
    assert kb.inline_keyboard[0][0].web_app.url == "https://app.example.com/?ref=AbC12345"
    assert bot.start_keyboard(None).inline_keyboard[0][0].web_app.url == "https://app.example.com/"
    assert "صديق" in bot.welcome_text("X", "ar", True) and "Welcome" in bot.welcome_text("X", "en", False)

    signup(client)
    uid = user_by_email("u@example.com").id
    with SessionLocal() as s:
        s.add(Withdrawal(user_id=uid, amount_micro=1_000_000, method="TON", address="UQold"))
        s.commit()
    assert bot.fetch_new_withdrawals() == []          # first run sets cursor, ignores old ones
    with SessionLocal() as s:
        s.add(Withdrawal(user_id=uid, amount_micro=7_500_000, method="USDT_TRC20", address="Tnew<x>"))
        s.commit()

    class FakeBot:
        def __init__(self): self.sent = []
        async def send_message(self, chat_id, text, reply_markup=None): self.sent.append((chat_id, text))

    fb = FakeBot()
    assert asyncio.run(bot.notify_admins_once(fb)) == 1
    chat_id, text = fb.sent[0]
    assert chat_id == ADMIN_TG and "$7.50" in text and "Tnew&lt;x&gt;" in text
    assert asyncio.run(bot.notify_admins_once(fb)) == 0  # not repeated

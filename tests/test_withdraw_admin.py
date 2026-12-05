import re

from app.db import SessionLocal
from app.models import Admin, Campaign, Transaction, User, Withdrawal
from conftest import admin_login, csrf, make_client, signup, user_by_email

TRC = "TJRabPrwbZy45sbavfcjinPJC18kjpRTv8"  # 34 chars, base58 format (example)
TON = "UQ" + "A" * 46


def give(email, micro):
    with SessionLocal() as s:
        u = s.query(User).filter(User.email == email).first()
        u.balance_micro = micro
        s.commit()


def withdraw(c, amount, method="USDT_TRC20", address=TRC):
    tok = csrf(c, "/withdraw")
    return c.post("/withdraw", data={"amount": amount, "method": method, "address": address,
                                     "csrf_token": tok}, follow_redirects=True)


def test_withdraw_validation_and_balance_debit(client):
    signup(client)
    give("u@example.com", 20_000_000)
    withdraw(client, "1.00")                      # below $5 min
    withdraw(client, "6", address="not-an-address")
    withdraw(client, "50")                        # more than balance
    with SessionLocal() as s:
        assert s.query(Withdrawal).count() == 0
    assert user_by_email("u@example.com").balance_micro == 20_000_000
    r = withdraw(client, "7.5")
    assert r.status_code == 200
    assert user_by_email("u@example.com").balance_micro == 12_500_000
    withdraw(client, "5", method="TON", address=TON)  # second pending blocked
    with SessionLocal() as s:
        ws = s.query(Withdrawal).all()
        assert len(ws) == 1 and ws[0].status == "pending" and ws[0].amount_micro == 7_500_000
        assert s.query(Transaction).filter(Transaction.kind == "withdraw").one().amount_micro == -7_500_000


def test_admin_approve_and_reject_balance_correctness(client):
    signup(client)
    give("u@example.com", 20_000_000)
    withdraw(client, "10")
    with make_client(ip="10.0.0.1") as a:
        assert admin_login(a).status_code == 303
        with SessionLocal() as s:
            wid = s.query(Withdrawal).one().id
        tok = csrf(a, "/admin/withdrawals")
        a.post(f"/admin/withdrawals/{wid}/approve", data={"tx_hash": "abc123", "csrf_token": tok})
        a.post(f"/admin/withdrawals/{wid}/approve", data={"tx_hash": "dup", "csrf_token": tok})
        a.post(f"/admin/withdrawals/{wid}/reject", data={"note": "late", "csrf_token": tok})  # no-op
        with SessionLocal() as s:
            w = s.get(Withdrawal, wid)
            assert w.status == "approved" and w.tx_hash == "abc123"
        assert user_by_email("u@example.com").balance_micro == 10_000_000
        # second withdrawal, rejected -> refunded exactly once
        withdraw(client, "8", method="TON", address=TON)
        assert user_by_email("u@example.com").balance_micro == 2_000_000
        with SessionLocal() as s:
            wid2 = s.query(Withdrawal).filter(Withdrawal.status == "pending").one().id
        a.post(f"/admin/withdrawals/{wid2}/reject", data={"note": "bad", "csrf_token": tok})
        a.post(f"/admin/withdrawals/{wid2}/reject", data={"note": "bad", "csrf_token": tok})
        a.post(f"/admin/withdrawals/{wid2}/approve", data={"tx_hash": "x", "csrf_token": tok})
        assert user_by_email("u@example.com").balance_micro == 10_000_000
        with SessionLocal() as s:
            assert s.get(Withdrawal, wid2).status == "rejected"
            assert s.query(Transaction).filter(Transaction.kind == "refund").count() == 1
    assert "abc123" in client.get("/withdraw").text


def test_admin_auth_required_and_wrong_password(client):
    for path in ("/admin", "/admin/users", "/admin/withdrawals", "/admin/settings", "/admin/campaigns"):
        r = client.get(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/admin/login", path
    assert admin_login(client, password="wrong").status_code == 400
    signup(client)  # a normal user session is not an admin session
    assert client.get("/admin", follow_redirects=False).status_code == 303
    tok = csrf(client, "/dashboard")
    r = client.post("/admin/users/1/balance", data={"delta": "100", "reason": "x", "csrf_token": tok},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin/login"
    assert user_by_email("u@example.com").balance_micro == 0


def test_admin_crud_ban_balance_settings(client):
    signup(client)
    uid = user_by_email("u@example.com").id
    with make_client(ip="10.0.0.1") as a:
        admin_login(a)
        assert a.get("/admin").status_code == 200
        tok = csrf(a, "/admin/campaigns/new")
        r = a.post("/admin/campaigns/new", data={
            "title": "Promo", "video_type": "youtube", "video_url": "https://youtu.be/dQw4w9WgXcQ",
            "rate_t1": "3", "rate_t2": "", "rate_t3": "0.5", "max_views": "1000", "budget": "50",
            "expires_at": "2099-01-01T00:00", "active": "on", "csrf_token": tok}, follow_redirects=False)
        assert r.status_code == 303
        with SessionLocal() as s:
            c = s.query(Campaign).one()
            assert c.rate_t1_micro == 3_000_000 and c.rate_t2_micro is None and c.rate_t3_micro == 500_000
            assert c.budget_micro == 50_000_000 and c.max_views == 1000
        # upload campaign with a file
        r = a.post("/admin/campaigns/new", data={"title": "Up", "video_type": "upload", "active": "on",
                                                 "csrf_token": tok},
                   files={"video_file": ("clip.mp4", b"\x00\x00\x00\x18ftypmp42", "video/mp4")},
                   follow_redirects=False)
        assert r.status_code == 303
        with SessionLocal() as s:
            up = s.query(Campaign).filter(Campaign.title == "Up").one()
            assert up.video_url.startswith("/media/") and up.video_type == "upload"
        assert a.get(up.video_url).status_code == 200
        # balance edit with reason
        a.post(f"/admin/users/{uid}/balance", data={"delta": "2.5", "reason": "bonus", "csrf_token": tok})
        a.post(f"/admin/users/{uid}/balance", data={"delta": "-0.5", "reason": "fix", "csrf_token": tok})
        assert user_by_email("u@example.com").balance_micro == 2_000_000
        with SessionLocal() as s:
            notes = [t.note for t in s.query(Transaction).filter(Transaction.kind == "admin_adjust")]
            assert notes == ["bonus", "fix"]
        # tiers
        a.post("/admin/tiers", data={"rate_1": "3", "rate_2": "1.5", "rate_3": "0.5",
                                     "countries_1": "us, gb ,xx1", "countries_2": "FR", "countries_3": "",
                                     "name_1": "T1", "name_2": "T2", "name_3": "T3", "csrf_token": tok})
        from app.models import Tier
        with SessionLocal() as s:
            assert s.get(Tier, 1).rate_micro == 3_000_000 and s.get(Tier, 1).countries == "GB,US"
        # settings
        r = a.post("/admin/settings", data={"site_name": "MyEarn", "min_withdraw": "2", "referral_percent": "15",
                                            "min_watch_seconds": "20", "daily_cap_per_link": "100",
                                            "daily_cap_per_ip": "5", "unique_window_hours": "24",
                                            "lang_ar": "on", "lang_en": "on", "default_lang": "en",
                                            "method_TON": "on", "registration_open": "on",
                                            "announcement_en": "Hello!", "csrf_token": tok})
        from app.services.settings import load_settings
        with SessionLocal() as s:
            st = load_settings(s)
            assert st.site_name == "MyEarn" and st.min_withdraw_micro == 2_000_000
            assert st.min_watch_seconds == 20 and str(st.referral_percent) == "15"
            assert st.method_list == ["TON"] and st.default_lang == "en" and not st.maintenance
        # ad slots
        a.post("/admin/ads", data={"html_head": "<script>var AD_HEAD=1</script>", "enabled_head": "on",
                                   "csrf_token": tok})
        # ban
        a.post(f"/admin/users/{uid}/ban", data={"reason": "fraud", "csrf_token": tok})
    # banned user is logged out and cannot log back in
    assert client.get("/dashboard", follow_redirects=False).status_code == 303
    tok = csrf(client, "/login")
    r = client.post("/login", data={"email": "u@example.com", "password": "password123", "csrf_token": tok})
    assert r.status_code == 403


def test_admin_password_change_and_multi_admin(client):
    admin_login(client)
    tok = csrf(client, "/admin/password")
    client.post("/admin/password", data={"current_password": "admin-pass-123",
                                         "new_password": "brand-new-pass-1", "csrf_token": tok})
    client.post("/admin/admins", data={"username": "mod", "password": "moderator-pass", "csrf_token": tok})
    with SessionLocal() as s:
        assert s.query(Admin).count() == 2
    with make_client(ip="10.0.0.9") as c2:
        assert admin_login(c2, password="admin-pass-123").status_code == 400
        assert admin_login(c2, password="brand-new-pass-1").status_code == 303


def test_maintenance_mode(client):
    from app.services.settings import set_setting
    with SessionLocal() as s:
        set_setting(s, "maintenance", True)
        s.commit()
    assert client.get("/").status_code == 503
    assert client.get("/admin/login").status_code == 200
    admin_login(client)
    assert client.get("/").status_code == 200  # admins bypass

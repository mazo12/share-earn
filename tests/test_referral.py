from app.db import SessionLocal
from app.models import Transaction, View
from app.services.settings import set_setting
from conftest import (age_tokens, complete, csrf, get_link_code, get_view_token, make_campaign,
                      make_client, user_by_email)


def _signup(c, email):
    tok = csrf(c, "/signup")
    return c.post("/signup", data={"email": email, "password": "password123", "csrf_token": tok},
                  follow_redirects=False)


def _setup():
    inviter_c = make_client(ip="2.2.2.2")
    _signup(inviter_c, "inviter@example.com")
    inviter = user_by_email("inviter@example.com")
    invitee_c = make_client(ip="3.3.3.3")
    r = invitee_c.get(f"/r/{inviter.ref_code}", follow_redirects=False)
    assert r.status_code == 303
    _signup(invitee_c, "invitee@example.com")
    invitee = user_by_email("invitee@example.com")
    assert invitee.referrer_id == inviter.id
    return inviter_c, invitee_c, inviter, invitee


def test_referral_commission_credited_automatically():
    inviter_c, invitee_c, inviter, invitee = _setup()
    cid = make_campaign()
    code = get_link_code(invitee_c, cid, "invitee@example.com")
    with make_client(ip="7.7.7.7", country="US") as v:
        tok = get_view_token(v, code)
        age_tokens(20)
        assert complete(v, tok) is True
    assert user_by_email("invitee@example.com").balance_micro == 30_000
    inv = user_by_email("inviter@example.com")
    assert inv.balance_micro == 3_000  # 10% of 30_000
    assert inv.ref_earned_micro == 3_000 and inv.total_earned_micro == 0
    with SessionLocal() as s:
        assert s.query(Transaction).filter(Transaction.user_id == inv.id,
                                           Transaction.kind == "referral").count() == 1
    r = inviter_c.get("/referrals")
    assert r.status_code == 200 and "invitee" in r.text
    inviter_c.close(); invitee_c.close()


def test_referral_percent_setting_and_reversal_on_invalidate():
    with SessionLocal() as s:
        set_setting(s, "referral_percent", "25")
        s.commit()
    inviter_c, invitee_c, inviter, invitee = _setup()
    cid = make_campaign()
    code = get_link_code(invitee_c, cid, "invitee@example.com")
    with make_client(ip="7.7.7.8", country="EG") as v:  # tier 3: 5_000
        tok = get_view_token(v, code)
        age_tokens(20)
        assert complete(v, tok) is True
    assert user_by_email("inviter@example.com").balance_micro == 1_250
    from app.services.views import invalidate_view
    with SessionLocal() as s:
        vid = s.query(View).one().id
        assert invalidate_view(s, vid, None, "test")
        s.commit()
        assert not invalidate_view(s, vid, None, "again")  # idempotent
    assert user_by_email("inviter@example.com").balance_micro == 0
    assert user_by_email("invitee@example.com").balance_micro == 0
    inviter_c.close(); invitee_c.close()


def test_no_referral_for_unknown_code(client):
    r = client.get("/r/doesnotexist", follow_redirects=False)
    assert r.status_code == 303
    _signup(client, "solo@example.com")
    assert user_by_email("solo@example.com").referrer_id is None

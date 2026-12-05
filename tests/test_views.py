from app.db import SessionLocal
from app.models import Campaign, FraudLog, Link, Transaction, View
from app.services.settings import set_setting
from conftest import (age_tokens, complete, get_link_code, get_view_token, make_campaign, make_client,
                      signup, user_by_email)

OWNER = "owner@example.com"


def setup_owner(client):
    signup(client, email=OWNER)
    cid = make_campaign()
    return cid, get_link_code(client, cid, OWNER)


def reasons():
    with SessionLocal() as s:
        return [f.reason for f in s.query(FraudLog).order_by(FraudLog.id).all()]


def test_valid_view_credits_tier1_rate(client):
    cid, code = setup_owner(client)
    with make_client(ip="1.2.3.4", country="US") as v:
        tok = get_view_token(v, code)
        age_tokens(20)
        assert complete(v, tok, cfp="cabc12345") is True
    u = user_by_email(OWNER)
    assert u.balance_micro == 30_000  # $30 / 1000 views
    assert u.total_earned_micro == 30_000
    with SessionLocal() as s:
        link = s.query(Link).filter(Link.code == code).first()
        assert link.views == 1 and link.earned_micro == 30_000
        assert s.get(Campaign, cid).views_count == 1
        v = s.query(View).one()
        assert v.valid and v.tier == 1 and v.country == "US"
        assert s.query(Transaction).filter(Transaction.kind == "view").count() == 1


def test_tier3_for_unlisted_country(client):
    _, code = setup_owner(client)
    with make_client(ip="1.2.3.5", country="EG") as v:
        tok = get_view_token(v, code)
        age_tokens(20)
        assert complete(v, tok) is True
    assert user_by_email(OWNER).balance_micro == 5_000


def test_too_fast_is_rejected(client):
    _, code = setup_owner(client)
    with make_client(ip="1.2.3.4") as v:
        tok = get_view_token(v, code)
        assert complete(v, tok) is False  # immediately, < 15 s
    assert user_by_email(OWNER).balance_micro == 0
    assert "too_fast" in reasons()


def test_token_is_one_time_and_forgery_rejected(client):
    _, code = setup_owner(client)
    with make_client(ip="1.2.3.4") as v:
        tok = get_view_token(v, code)
        age_tokens(20)
        assert complete(v, tok) is True
        assert complete(v, tok) is False
        assert complete(v, tok[:-3] + "xyz") is False
    assert user_by_email(OWNER).balance_micro == 30_000
    assert "token_reused" in reasons() and "invalid_token" in reasons()


def test_unique_per_ip_and_device_24h(client):
    _, code = setup_owner(client)
    with make_client(ip="1.2.3.4") as v:
        t1 = get_view_token(v, code)
        age_tokens(20)
        assert complete(v, t1) is True
        t2 = get_view_token(v, code)          # same IP + same device cookie
        age_tokens(20)
        assert complete(v, t2) is False
        # same device cookie from another IP is still a duplicate
        v.headers["X-Real-IP"] = "4.4.4.4"
        t3 = get_view_token(v, code)
        age_tokens(20)
        assert complete(v, t3) is False
    with make_client(ip="1.2.3.4") as v2:     # new device, same IP -> duplicate
        t4 = get_view_token(v2, code)
        age_tokens(20)
        assert complete(v2, t4) is False
    with make_client(ip="6.6.6.6") as v3:     # new device + new IP -> counts
        t5 = get_view_token(v3, code)
        age_tokens(20)
        assert complete(v3, t5) is True
    assert user_by_email(OWNER).balance_micro == 60_000
    assert reasons().count("duplicate") == 3


def test_self_view_blocked_by_session_and_ip(client):
    _, code = setup_owner(client)
    tok = get_view_token(client, code)        # owner logged in
    age_tokens(20)
    assert complete(client, tok) is False
    with make_client(ip="9.9.9.9") as v:      # owner's IP, different browser
        tok = get_view_token(v, code)
        age_tokens(20)
        assert complete(v, tok) is False
    assert user_by_email(OWNER).balance_micro == 0
    r = reasons()
    assert "self_view" in r and "owner_ip" in r


def test_bot_user_agent_blocked(client):
    _, code = setup_owner(client)
    with make_client(ip="1.2.3.4", ua="Mozilla/5.0 (compatible; Googlebot/2.1; +http://google.com/bot.html)") as v:
        tok = get_view_token(v, code)
        age_tokens(20)
        assert complete(v, tok) is False
    assert "bot_ua" in reasons()


def test_ip_changed_between_issue_and_complete(client):
    _, code = setup_owner(client)
    with make_client(ip="1.2.3.4") as v:
        tok = get_view_token(v, code)
        age_tokens(20)
        v.headers["X-Real-IP"] = "1.2.3.99"
        assert complete(v, tok) is False
    assert "ip_changed" in reasons()


def test_daily_cap_per_ip(client):
    with SessionLocal() as s:
        set_setting(s, "daily_cap_per_ip", 1)
        s.commit()
    signup(client, email=OWNER)
    c1, c2 = make_campaign(title="A"), make_campaign(title="B")
    code1, code2 = get_link_code(client, c1, OWNER), get_link_code(client, c2, OWNER)
    with make_client(ip="1.2.3.4") as v:
        t = get_view_token(v, code1)
        age_tokens(20)
        assert complete(v, t) is True
        t = get_view_token(v, code2)
        age_tokens(20)
        assert complete(v, t) is False
    assert "ip_daily_cap" in reasons()


def test_daily_cap_per_link(client):
    with SessionLocal() as s:
        set_setting(s, "daily_cap_per_link", 1)
        s.commit()
    _, code = setup_owner(client)
    for ip, expected in (("1.1.1.10", True), ("1.1.1.11", False)):
        with make_client(ip=ip) as v:
            t = get_view_token(v, code)
            age_tokens(20)
            assert complete(v, t) is expected
    assert "link_daily_cap" in reasons()


def test_campaign_max_views_budget(client):
    signup(client, email=OWNER)
    cid = make_campaign(max_views=1)
    code = get_link_code(client, cid, OWNER)
    with make_client(ip="1.1.1.20") as v:
        t = get_view_token(v, code)
        age_tokens(20)
        assert complete(v, t) is True
    with make_client(ip="1.1.1.21") as v:
        r = v.get(f"/v/{code}")
        assert 'data-token' not in r.text  # campaign exhausted -> no token
    with SessionLocal() as s:
        assert s.get(Campaign, cid).views_count == 1


def test_campaign_rate_override(client):
    signup(client, email=OWNER)
    cid = make_campaign(rate_t1_micro=2_000_000)  # $2 per 1000 in tier 1
    code = get_link_code(client, cid, OWNER)
    with make_client(ip="1.1.1.30", country="GB") as v:
        t = get_view_token(v, code)
        age_tokens(20)
        assert complete(v, t) is True
    assert user_by_email(OWNER).balance_micro == 2_000

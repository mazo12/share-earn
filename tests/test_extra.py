from app.config import config
from app.db import SessionLocal
from app.models import FraudLog, GeoCache, View
from app.money import fmt, per_view, percent_of, to_micro
from app.security import build_telegram_init_data
from app.services.settings import set_setting
from conftest import (admin_login, age_tokens, complete, csrf, get_link_code, get_view_token,
                      make_campaign, make_client, signup, user_by_email)


def test_money_helpers():
    assert to_micro("12.5") == 12_500_000 and to_micro("$0.000001") == 1
    assert to_micro("0.1") + to_micro("0.2") == to_micro("0.3")  # no float drift
    assert per_view(30_000_000) == 30_000 and per_view(500_000) == 500
    assert percent_of(30_000, "10") == 3_000 and percent_of(5_000, "12.5") == 625
    assert fmt(12_340_000) == "$12.34" and fmt(-500_000) == "-$0.50" and fmt(3_000) == "$0.0030"


def test_telegram_json_endpoint_needs_csrf(client):
    client.get("/")
    init = build_telegram_init_data({"id": 5, "first_name": "X"}, config.BOT_TOKEN)
    assert client.post("/auth/telegram", json={"init_data": init}).status_code == 403


def test_vpn_block_via_proxy_header_and_hosting_asn(client):
    with SessionLocal() as s:
        set_setting(s, "block_vpn", True)
        s.add(GeoCache(ip="45.45.45.45", country="US", org="DigitalOcean, LLC", is_hosting=True))
        s.commit()
    signup(client, email="o@example.com")
    code = get_link_code(client, make_campaign(), "o@example.com")
    with make_client(ip="45.45.45.45") as v:
        t = get_view_token(v, code)
        age_tokens(20)
        assert complete(v, t) is False
    with make_client(ip="46.46.46.46") as v:
        v.headers["Via"] = "1.1 squid-proxy"
        t = get_view_token(v, code)
        age_tokens(20)
        assert complete(v, t) is False
    with make_client(ip="47.47.47.47") as v:  # clean visitor still counts
        t = get_view_token(v, code)
        age_tokens(20)
        assert complete(v, t) is True
    with SessionLocal() as s:
        assert s.query(FraudLog).filter(FraudLog.reason == "vpn_datacenter").count() == 2


def test_admin_deduct_views_over_http(client):
    signup(client, email="o@example.com")
    code = get_link_code(client, make_campaign(), "o@example.com")
    for ip in ("1.1.1.1", "1.1.1.2"):
        with make_client(ip=ip) as v:
            t = get_view_token(v, code)
            age_tokens(20)
            assert complete(v, t) is True
    assert user_by_email("o@example.com").balance_micro == 60_000
    with make_client(ip="10.0.0.1") as a:
        admin_login(a)
        tok = csrf(a, "/admin/views")
        with SessionLocal() as s:
            v1 = s.query(View).filter(View.ip == "1.1.1.1").one().id
        a.post(f"/admin/views/{v1}/invalidate", data={"reason": "click farm", "csrf_token": tok})
        assert user_by_email("o@example.com").balance_micro == 30_000
        a.post("/admin/views/invalidate-ip", data={"ip": "1.1.1.2", "hours": "24", "csrf_token": tok})
        assert user_by_email("o@example.com").balance_micro == 0
        assert "deducted" in a.get("/admin/views").text
    with SessionLocal() as s:
        assert s.query(View).filter(View.valid.is_(True)).count() == 0

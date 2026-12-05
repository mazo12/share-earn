from app.db import SessionLocal
from app.models import AdSlot
from conftest import admin_login, csrf, get_link_code, make_campaign, make_client, signup


def test_public_pages(client):
    for path in ("/", "/login", "/signup", "/healthz", "/static/css/app.css", "/static/js/app.js",
                 "/static/js/watch.js"):
        assert client.get(path).status_code == 200, path
    r = client.get("/")
    assert 'dir="rtl"' in r.text and "telegram-web-app.js" in r.text
    r = client.get("/lang/en?next=/", follow_redirects=True)
    assert 'dir="ltr"' in r.text and "How it works" in r.text
    assert client.get("/nope").status_code == 404
    assert client.get("/v/unknown").status_code == 404
    assert client.get("/lang/en?next=//evil.com", follow_redirects=False).headers["location"] == "/"


def test_user_pages(client):
    signup(client)
    cid = make_campaign()
    code = get_link_code(client, cid, "u@example.com")
    for path in ("/dashboard", "/campaigns", "/links", "/referrals", "/withdraw", "/profile", "/support"):
        r = client.get(path)
        assert r.status_code == 200, path
    assert f"/v/{code}" in client.get("/links").text
    assert "t.me/share/url" in client.get("/campaigns").text
    tok = csrf(client, "/support")
    client.post("/support", data={"subject": "Hi", "message": "Help", "csrf_token": tok})
    assert "Help" in client.get("/support").text
    client.post("/profile", data={"name": "New Name", "lang": "en", "payout_method": "TON",
                                  "payout_address": "", "csrf_token": tok})
    assert "New Name" in client.get("/dashboard").text


def test_watch_page_renders_ads_and_video(client):
    signup(client)
    cid = make_campaign()
    code = get_link_code(client, cid, "u@example.com")
    with SessionLocal() as s:
        s.get(AdSlot, "head").html = "<script>window.HEAD_AD=1</script>"
        s.get(AdSlot, "before_video").html = "<div id='ad-before'>AD</div>"
        s.get(AdSlot, "popunder").html = "<script>window.POP=1</script>"
        s.commit()
    with make_client(ip="1.2.3.4") as v:
        r = v.get(f"/v/{code}")
        assert r.status_code == 200
        assert "youtube-nocookie.com/embed/dQw4w9WgXcQ" in r.text
        assert "window.HEAD_AD=1" in r.text and "ad-before" in r.text and 'id="tpl-popunder"' in r.text
        assert "_vfp" in r.headers.get("set-cookie", "")


def test_admin_pages(client):
    signup(client)
    make_campaign()
    admin_login(client)
    for path in ("/admin", "/admin/campaigns", "/admin/campaigns/new", "/admin/campaigns/1", "/admin/tiers",
                 "/admin/ads", "/admin/users", "/admin/users/1", "/admin/users?q=u@example", "/admin/withdrawals",
                 "/admin/withdrawals?status=all", "/admin/settings", "/admin/fraud", "/admin/views",
                 "/admin/support", "/admin/revenue", "/admin/password", "/admin/admins", "/admin/audit"):
        r = client.get(path)
        assert r.status_code == 200, (path, r.text[:300])
    tok = csrf(client, "/admin/revenue")
    client.post("/admin/revenue", data={"day": "2026-01-01", "amount": "12.34", "network": "Monetag",
                                        "csrf_token": tok})
    assert "$12.34" in client.get("/admin/revenue").text

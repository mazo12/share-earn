"""Country detection (CF-IPCountry header, else cached ip-api.com lookup) + datacenter/VPN heuristics."""
from __future__ import annotations

import ipaddress
import logging
from datetime import timedelta

import httpx
from fastapi import Request
from sqlalchemy.orm import Session

from ..config import config
from ..db import utcnow
from ..models import GeoCache

log = logging.getLogger("share_earn.geo")

CACHE_TTL = timedelta(days=7)

HOSTING_KEYWORDS = (
    "amazon", "aws", "google cloud", "google llc", "microsoft", "azure", "digitalocean", "ovh",
    "hetzner", "linode", "akamai", "vultr", "choopa", "oracle", "alibaba", "tencent", "contabo",
    "leaseweb", "m247", "datacamp", "cdn77", "scaleway", "online s.a.s", "hostinger", "ionos",
    "colocrossing", "quadranet", "psychz", "zenlayer", "packet", "equinix", "cloudflare",
    "nordvpn", "expressvpn", "mullvad", "proton", "surfshark", "private internet access",
    "hosting", "server", "data center", "datacenter", "vpn", "proxy",
)

PROXY_HEADERS = ("via", "forwarded", "x-proxy-id", "proxy-connection", "x-bluecoat-via",
                 "x-originating-ip")


def is_private_ip(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return True
    return a.is_private or a.is_loopback or a.is_reserved or a.is_link_local or a.is_multicast


def _lookup_ip_api(ip: str) -> dict | None:
    """Free endpoint: 45 req/min, HTTP only. Results are cached in DB."""
    url = f"http://ip-api.com/json/{ip}?fields=status,countryCode,org,as,isp,proxy,hosting"
    try:
        r = httpx.get(url, timeout=2.5)
        data = r.json()
        if data.get("status") == "success":
            return data
    except Exception as e:  # network errors must never break a page
        log.info("ip-api lookup failed for %s: %s", ip, e)
    return None


def lookup(db: Session, ip: str) -> GeoCache | None:
    if is_private_ip(ip):
        return None
    row = db.get(GeoCache, ip)
    if row and utcnow() - row.fetched_at < CACHE_TTL:
        return row
    if not config.IP_LOOKUP:
        return row
    data = _lookup_ip_api(ip)
    if not data:
        return row
    org = " ".join(filter(None, [data.get("org"), data.get("as"), data.get("isp")]))[:200]
    if row is None:
        row = GeoCache(ip=ip)
        db.add(row)
    row.country = (data.get("countryCode") or "")[:4]
    row.org = org
    row.is_hosting = bool(data.get("hosting"))
    row.is_proxy = bool(data.get("proxy"))
    row.fetched_at = utcnow()
    try:
        db.commit()
    except Exception:
        db.rollback()
    return row


def detect_country(request: Request, db: Session, ip: str) -> str:
    cf = request.headers.get("cf-ipcountry")
    if config.TRUST_CLOUDFLARE and cf and cf.upper() not in ("XX", "T1"):
        return cf.upper()[:2]
    row = lookup(db, ip)
    return (row.country if row else "") or ""


def xff_has_upstream_proxy(h) -> bool:
    """True when the visitor itself came through another proxy (it sent its own X-Forwarded-For).

    * Behind Cloudflare (Render, or nginx+CF): the real client is CF-Connecting-IP and our own
      proxies only APPEND to X-Forwarded-For, so its first entry must be that client. Anything in
      front of it was added by an upstream proxy. (Render's chain looks like
      "client, <cf edge>, <10.x internal>" - that is normal.)
    * Plain nginx: we expect exactly one entry.
    """
    entries = [x.strip() for x in h.get("x-forwarded-for", "").split(",") if x.strip()]
    if not entries:
        return False
    cf_ip = h.get("cf-connecting-ip", "").strip() if config.TRUST_CLOUDFLARE else ""
    if cf_ip:
        return entries[0] != cf_ip
    return len(entries) > 1


def vpn_suspicion(request: Request, db: Session, ip: str) -> str | None:
    """Return a reason string if the visitor looks like datacenter/VPN/proxy traffic."""
    h = request.headers
    for name in PROXY_HEADERS:
        if h.get(name):
            return f"proxy_header:{name}"
    if config.TRUST_CLOUDFLARE and h.get("cf-ipcountry", "").upper() == "T1":
        return "tor"
    if config.TRUST_PROXY_HEADERS and xff_has_upstream_proxy(h):
        return "xff_chain"
    row = lookup(db, ip)
    if row:
        if row.is_hosting:
            return "hosting_asn"
        if row.is_proxy:
            return "proxy_asn"
        org = (row.org or "").lower()
        for kw in HOSTING_KEYWORDS:
            if kw in org:
                return f"asn_keyword:{kw}"
    return None

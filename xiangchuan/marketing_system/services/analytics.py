"""
Simple self-hosted web analytics with IP geolocation.
Logs page views, referrers, user agents, and visitor countries.
"""
import os
import json
import time
import logging
import threading
from datetime import datetime, timedelta
from urllib.parse import urlparse, parse_qs

import requests as http

from ..database import execute, fetch, fetch_one

logger = logging.getLogger(__name__)

_geo_cache_lock = threading.Lock()
GEO_API = "http://ip-api.com/json/{ip}?fields=status,country,city"


def _geo_lookup(ip: str) -> dict:
    if not ip or ip in ("127.0.0.1", "::1", "localhost"):
        return {"country": "", "city": ""}
    cached = fetch_one("SELECT country, city FROM geo_cache WHERE ip=?", [ip])
    if cached:
        return {"country": cached["country"], "city": cached["city"]}
    try:
        resp = http.get(GEO_API.format(ip=ip), timeout=3)
        data = resp.json()
        if data.get("status") == "success":
            result = {"country": data.get("country", ""), "city": data.get("city", "")}
            with _geo_cache_lock:
                execute(
                    "INSERT OR REPLACE INTO geo_cache (ip, country, city) VALUES (?, ?, ?)",
                    [ip, result["country"], result["city"]],
                )
            return result
    except Exception as e:
        logger.debug(f"Geo lookup failed for {ip}: {e}")
    return {"country": "", "city": ""}


def _parse_utm(page: str = "", utm: dict = None) -> dict:
    """從前端 payload 或頁面查詢字串取 utm_*；缺值一律回空字串。"""
    utm = utm or {}
    out = {
        "source": str(utm.get("source") or utm.get("utm_source") or "")[:80],
        "medium": str(utm.get("medium") or utm.get("utm_medium") or "")[:80],
        "campaign": str(utm.get("campaign") or utm.get("utm_campaign") or "")[:120],
    }
    if not (out["source"] or out["medium"] or out["campaign"]) and page and "?" in page:
        try:
            q = parse_qs(urlparse(page).query)
        except Exception:
            q = {}
        for key, field in (("utm_source", "source"), ("utm_medium", "medium"), ("utm_campaign", "campaign")):
            if not out[field]:
                vals = q.get(key) or []
                out[field] = str(vals[0])[:80] if vals else ""
    return out


def track(page: str, referrer: str = "", user_agent: str = "", ip: str = "", utm: dict = None):
    geo = _geo_lookup(ip)
    u = _parse_utm(page, utm)
    execute(
        "INSERT INTO page_views "
        "(page, referrer, user_agent, ip, country, utm_source, utm_medium, utm_campaign) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [page[:500], referrer[:500], user_agent[:500], ip,
         geo.get("country", ""), u["source"], u["medium"], u["campaign"]],
    )


def track_async(page: str, referrer: str = "", user_agent: str = "", ip: str = "", utm: dict = None):
    threading.Thread(
        target=track,
        args=[page, referrer, user_agent, ip, utm],
        daemon=True,
    ).start()


def summary(since_hours: int = 24) -> dict:
    # pages.visited_at 是 SQLite datetime('now')，UTC、以空白分隔；
    # 這裡必須用同樣格式與時區比較，否則同一天的資料永遠被排除。
    cutoff = (datetime.utcnow() - timedelta(hours=since_hours)).strftime("%Y-%m-%d %H:%M:%S")
    total = fetch_one(
        "SELECT COUNT(*) as cnt FROM page_views WHERE visited_at >= ?", [cutoff]
    )
    total_all = fetch_one("SELECT COUNT(*) as cnt FROM page_views")
    by_page = fetch(
        "SELECT page, COUNT(*) as cnt FROM page_views "
        "WHERE visited_at >= ? GROUP BY page ORDER BY cnt DESC LIMIT 20",
        [cutoff],
    )
    by_country = fetch(
        "SELECT country, COUNT(*) as cnt FROM page_views "
        "WHERE visited_at >= ? AND country != '' "
        "GROUP BY country ORDER BY cnt DESC LIMIT 20",
        [cutoff],
    )
    by_ref = fetch(
        "SELECT referrer, COUNT(*) as cnt FROM page_views "
        "WHERE visited_at >= ? AND referrer != '' "
        "GROUP BY referrer ORDER BY cnt DESC LIMIT 10",
        [cutoff],
    )
    hourly = fetch(
        "SELECT substr(visited_at, 12, 2) as hr, COUNT(*) as cnt "
        "FROM page_views WHERE visited_at >= ? "
        "GROUP BY hr ORDER BY hr",
        [cutoff],
    )

    return {
        "total": total["cnt"] if total else 0,
        "total_all": total_all["cnt"] if total_all else 0,
        "since_hours": since_hours,
        "pages": [dict(r) for r in by_page],
        "countries": [dict(r) for r in by_country],
        "referrers": [dict(r) for r in by_ref],
        "hourly": [dict(r) for r in hourly],
    }

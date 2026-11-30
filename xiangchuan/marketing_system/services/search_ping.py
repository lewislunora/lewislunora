"""多搜尋引擎提交服務。

兩條路線：
1. IndexNow：一次 POST 通知 Bing / Yandex / Seznam / Naver / Yep（DuckDuckGo、Brave
   主要吃 Bing 索引也間接受益）。需要有 `indexnow-<key>.txt` 驗證檔。
2. Sitemap ping：Best-effort 通知 Google / Bing / Yandex / Baidu。
   Google 已於 2023 取消 ping endpoint，呼叫只記錄結果，不保證收錄。

設計原則：任何外部失敗都只記 log，不影響本站正常運作。
"""
from __future__ import annotations

import logging
import re
from urllib.parse import urlparse

import requests

from ..config import INDEXNOW_KEY

logger = logging.getLogger(__name__)

MAIN_ORIGIN = "https://lewislunora.onrender.com"
SITEMAP_URL = f"{MAIN_ORIGIN}/sitemap.xml"

INDEXNOW_ENDPOINTS = (
    "https://api.indexnow.org/IndexNow",
    "https://www.bing.com/IndexNow",
    "https://yandex.com/indexnow",
    "https://search.seznam.cz/indexnow",
    "https://indexnow.naver.com/IndexNow",
    "https://yep.com/indexnow",
)

# ping 是「告知」不是「保證收錄」；Google 的已淘汰，保留是為了相容舊流程
SITEMAP_PINGS = {
    "google": "https://www.google.com/ping?sitemap={url}",
    "bing": "https://www.bing.com/ping?sitemap={url}",
    "yandex": "https://webmaster.yandex.ru/ping?sitemap={url}",
    "baidu": "https://zhanzhang.baidu.com/ping?sitemap={url}",
}


def sitemap_urls(timeout: int = 20) -> list[str]:
    """從本站 sitemap.xml 讀出 URL（最多 10000 筆，IndexNow 單次上限）。"""
    try:
        resp = requests.get(SITEMAP_URL, timeout=timeout)
        resp.raise_for_status()
    except Exception as e:
        logger.warning(f"sitemap 讀取失敗: {e}")
        return []
    urls = re.findall(r"<loc>(.*?)</loc>", resp.text)
    return [u.strip() for u in urls if u.strip().startswith(MAIN_ORIGIN)][:10000]


def indexnow_submit(
    urls: list[str], key: str = "", *, timeout: int = 15
) -> dict:
    """把变更过的 URL 提交到所有 IndexNow 相容引擎。"""
    key = key or INDEXNOW_KEY
    if not key:
        return {"enabled": False, "reason": "INDEXNOW_KEY 未設定", "results": []}

    clean = list(dict.fromkeys(u for u in urls if u.startswith(MAIN_ORIGIN)))[:10000]
    if not clean:
        return {"enabled": True, "submitted": 0, "results": []}

    payload = {
        "host": urlparse(MAIN_ORIGIN).netloc,
        "key": key,
        "keyLocation": f"{MAIN_ORIGIN}/indexnow-{key.removeprefix('indexnow-')}.txt",
        "urlList": clean,
    }
    results: list[dict] = []
    for endpoint in INDEXNOW_ENDPOINTS:
        try:
            r = requests.post(endpoint, json=payload, timeout=timeout)
            ok = r.status_code in (200, 202)
            results.append({"endpoint": endpoint, "status": r.status_code, "ok": ok})
            if not ok:
                logger.warning(f"IndexNow {endpoint} -> {r.status_code}")
        except Exception as e:
            results.append({"endpoint": endpoint, "status": None, "ok": False, "error": str(e)})
            logger.warning(f"IndexNow {endpoint} failed: {e}")
    return {
        "enabled": True,
        "submitted": len(clean),
        "urls": clean[:10],
        "results": results,
        "accepted": sum(1 for r in results if r["ok"]),
    }


def ping_sitemap(url: str = SITEMAP_URL, *, timeout: int = 10) -> dict:
    """通知各站 sitemap 有更新；失敗不中斷。"""
    results: list[dict] = []
    for name, template in SITEMAP_PINGS.items():
        target = template.format(url=url)
        try:
            r = requests.get(target, timeout=timeout)
            results.append({"engine": name, "status": r.status_code, "ok": r.status_code < 400})
        except Exception as e:
            results.append({"engine": name, "status": None, "ok": False, "error": str(e)})
            logger.warning(f"sitemap ping {name} failed: {e}")
    return {"results": results, "accepted": sum(1 for r in results if r["ok"])}


def notify_new_urls(urls: list[str]) -> dict:
    """給文章生成流程呼叫：有 key 就送 IndexNow，並 ping sitemap。"""
    return {"indexnow": indexnow_submit(urls), "ping": ping_sitemap()}

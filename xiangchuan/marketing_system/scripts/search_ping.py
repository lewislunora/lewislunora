#!/usr/bin/env python3
"""把變更過的網址提交到所有搜尋引擎（IndexNow + sitemap ping）。

用法：
  python search_ping.py                 # 最近 24 小時改過的頁面 + 新文章
  python search_ping.py --hours 72
  python search_ping.py --url https://lewislunora.onrender.com/pricing.html
  python search_ping.py --sitemap       # 整份 sitemap（第一次上線时用一次即可）

只有 INDEXNOW_KEY 有填才會送 IndexNow；sitemap ping 永遠 best-effort。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

XIANGCHUAN = Path(__file__).resolve().parents[2]
if str(XIANGCHUAN) not in sys.path:
    sys.path.insert(0, str(XIANGCHUAN))

from marketing_system.config import INDEXNOW_KEY  # noqa: E402
from marketing_system.services.seo_geo import MAIN_ORIGIN, REPO_ROOT, main_path_for  # noqa: E402
from marketing_system.services.search_ping import (  # noqa: E402
    indexnow_submit,
    ping_sitemap,
    sitemap_urls,
)


def changed_urls(hours: int = 24) -> list[str]:
    """從 git 找出最近修改的 HTML，轉成主站 URL。"""
    try:
        cp = subprocess.run(
            [
                "git", "-C", str(REPO_ROOT), "log", f"--since={hours} hours ago",
                "--name-only", "--pretty=format:", "--", "docs", "xiangchuan/docs",
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    urls: list[str] = []
    for line in cp.stdout.splitlines():
        path = line.strip()
        if not path.endswith(".html"):
            continue
        if path.startswith("docs/"):
            rel = path[len("docs/"):]
        elif path.startswith("xiangchuan/docs/"):
            rel = path[len("xiangchuan/docs/"):]
        else:
            continue
        urls.append(main_path_for(rel))
    if urls:
        urls.append(f"{MAIN_ORIGIN}/")
    return list(dict.fromkeys(urls))


def recent_article_urls(hours: int = 24) -> list[str]:
    """把 DB 裡最近產生的文章也加進去（ established 在 Render 上）。"""
    try:
        with urllib.request.urlopen(f"{MAIN_ORIGIN}/api/seo-articles", timeout=15) as r:
            items = json.load(r).get("items", [])
    except Exception:
        return []
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=hours)
    urls = []
    for item in items:
        raw = (item.get("created_at") or "")[:19]
        try:
            created = datetime.strptime(raw, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        if created >= cutoff:
            urls.append(f"{MAIN_ORIGIN}/thoughts/{item['slug']}")
    return urls


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--hours", type=int, default=24, help="回看時數（預設 24）")
    ap.add_argument("--url", action="append", default=[], help="指定網址，可重複")
    ap.add_argument("--sitemap", action="store_true", help="提交整份 sitemap")
    args = ap.parse_args()

    if args.sitemap:
        urls = sitemap_urls()
    elif args.url:
        urls = list(dict.fromkeys(args.url))
    else:
        urls = changed_urls(args.hours) + recent_article_urls(args.hours)
        urls = list(dict.fromkeys(urls))

    result = {
        "key_configured": bool(INDEXNOW_KEY),
        "url_count": len(urls),
        "indexnow": indexnow_submit(urls),
        "ping": ping_sitemap(),
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

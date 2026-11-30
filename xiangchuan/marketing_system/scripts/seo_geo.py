#!/usr/bin/env python3
"""SEO/GEO 全自動重新整理（冪等、預設 dry-run）。

用法：
  python seo_geo.py                      # 預覽
  python seo_geo.py --apply              # 寫入 HTML / llms.txt / manifest / robots.txt
  python seo_geo.py --apply --pull-api   # 再從線上 API 把最新文章放進 llms-full.txt

排程由 .github/workflows/site-ai-tuner.yml 的 seo-geo job 每天執行。
Render 的 /llms.txt 路由會即時把 DB 新文章補進去，所以不必等 commit。
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

XIANGCHUAN = Path(__file__).resolve().parents[2]
if str(XIANGCHUAN) not in sys.path:
    sys.path.insert(0, str(XIANGCHUAN))

from marketing_system.config import (  # noqa: E402
    BAIDU_SITE_VERIFICATION,
    BING_SITE_VERIFICATION,
    GOOGLE_SITE_VERIFICATION,
    INDEXNOW_KEY,
    PINTEREST_SITE_VERIFICATION,
    SEZNAM_SITE_VERIFICATION,
    YANDEX_SITE_VERIFICATION,
)
from marketing_system.services.seo_geo import (  # noqa: E402
    MAIN_ORIGIN,
    MANIFEST_NAME,
    REPO_ROOT,
    SKIP_DIRS,
    TREES,
    git_file_dates,
    process_html,
    render_llms,
    robot_lines,
)

VERIFICATIONS = {
    "google": GOOGLE_SITE_VERIFICATION,
    "bing": BING_SITE_VERIFICATION,
    "yandex": YANDEX_SITE_VERIFICATION,
    "baidu": BAIDU_SITE_VERIFICATION,
    "pinterest": PINTEREST_SITE_VERIFICATION,
    "seznam": SEZNAM_SITE_VERIFICATION,
}


def pull_articles(timeout: int = 15) -> list[dict]:
    url = f"{MAIN_ORIGIN}/api/seo-articles"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            data = json.load(resp)
        items = data.get("items", []) if isinstance(data, dict) else []
        print(f"  線上文章: {len(items)} 篇")
        return items
    except Exception as exc:  # 離線時靜態檔仍可更新，不中斷流程
        print(f"  ⚠ 無法讀取 {url}: {exc}")
        return []


def write_if_changed(path: Path, content: str, apply: bool, counter: list[int]) -> None:
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    if old == content:
        return
    counter[0] += 1
    print(f"  {path.relative_to(REPO_ROOT)} → 更新")
    if apply:
        path.write_text(content, encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true", help="實際寫入（預設只預覽）")
    ap.add_argument("--pull-api", action="store_true", help="從線上 API 拉最新文章進 llms-full.txt")
    args = ap.parse_args()

    all_records: dict[str, dict] = {}
    dates = git_file_dates()
    changed = [0]

    for tree in TREES:
        if not tree.is_dir():
            continue
        print(f"\n=== {tree.relative_to(REPO_ROOT)} ===")
        tree_records: dict[str, dict] = {}
        for page in sorted(tree.rglob("*.html")):
            rel = page.relative_to(tree).as_posix()
            if any(part in SKIP_DIRS for part in Path(rel).parts):
                continue
            source = page.read_text(encoding="utf-8", errors="replace")
            git_path = (tree / rel).relative_to(REPO_ROOT).as_posix()
            new_html, record, _ = process_html(
                source, rel, page, dates.get(git_path), VERIFICATIONS
            )
            if new_html != source:
                changed[0] += 1
                print(f"  {rel}")
            if args.apply and new_html != source:
                page.write_text(new_html, encoding="utf-8")
            if record:
                # 用相對路徑當 key：不同頁面可能共用 canonical，不該因此漏掉索引
                tree_records[rel] = record
        # 主站 docs 為主；舊副本只補主站沒有的頁
        for url, record in tree_records.items():
            all_records.setdefault(url, record)

        write_if_changed(tree / "robots.txt", robot_lines(), args.apply, changed)
        manifest = {
            "origin": MAIN_ORIGIN,
            "generated_by": "seo_geo.py",
            "pages": sorted(tree_records.values(), key=lambda r: r["url"]),
        }
        write_if_changed(
            tree / MANIFEST_NAME,
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            args.apply,
            changed,
        )

    # IndexNow 驗證檔：IndexNow 規格要求 https://site/<key>.txt 內容等於 key
    if INDEXNOW_KEY:
        for tree in TREES:
            if tree.is_dir():
                write_if_changed(
                    tree / f"indexnow-{INDEXNOW_KEY.removeprefix('indexnow-')}.txt",
                    INDEXNOW_KEY + "\n",
                    args.apply,
                    changed,
                )

    articles = pull_articles() if args.pull_api else []
    records = list(all_records.values())
    for tree in TREES:
        if not tree.is_dir():
            continue
        write_if_changed(tree / "llms.txt", render_llms(records, articles), args.apply, changed)
        write_if_changed(
            tree / "llms-full.txt", render_llms(records, articles, full=True), args.apply, changed
        )

    print(f"\n共 {len(records)} 頁索引，{changed[0]} 個檔案需要更新")
    if not args.apply:
        print("這是預覽。加 --apply 才會寫入。")


if __name__ == "__main__":
    main()

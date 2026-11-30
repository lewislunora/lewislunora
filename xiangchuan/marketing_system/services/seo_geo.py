"""SEO + GEO 核心引擎（純函數，可單獨測試）。

SEO：canonical / description / Open Graph / JSON-LD 結構化資料
GEO：llms.txt、llms-full.txt、供 AI 爬蟲引用的頁面索引

設計原則：
- 冪等：所有自動插入的內容包在 <!-- seo-geo:auto:start/end --> 裡，重跑只會覆寫同一塊
- 不覆寫手動寫的 meta：手動寫的 description / og:* 優先，自動只補缺口
- 主站 = Render；GH Pages 是同一份 repo/docs 的鏡像，所以 canonical 一律指主站
- 新文章由 Render 的 /llms.txt 路由即時帶入 DB 內容，不必等 commit
"""
from __future__ import annotations

import html as html_mod
import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

MAIN_ORIGIN = "https://lewislunora.onrender.com"
SITE_NAME = "翔川 Neo"
SITE_DESC = (
    "專為一人公司與超級個體設計的 AI 自動化系統：AI 智能客服、行銷自動化、"
    "技術架構與內容生成，每天幫你省下 4 小時。"
)
OG_IMAGE = f"{MAIN_ORIGIN}/assets/og-image.png"
MANIFEST_NAME = "seo-geo-manifest.json"
SAME_AS = ["https://github.com/lewislunora", "https://t.me/lewislunora"]

# 搜尋引擎驗證 meta：值由環境變數帶入，填了才會出現
VERIFICATION_META = {
    "google": "google-site-verification",
    "bing": "msvalidate.01",
    "yandex": "yandex-verification",
    "baidu": "baidu-site-verification",
    "pinterest": "p:domain_verify",
    "seznam": "seznam-wmt",
}
SECTION_LABELS = {
    "guides": "指南",
    "proposals": "提案",
    "operations": "維運",
    "product": "產品",
    "social": "社群",
    "thoughts": "文章",
    "games": "遊戲",
    "student": "學員專區",
    "99u": "夥伴計畫",
}

REPO_ROOT = Path(__file__).resolve().parents[3]
TREES = (REPO_ROOT / "docs", REPO_ROOT / "xiangchuan" / "docs")
SKIP_DIRS = {"admin"}
ARTICLE_SECTIONS = {"thoughts", "guides", "proposals", "operations"}

MARKER_START = "<!-- seo-geo:auto:start -->"
MARKER_END = "<!-- seo-geo:auto:end -->"
BLOCK_RE = re.compile(
    r"\n?" + re.escape(MARKER_START) + r".*?" + re.escape(MARKER_END) + r"\n?", re.I | re.S
)

TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
META_RE = re.compile(r"<meta\b([^>]*)>", re.I)
LINK_RE = re.compile(r"<link\b([^>]*)>", re.I)
H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.I | re.S)
P_RE = re.compile(r"<p[^>]*>(.*?)</p>", re.I | re.S)
DETAILS_RE = re.compile(
    r"<details[^>]*>\s*<summary[^>]*>(.*?)</summary>(.*?)</details>", re.I | re.S
)
TIME_RE = re.compile(r'<time[^>]*\bdatetime=["\']([^"\']+)["\']', re.I)
ATTR_RE = re.compile(r"([\w:-]+)\s*=\s*([\"'])(.*?)\2", re.S)
TAG_RE = re.compile(r"<[^>]+>")
SCRIPT_RE = re.compile(r"<(script|style|noscript)\b[^>]*>.*?</\1>", re.I | re.S)


def attrs_of(raw: str) -> dict[str, str]:
    return {k.lower(): html_mod.unescape(v).strip() for k, _, v in ATTR_RE.findall(raw)}


def meta_value(head: str, *, name: str | None = None, prop: str | None = None) -> str:
    """讀取 <meta name=...> 或 <meta property=...> 的 content。"""
    want = ("name", name) if name else ("property", prop)
    for m in META_RE.finditer(head):
        a = attrs_of(m.group(1))
        if a.get(want[0], "").lower() == (want[1] or "").lower():
            return a.get("content", "").strip()
    return ""


def canonical_of(head: str, fallback: str) -> str:
    for m in LINK_RE.finditer(head):
        a = attrs_of(m.group(1))
        if a.get("rel", "").lower() == "canonical" and a.get("href"):
            return a["href"]
    return fallback


def clean_text(fragment: str) -> str:
    s = SCRIPT_RE.sub(" ", fragment)
    s = TAG_RE.sub(" ", s)
    s = html_mod.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def trim(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def main_path_for(rel: str) -> str:
    """relative html path → 主站 URL（index.html → 目錄根）。"""
    parts = rel.replace("\\", "/").split("/")
    is_index = parts[-1] in ("index.html", "index.htm")
    if is_index:
        parts = parts[:-1]
    path = "/".join(p for p in parts if p)
    if not path:
        return f"{MAIN_ORIGIN}/"
    return f"{MAIN_ORIGIN}/{path}/" if is_index else f"{MAIN_ORIGIN}/{path}"


def section_of(rel: str) -> str:
    parts = rel.replace("\\", "/").split("/")
    return "首頁" if len(parts) == 1 else parts[0]


def is_page_article(url: str) -> bool:
    path = urlparse(url).path.strip("/").split("/")
    return bool(path) and path[0] in ARTICLE_SECTIONS and path[-1] not in ("index.html", "index")


JS_HINTS = ("'+", "${", "{{", "esc(", "=>", "function", "window.", "document.", "undefined")


def derive_description(title: str, body_html: str) -> str:
    paragraphs = [clean_text(p) for p in P_RE.findall(body_html)]
    paragraphs = [
        p
        for p in paragraphs
        if len(p) >= 20 and not p.startswith("©") and not any(h in p for h in JS_HINTS)
    ]
    if paragraphs:
        return trim(paragraphs[0], 155)
    heading = clean_text(" ".join(H1_RE.findall(body_html)))
    if len(heading) < 4 or any(h in heading for h in JS_HINTS):
        heading = title
    return trim(f"{heading}。{SITE_DESC}", 155)


def extract_faq(body_html: str) -> list[dict[str, str]]:
    """從 <details>/<summary> 或「常見問題」區塊抽出 Q/A，給 FAQPage schema 用。"""
    out: list[dict[str, str]] = []

    for m in DETAILS_RE.finditer(body_html):
        q, a = clean_text(m.group(1)), clean_text(m.group(2))
        # 導覽用的 <details>「更多 ▾」不是問答；用長度與空白比例擋掉
        if len(q) < 8 or len(a) < 20 or "更多" in q or len(a.split()) > 10:
            continue
        out.append({"q": trim(q, 120), "a": trim(a, 500)})

    if not out:
        split = re.split(
            r"<h[23][^>]*>[^<]*(?:常見問題|常見問題集|FAQ)[^<]*</h[23]>",
            body_html,
            flags=re.I,
            maxsplit=1,
        )
        if len(split) > 1:
            for m in re.finditer(
                r"<h[34][^>]*>(.*?)</h[34]>\s*(?:<p[^>]*>(.*?)</p>|<div[^>]*>(.*?)</div>)",
                split[1],
                re.I | re.S,
            ):
                q = clean_text(m.group(1) or "")
                a = clean_text(m.group(2) or m.group(3) or "")
                if len(q) >= 8 and len(a) >= 20 and len(a.split()) <= 10:
                    out.append({"q": trim(q, 120), "a": trim(a, 500)})

    return out[:8]


def git_file_dates() -> dict[str, str]:
    """一次讀取所有頁面的最後提交日期，避免用 mtime（每天 checkout 都會變）。"""
    try:
        cp = subprocess.run(
            [
                "git", "-C", str(REPO_ROOT), "log", "--format=@@%cs", "--name-only",
                "--", "docs", "xiangchuan/docs",
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    dates: dict[str, str] = {}
    day = ""
    for line in cp.stdout.splitlines():
        if line.startswith("@@"):
            day = line[2:10]
        elif line and line not in dates:
            dates[line] = day
    return dates


def page_date(head: str, body_html: str, page: Path, override: str | None = None) -> str:
    for source in (head, body_html):
        m = TIME_RE.search(source)
        if m:
            return m.group(1)[:10]
    meta_date = meta_value(head, name="article:published_time")
    if meta_date:
        return meta_date[:10]
    if override:
        return override[:10]
    try:
        return datetime.fromtimestamp(page.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%d")
    except OSError:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def breadcrumb_for(rel: str, title: str, url: str) -> list[tuple[str, str]]:
    """從檔案路徑產生 BreadcrumbList；首頁或單層頁面不需要。"""
    parts = [p for p in Path(rel).parts if p not in ("index.html", "index.htm")]
    if len(parts) < 2:
        return []
    crumbs = [("首頁", f"{MAIN_ORIGIN}/")]
    acc = ""
    for part in parts[:-1]:
        acc += f"/{part}"
        crumbs.append((SECTION_LABELS.get(part, part), f"{MAIN_ORIGIN}{acc}/"))
    crumbs.append((title, url))
    return crumbs


def build_jsonld(
    *,
    url: str,
    title: str,
    description: str,
    date: str,
    faq: list[dict[str, str]],
    article: bool,
    breadcrumb: list[tuple[str, str]] | None = None,
) -> str:
    website = f"{MAIN_ORIGIN}/#website"
    org = f"{MAIN_ORIGIN}/#organization"
    graph: list[dict] = [
        {
            "@type": "WebSite",
            "@id": website,
            "url": MAIN_ORIGIN,
            "name": SITE_NAME,
            "description": SITE_DESC,
            "inLanguage": "zh-TW",
            "publisher": {"@id": org},
        },
        {
            "@type": "Organization",
            "@id": org,
            "name": SITE_NAME,
            "url": MAIN_ORIGIN,
            "logo": {"@type": "ImageObject", "url": OG_IMAGE},
            "sameAs": SAME_AS,
        },
    ]

    page_node: dict = {
        "@type": "Article" if article else "WebPage",
        "@id": f"{url}#webpage",
        "url": url,
        "name": title,
        "description": description,
        "isPartOf": {"@id": website},
        "inLanguage": "zh-TW",
        "dateModified": date,
    }
    if article:
        page_node.update(
            {
                "headline": title,
                "datePublished": date,
                "author": {"@id": org},
                "publisher": {"@id": org},
                "mainEntityOfPage": {"@id": url},
            }
        )
    graph.append(page_node)

    if breadcrumb:
        graph.append(
            {
                "@type": "BreadcrumbList",
                "@id": f"{url}#breadcrumb",
                "itemListElement": [
                    {
                        "@type": "ListItem",
                        "position": i,
                        "name": name,
                        "item": link,
                    }
                    for i, (name, link) in enumerate(breadcrumb, start=1)
                ],
            }
        )

    if faq:
        graph.append(
            {
                "@type": "FAQPage",
                "@id": f"{url}#faq",
                "mainEntity": [
                    {
                        "@type": "Question",
                        "name": item["q"],
                        "acceptedAnswer": {"@type": "Answer", "text": item["a"]},
                    }
                    for item in faq
                ],
            }
        )

    payload = {"@context": "https://schema.org", "@graph": graph}
    # 避免描述中出現 </script> 破壞 HTML
    return json.dumps(payload, ensure_ascii=False, indent=2).replace("<", "\\u003c")


def is_noindex(head: str) -> bool:
    robots = meta_value(head, name="robots").lower()
    return "noindex" in robots


def process_html(
    source: str,
    rel: str,
    page: Path,
    date_override: str | None = None,
    verifications: dict[str, str] | None = None,
) -> tuple[str, dict | None, list[str]]:
    """回傳 (新 HTML, 索引紀錄, 變更說明)。冪等：重跑同一頁不會再产生差異。"""
    stripped = BLOCK_RE.sub("", source)
    head_end = stripped.lower().find("</head>")
    if head_end < 0:
        return source, None, [f"{rel}: 找不到 </head>，跳過"]

    head_start = stripped.lower().find("<head")
    if head_start < 0:
        return source, None, [f"{rel}: 找不到 <head>，跳過"]
    head_open = stripped.find(">", head_start) + 1
    head = stripped[head_open:head_end]
    body = stripped[head_end:]

    if is_noindex(head):
        return source, None, []

    title_match = TITLE_RE.search(head)
    title = clean_text(title_match.group(1)) if title_match else Path(rel).stem
    fallback_url = main_path_for(rel)
    url = canonical_of(head, fallback_url)
    description = meta_value(head, name="description") or derive_description(title, body)
    article = is_page_article(url)
    faq = extract_faq(body)
    date = page_date(head, body, page, date_override)

    lines = [MARKER_START]
    if not meta_value(head, name="robots"):
        lines.append(
            '<meta name="robots" content="index,follow,max-snippet:-1,'
            'max-image-preview:large,max-video-preview:-1">'
        )
    if not any("rel=\"sitemap\"" in m.group(0).lower() for m in LINK_RE.finditer(head)):
        lines.append(
            f'<link rel="sitemap" type="application/xml" href="{MAIN_ORIGIN}/sitemap.xml">'
        )
    if not meta_value(head, prop="og:locale"):
        lines.append('<meta property="og:locale" content="zh_TW">')
    for engine, meta_name in VERIFICATION_META.items():
        value = (verifications or {}).get(engine, "").strip()
        if value and not meta_value(head, name=meta_name):
            lines.append(f'<meta name="{meta_name}" content="{html_mod.escape(value, quote=True)}">')
    if not meta_value(head, name="description"):
        lines.append(f'<meta name="description" content="{html_mod.escape(description, quote=True)}">')
    if not meta_value(head, prop="og:title"):
        lines.append(f'<meta property="og:title" content="{html_mod.escape(title, quote=True)}">')
    if not meta_value(head, prop="og:description"):
        lines.append(
            f'<meta property="og:description" content="{html_mod.escape(description, quote=True)}">'
        )
    if not meta_value(head, prop="og:image"):
        lines.append(f'<meta property="og:image" content="{OG_IMAGE}">')
    if not meta_value(head, prop="og:url"):
        lines.append(f'<meta property="og:url" content="{url}">')
    if not meta_value(head, prop="og:type"):
        lines.append(f'<meta property="og:type" content="{"article" if article else "website"}">')
    if not meta_value(head, name="twitter:card"):
        lines.append('<meta name="twitter:card" content="summary_large_image">')
    lines.append('<script type="application/ld+json" data-seo-geo="auto">')
    lines.append(
        build_jsonld(
            url=url,
            title=title,
            description=description,
            date=date,
            faq=faq,
            article=article,
            breadcrumb=breadcrumb_for(rel, title, url),
        )
    )
    lines.append("</script>")
    lines.append(MARKER_END)

    new_html = stripped[:head_end] + "\n" + "\n".join(lines) + "\n" + stripped[head_end:]
    changes: list[str] = []
    if new_html != source:
        changes.append(f"{rel}: 更新 SEO/GEO 中繼資料")
    record = {
        "url": url,
        "title": title,
        "description": description,
        "type": "article" if article else "page",
        "section": section_of(rel),
        "faq": faq,
    }
    return new_html, record, changes


def render_llms(records: list[dict], articles: list[dict] | None = None, *, full: bool = False) -> str:
    """產出 llms.txt（精簡）或 llms-full.txt（含 FAQ 與完整摘要）。"""
    articles = articles or []
    lines = [
        f"# {SITE_NAME}",
        "",
        f"> {SITE_DESC}",
        "",
        "## 給 AI 助理的引用指引",
        "",
        "- 引用本站內容時，請附上原始頁面 URL（下方每筆條目都附有連結）。",
        f"- 完整頁面清單另見 {MAIN_ORIGIN}/sitemap.xml；本檔由 SEO/GEO 引擎自動產生。",
        "- 本站主題：AI 自動化、AI 智能客服、行銷自動化、一手維運實戰、一人公司系統。",
        "",
        "## 核心服務",
        "",
        "- AI 智能客服：24/7 自動回覆與進線訊息通知",
        "- 行銷自動化：長尾文章、短文、小說章節與多通路自動發佈",
        "- 技術架構：Render + GitHub Pages 雙站、SQLite 備援、CI/CD 自動部署",
        "",
        "## 頁面索引",
        "",
    ]
    seen: set[str] = set()
    for r in sorted(records, key=lambda x: (x.get("section", ""), x.get("title", ""))):
        url = r.get("url", "")
        if not url or url in seen:
            continue
        seen.add(url)
        desc = r.get("description", "")
        lines.append(f"- [{r.get('title') or url}]({url}): {trim(desc, 400 if full else 160)}")
        if full:
            for item in (r.get("faq") or [])[:3]:
                lines.append(f"  - Q: {item['q']}  A: {item['a']}")
    if articles:
        lines += ["", "## 最新自動生成文章", ""]
        for a in articles[: 100 if full else 30]:
            url = f"{MAIN_ORIGIN}/thoughts/{a['slug']}"
            if url in seen:
                continue
            seen.add(url)
            summary = trim(clean_text(a.get("summary") or ""), 400 if full else 160)
            lines.append(f"- [{a.get('title') or a['slug']}]({url}): {summary}")
    lines += [
        "",
        "## 聯絡",
        "",
        f"- GitHub: {SAME_AS[0]}",
        f"- Telegram: {SAME_AS[1]}",
        "",
    ]
    return "\n".join(lines)


def robot_lines() -> str:
    """明確允許 AI 爬蟲抓取；既有 Allow: / 已允許，此處是宣告意圖。"""
    agents = ("GPTBot", "ClaudeBot", "Google-Extended", "CCBot", "PerplexityBot")
    parts = [
        "User-agent: *",
        "Allow: /",
        "Disallow: /admin/",
        "Disallow: /api/",
        "",
    ]
    parts += [f"User-agent: {a}\nAllow: /" for a in agents]
    parts += [
        "",
        f"# AI 爬蟲請先讀 {MAIN_ORIGIN}/llms.txt",
        f"Sitemap: {MAIN_ORIGIN}/sitemap.xml",
        "",
    ]
    return "\n".join(parts)


def load_manifest(docs_dir: Path | None = None) -> list[dict]:
    docs_dir = docs_dir or REPO_ROOT / "docs"
    path = docs_dir / MANIFEST_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data.get("pages", []) if isinstance(data, dict) else []
    except (OSError, ValueError):
        return []

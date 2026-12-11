#!/usr/bin/env python3
"""Zero-dependency static site generator for easternvikings.tech."""

from __future__ import annotations

import argparse
import datetime as dt
import html
import os
import re
import shutil
import sys
from pathlib import Path

SITE_DOMAIN = "easternvikings.tech"
SITE_URL = f"https://{SITE_DOMAIN}"
ROOT = Path(__file__).resolve().parent
CONTENT_DIR = ROOT / "content" / "fogg" / "posts"
TEMPLATES_DIR = ROOT / "templates"
STATIC_DIR = ROOT / "static"
DIST_DIR = ROOT / "dist"


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s or "section"


def parse_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    text = raw.lstrip("\ufeff")
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end == -1:
        return {}, text
    meta_block = text[4:end]
    body = text[end + 5 :]
    meta: dict[str, str] = {}
    for line in meta_block.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        k, v = line.split(":", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        meta[k.strip().lower()] = v
    return meta, body


def render_inline(text: str) -> str:
    """Render inline Markdown (code spans, images, links, bold, italic)."""
    placeholders: list[str] = []

    def stash(fragment: str) -> str:
        idx = len(placeholders)
        placeholders.append(fragment)
        return f"\x00PH{idx}\x00"

    # Inline code first so contents are escaped verbatim.
    def _code(m: re.Match[str]) -> str:
        return stash(f"<code>{html.escape(m.group(1))}</code>")

    s = re.sub(r"`([^`]+)`", _code, text)

    # Images ![alt](url)
    def _img(m: re.Match[str]) -> str:
        alt = html.escape(m.group(1), quote=True)
        src = html.escape(m.group(2).strip(), quote=True)
        return stash(f'<img src="{src}" alt="{alt}" loading="lazy">')

    s = re.sub(r"!\[([^\]]*)\]\(([^)]+)\)", _img, s)

    # Links [label](url)
    def _link(m: re.Match[str]) -> str:
        label = render_inline_formatting(html.escape(m.group(1)))
        href = html.escape(m.group(2).strip(), quote=True)
        extra = ' target="_blank" rel="noopener noreferrer"' if href.startswith(("http://", "https://")) else ""
        return stash(f'<a href="{href}"{extra}>{label}</a>')

    s = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", _link, s)

    s = html.escape(s)
    s = render_inline_formatting(s)

    for idx, frag in enumerate(placeholders):
        s = s.replace(f"\x00PH{idx}\x00", frag)
    return s


def render_inline_formatting(escaped: str) -> str:
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escaped)
    s = re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"<em>\1</em>", s)
    return s


def render_markdown(md: str) -> str:
    """Minimal, reliable Markdown renderer for technical changelog posts."""
    lines = md.replace("\r\n", "\n").split("\n")
    out: list[str] = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # Fenced code block
        if stripped.startswith("```"):
            lang = stripped[3:].strip()
            code_lines: list[str] = []
            i += 1
            while i < n and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            if i < n:
                i += 1
            cls = f' class="language-{html.escape(lang, quote=True)}"' if lang else ""
            code_html = html.escape("\n".join(code_lines))
            out.append(f"<pre><code{cls}>{code_html}</code></pre>")
            continue

        # Horizontal rule
        if re.fullmatch(r"[-*_]{3,}", stripped):
            out.append("<hr>")
            i += 1
            continue

        # Headings
        m = re.match(r"^(#{1,4})\s+(.+)$", stripped)
        if m:
            level = len(m.group(1))
            raw_title = m.group(2).strip()
            anchor = slugify(re.sub(r"`|\*|\[|\]|\([^)]*\)", "", raw_title))
            out.append(f'<h{level} id="{anchor}">{render_inline(raw_title)}</h{level}>')
            i += 1
            continue

        # Blockquote
        if stripped.startswith(">"):
            quote_lines: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                quote_lines.append(lines[i].strip().lstrip(">").strip())
                i += 1
            out.append(f"<blockquote><p>{render_inline(' '.join(quote_lines))}</p></blockquote>")
            continue

        # Table (header + separator)
        if "|" in stripped and i + 1 < n and re.fullmatch(r"\|?[\s:|-]+\|[\s:|-]*", lines[i + 1].strip()):
            def split_row(r: str) -> list[str]:
                r = r.strip().strip("|")
                return [c.strip() for c in r.split("|")]

            headers = split_row(lines[i])
            i += 2
            rows: list[list[str]] = []
            while i < n and "|" in lines[i].strip() and lines[i].strip():
                rows.append(split_row(lines[i]))
                i += 1
            thead = "".join(f"<th>{render_inline(c)}</th>" for c in headers)
            tbody = "".join(
                "<tr>" + "".join(f"<td>{render_inline(c)}</td>" for c in row) + "</tr>"
                for row in rows
            )
            out.append(f'<div class="table-wrap"><table><thead><tr>{thead}</tr></thead><tbody>{tbody}</tbody></table></div>')
            continue

        # Unordered list
        if re.match(r"^[-*+]\s+", stripped):
            items: list[str] = []
            while i < n and re.match(r"^[-*+]\s+", lines[i].strip()):
                items.append(re.sub(r"^[-*+]\s+", "", lines[i].strip()))
                i += 1
            out.append("<ul>" + "".join(f"<li>{render_inline(it)}</li>" for it in items) + "</ul>")
            continue

        # Ordered list
        if re.match(r"^\d+\.\s+", stripped):
            items = []
            while i < n and re.match(r"^\d+\.\s+", lines[i].strip()):
                items.append(re.sub(r"^\d+\.\s+", "", lines[i].strip()))
                i += 1
            out.append("<ol>" + "".join(f"<li>{render_inline(it)}</li>" for it in items) + "</ol>")
            continue

        # Paragraph
        para_lines = [stripped]
        i += 1
        while i < n:
            nxt = lines[i].strip()
            if (
                not nxt
                or nxt.startswith(("```", "#", ">"))
                or re.fullmatch(r"[-*_]{3,}", nxt)
                or re.match(r"^[-*+]\s+", nxt)
                or re.match(r"^\d+\.\s+", nxt)
            ):
                break
            para_lines.append(nxt)
            i += 1
        out.append(f"<p>{render_inline(' '.join(para_lines))}</p>")

    return "\n".join(out)


def format_date(date_str: str) -> tuple[str, str]:
    try:
        parsed = dt.date.fromisoformat(date_str)
        return parsed.strftime("%b %d, %Y"), f"{parsed.isoformat()}T12:00:00Z"
    except ValueError:
        return date_str, f"{date_str}T12:00:00Z"


def estimate_read_minutes(text: str) -> int:
    words = len(re.findall(r"\w+", text))
    return max(1, round(words / 220))


def load_posts() -> list[dict[str, object]]:
    posts: list[dict[str, object]] = []
    if not CONTENT_DIR.exists():
        return posts

    for path in sorted(CONTENT_DIR.glob("*.md")):
        meta, body = parse_frontmatter(path.read_text(encoding="utf-8"))
        if meta.get("draft", "").lower() in ("true", "1", "yes"):
            continue
        stem = path.stem
        m = re.match(r"^(\d{4}-\d{2}-\d{2})-(.+)$", stem)
        default_date = m.group(1) if m else "2026-01-01"
        default_slug = m.group(2) if m else stem

        slug = meta.get("slug") or default_slug
        date_iso = meta.get("date") or default_date
        date_human, date_rfc3339 = format_date(date_iso)
        title = meta.get("title") or slug.replace("-", " ").title()
        summary = meta.get("summary") or ""
        tag = meta.get("tag") or "Changelog"
        version = meta.get("version") or ""
        body_html = render_markdown(body)
        read_min = estimate_read_minutes(body)

        posts.append(
            {
                "slug": slug,
                "url": f"/fogg/posts/{slug}/",
                "title": title,
                "date": date_iso,
                "date_human": date_human,
                "date_rfc3339": date_rfc3339,
                "summary": summary,
                "tag": tag,
                "version": version,
                "read_min": read_min,
                "body_html": body_html,
                "source": str(path.relative_to(ROOT)),
            }
        )

    posts.sort(key=lambda p: (str(p["date"]), str(p["slug"])), reverse=True)
    return posts


def render_template(name: str, context: dict[str, str]) -> str:
    tpl = (TEMPLATES_DIR / name).read_text(encoding="utf-8")
    for key, value in context.items():
        tpl = tpl.replace(f"{{{{{key}}}}}", value)
    return tpl


def build_post_cards(posts: list[dict[str, object]]) -> str:
    if not posts:
        return '<p class="empty-state">No entries published yet.</p>'
    cards: list[str] = []
    for p in posts:
        version_html = (
            f'<span class="post-version">{html.escape(str(p["version"]))}</span>'
            if p["version"]
            else ""
        )
        cards.append(
            f"""<article class="post-card">
  <a class="post-card-link" href="{html.escape(str(p['url']))}">
    <div class="post-meta">
      <time datetime="{html.escape(str(p['date']))}">{html.escape(str(p['date_human']))}</time>
      <span class="meta-dot" aria-hidden="true">·</span>
      <span class="post-tag">{html.escape(str(p['tag']))}</span>
      {version_html}
      <span class="meta-dot" aria-hidden="true">·</span>
      <span>{p['read_min']} min read</span>
    </div>
    <h3 class="post-card-title">{html.escape(str(p['title']))}</h3>
    <p class="post-card-summary">{html.escape(str(p['summary']))}</p>
  </a>
</article>"""
        )
    return "\n".join(cards)


def build_latest_home_preview(posts: list[dict[str, object]]) -> str:
    if not posts:
        return ""
    p = posts[0]
    return (
        f'<a class="latest-link" href="{html.escape(str(p["url"]))}">'
        f'<span class="latest-label">Latest</span>'
        f'<span class="latest-title">{html.escape(str(p["title"]))}</span>'
        f'<time datetime="{html.escape(str(p["date"]))}">{html.escape(str(p["date_human"]))}</time>'
        f"</a>"
    )


def build_atom_feed(posts: list[dict[str, object]], base_url: str) -> str:
    updated = (
        str(posts[0]["date_rfc3339"])
        if posts
        else dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    entries: list[str] = []
    for p in posts:
        link = f"{base_url}{p['url']}"
        entries.append(
            f"""  <entry>
    <title>{html.escape(str(p['title']))}</title>
    <link href="{html.escape(link)}"/>
    <id>{html.escape(link)}</id>
    <updated>{html.escape(str(p['date_rfc3339']))}</updated>
    <summary>{html.escape(str(p['summary']))}</summary>
    <content type="html">{html.escape(str(p['body_html']))}</content>
  </entry>"""
        )
    entries_xml = "\n".join(entries)
    return f"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Fogg Changelog — Eastern Vikings</title>
  <subtitle>Release notes and engineering updates for Fogg, the local streaming dictation and Omarchy voice agent.</subtitle>
  <link href="{html.escape(base_url)}/fogg/feed.xml" rel="self"/>
  <link href="{html.escape(base_url)}/fogg/"/>
  <id>{html.escape(base_url)}/fogg/</id>
  <updated>{html.escape(updated)}</updated>
  <author>
    <name>Eastern Vikings OÜ</name>
  </author>
{entries_xml}
</feed>
"""


def write_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def build(base_url: str = SITE_URL) -> None:
    base_url = base_url.rstrip("/")
    if DIST_DIR.exists():
        shutil.rmtree(DIST_DIR)
    DIST_DIR.mkdir(parents=True, exist_ok=True)

    # Copy static assets
    if STATIC_DIR.exists():
        for src in STATIC_DIR.rglob("*"):
            if src.is_file():
                rel = src.relative_to(STATIC_DIR)
                dst = DIST_DIR / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)

    # GitHub Pages markers
    write_file(DIST_DIR / "CNAME", f"{SITE_DOMAIN}\n")
    write_file(DIST_DIR / ".nojekyll", "")

    posts = load_posts()
    year = str(dt.date.today().year)
    common = {
        "site_url": base_url,
        "site_domain": SITE_DOMAIN,
        "year": year,
    }

    # Home page: /
    home_html = render_template(
        "home.html",
        {
            **common,
            "latest_post": build_latest_home_preview(posts),
            "post_count": str(len(posts)),
        },
    )
    write_file(DIST_DIR / "index.html", home_html)

    # Fogg hub + changelog: /fogg/
    fogg_html = render_template(
        "fogg.html",
        {
            **common,
            "posts_list": build_post_cards(posts),
            "post_count": str(len(posts)),
        },
    )
    write_file(DIST_DIR / "fogg" / "index.html", fogg_html)

    # Individual post pages: /fogg/posts/<slug>/
    for idx, p in enumerate(posts):
        newer = posts[idx - 1] if idx > 0 else None
        older = posts[idx + 1] if idx + 1 < len(posts) else None
        nav_parts: list[str] = []
        if newer:
            nav_parts.append(
                f'<a class="post-nav-link prev" href="{html.escape(str(newer["url"]))}">'
                f'<span class="post-nav-label">Newer</span>'
                f'<span class="post-nav-title">{html.escape(str(newer["title"]))}</span></a>'
            )
        else:
            nav_parts.append('<span class="post-nav-spacer"></span>')
        if older:
            nav_parts.append(
                f'<a class="post-nav-link next" href="{html.escape(str(older["url"]))}">'
                f'<span class="post-nav-label">Older</span>'
                f'<span class="post-nav-title">{html.escape(str(older["title"]))}</span></a>'
            )
        else:
            nav_parts.append('<span class="post-nav-spacer"></span>')

        version_badge = (
            f'<span class="post-version">{html.escape(str(p["version"]))}</span>'
            if p["version"]
            else ""
        )

        post_html = render_template(
            "post.html",
            {
                **common,
                "title": html.escape(str(p["title"])),
                "summary": html.escape(str(p["summary"]), quote=True),
                "summary_text": html.escape(str(p["summary"])),
                "date": html.escape(str(p["date"])),
                "date_human": html.escape(str(p["date_human"])),
                "tag": html.escape(str(p["tag"])),
                "version_badge": version_badge,
                "read_min": str(p["read_min"]),
                "canonical_url": f"{base_url}{p['url']}",
                "body": str(p["body_html"]),
                "post_nav": "\n".join(nav_parts),
            },
        )
        write_file(DIST_DIR / "fogg" / "posts" / str(p["slug"]) / "index.html", post_html)

    # Atom feed: /fogg/feed.xml
    write_file(DIST_DIR / "fogg" / "feed.xml", build_atom_feed(posts, base_url))

    # 404 page
    write_file(DIST_DIR / "404.html", render_template("404.html", common))

    print(f"Built {len(posts)} post(s) into {DIST_DIR}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build easternvikings.tech static site.")
    parser.add_argument("--base-url", default=SITE_URL, help="Canonical base URL")
    args = parser.parse_args(argv)
    build(base_url=args.base_url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

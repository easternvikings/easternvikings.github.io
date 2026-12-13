#!/usr/bin/env python3
"""Local visual + source HTML editor for easternvikings.tech.

Zero external dependencies. Run:
    python3 editor.py
"""

from __future__ import annotations

import argparse
import datetime as dt
import html as html_lib
import json
import mimetypes
import re
import secrets
import subprocess
import sys
import urllib.parse
import webbrowser
from html.parser import HTMLParser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import build as site_build

ROOT = Path(__file__).resolve().parent
TEMPLATES_DIR = ROOT / "templates"
PAGES_DIR = ROOT / "pages"
POSTS_DIR = ROOT / "content" / "fogg" / "posts"
DIST_DIR = ROOT / "dist"

CORE_PAGES = [
    {"path": "templates/home.html", "label": "Home", "route": "/"},
    {"path": "templates/fogg.html", "label": "Fogg", "route": "/fogg/"},
    {"path": "templates/404.html", "label": "404", "route": "/404.html"},
    {"path": "templates/post.html", "label": "Post Shell", "route": "/fogg/posts/"},
]

PROTECTED_PATHS = {p["path"] for p in CORE_PAGES}


def safe_resolve(rel_path: str) -> Path:
    if not rel_path or rel_path.startswith("/") or ".." in Path(rel_path).parts:
        raise ValueError("Invalid path")
    target = (ROOT / rel_path).resolve()
    try:
        target.relative_to(ROOT)
    except ValueError as exc:
        raise ValueError("Path escapes repository") from exc
    return target


def extract_head_meta(doc: str) -> dict[str, str]:
    title_m = re.search(r"<title>(.*?)</title>", doc, re.IGNORECASE | re.DOTALL)
    desc_m = re.search(
        r'<meta\s+name=["\']description["\']\s+content=["\'](.*?)["\']\s*/?>',
        doc,
        re.IGNORECASE | re.DOTALL,
    )
    return {
        "title": html_lib.unescape(title_m.group(1).strip()) if title_m else "",
        "description": html_lib.unescape(desc_m.group(1).strip()) if desc_m else "",
    }


def extract_body(doc: str) -> str:
    m = re.search(r"<body\b[^>]*>(.*?)</body>", doc, re.IGNORECASE | re.DOTALL)
    if m:
        return m.group(1).strip()
    return doc.strip()


def update_html_document(original: str, *, title: str | None, description: str | None, body_html: str) -> str:
    doc = original
    if title is not None:
        esc_title = html_lib.escape(title)
        if re.search(r"<title>.*?</title>", doc, re.IGNORECASE | re.DOTALL):
            doc = re.sub(
                r"<title>.*?</title>",
                lambda _: f"<title>{esc_title}</title>",
                doc,
                count=1,
                flags=re.IGNORECASE | re.DOTALL,
            )
    if description is not None:
        esc_desc = html_lib.escape(description, quote=True)
        if re.search(r'<meta\s+name=["\']description["\'][^>]*>', doc, re.IGNORECASE):
            doc = re.sub(
                r'<meta\s+name=["\']description["\'][^>]*>',
                lambda _: f'<meta name="description" content="{esc_desc}">',
                doc,
                count=1,
                flags=re.IGNORECASE,
            )
    indented = "\n".join(("  " + line if line.strip() else "") for line in body_html.strip().splitlines())
    if re.search(r"<body\b[^>]*>.*?</body>", doc, re.IGNORECASE | re.DOTALL):
        doc = re.sub(
            r"(<body\b[^>]*>).*?(</body>)",
            lambda m: f"{m.group(1)}\n{indented}\n{m.group(2)}",
            doc,
            count=1,
            flags=re.IGNORECASE | re.DOTALL,
        )
    else:
        doc = body_html.strip() + "\n"
    return doc


class _HTMLToMarkdown(HTMLParser):
    """Best-effort converter from clean semantic HTML back to readable Markdown."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.stack: list[str] = []
        self.list_stack: list[tuple[str, int]] = []
        self.in_pre = False
        self.in_code = False
        self.link_href: str | None = None
        self.link_buf: list[str] | None = None
        self.in_table = False
        self.table_rows: list[list[str]] = []
        self.current_row: list[str] | None = None
        self.current_cell: list[str] | None = None

    def _emit(self, text: str) -> None:
        if self.link_buf is not None:
            self.link_buf.append(text)
        elif self.current_cell is not None:
            self.current_cell.append(text)
        else:
            self.out.append(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr_map = dict(attrs)
        self.stack.append(tag)
        if tag in ("h1", "h2", "h3", "h4"):
            self._emit("\n\n" + "#" * int(tag[1]) + " ")
        elif tag == "p":
            if "blockquote" in self.stack:
                self._emit("\n> ")
            elif "li" not in self.stack:
                self._emit("\n\n")
        elif tag == "br":
            self._emit("  \n")
        elif tag == "hr":
            self._emit("\n\n---\n\n")
        elif tag in ("strong", "b"):
            self._emit("**")
        elif tag in ("em", "i"):
            self._emit("*")
        elif tag == "kbd":
            self._emit("<kbd>")
        elif tag == "pre":
            self.in_pre = True
            self._emit("\n\n```\n")
        elif tag == "code":
            self.in_code = True
            if not self.in_pre:
                self._emit("`")
        elif tag == "a":
            self.link_href = attr_map.get("href") or ""
            self.link_buf = []
        elif tag == "img":
            alt = attr_map.get("alt") or ""
            src = attr_map.get("src") or ""
            self._emit(f"![{alt}]({src})")
        elif tag == "ul":
            self.list_stack.append(("ul", 0))
            self._emit("\n")
        elif tag == "ol":
            self.list_stack.append(("ol", 0))
            self._emit("\n")
        elif tag == "li":
            if self.list_stack:
                kind, idx = self.list_stack[-1]
                idx += 1
                self.list_stack[-1] = (kind, idx)
                prefix = f"{idx}. " if kind == "ol" else "- "
            else:
                prefix = "- "
            self._emit(f"\n{prefix}")
        elif tag == "table":
            self.in_table = True
            self.table_rows = []
        elif tag == "tr" and self.in_table:
            self.current_row = []
        elif tag in ("th", "td") and self.in_table:
            self.current_cell = []

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self.stack and self.stack[-1] == tag:
            self.stack.pop()
        if tag in ("h1", "h2", "h3", "h4"):
            self._emit("\n")
        elif tag in ("strong", "b"):
            self._emit("**")
        elif tag in ("em", "i"):
            self._emit("*")
        elif tag == "kbd":
            self._emit("</kbd>")
        elif tag == "code":
            if not self.in_pre:
                self._emit("`")
            self.in_code = False
        elif tag == "pre":
            self.in_pre = False
            self._emit("\n```\n")
        elif tag == "a" and self.link_buf is not None:
            label = "".join(self.link_buf).strip()
            href = self.link_href or ""
            self.link_buf = None
            self.link_href = None
            self._emit(f"[{label}]({href})")
        elif tag in ("ul", "ol"):
            if self.list_stack:
                self.list_stack.pop()
            self._emit("\n")
        elif tag in ("th", "td") and self.current_cell is not None and self.current_row is not None:
            cell = " ".join("".join(self.current_cell).split())
            self.current_row.append(cell)
            self.current_cell = None
        elif tag == "tr" and self.current_row is not None:
            if self.current_row:
                self.table_rows.append(self.current_row)
            self.current_row = None
        elif tag == "table" and self.in_table:
            self.in_table = False
            if self.table_rows:
                cols = max(len(r) for r in self.table_rows)
                lines = ["\n"]
                for idx, row in enumerate(self.table_rows):
                    padded = row + [""] * (cols - len(row))
                    lines.append("| " + " | ".join(padded) + " |")
                    if idx == 0:
                        lines.append("| " + " | ".join([":---"] * cols) + " |")
                lines.append("\n")
                self._emit("\n".join(lines))
            self.table_rows = []

    def handle_data(self, data: str) -> None:
        if self.in_pre:
            self._emit(data)
        else:
            collapsed = re.sub(r"[ \t\r\n]+", " ", data)
            if collapsed == " " and (not self.out or self.out[-1].endswith(("\n", " "))):
                return
            self._emit(collapsed)


def html_to_markdown(fragment: str) -> str:
    parser = _HTMLToMarkdown()
    parser.feed(fragment)
    parser.close()
    md = "".join(parser.out)
    md = re.sub(r"\n{3,}", "\n\n", md).strip()
    return md + "\n"


def format_frontmatter(meta: dict[str, str]) -> str:
    order = ["title", "date", "tag", "version", "summary", "slug", "draft"]
    lines = ["---"]
    seen: set[str] = set()
    for k in order:
        v = (meta.get(k) or "").strip()
        if v:
            lines.append(f"{k}: {v}")
            seen.add(k)
    for k, v in meta.items():
        if k not in seen and (v or "").strip():
            lines.append(f"{k}: {v.strip()}")
    lines.append("---")
    return "\n".join(lines) + "\n\n"


def get_dynamic_tokens() -> dict[str, str]:
    posts = site_build.load_posts()
    year = str(dt.date.today().year)
    return {
        "latest_post": site_build.build_latest_home_preview(posts),
        "earlier_posts": site_build.build_earlier_home_posts(posts),
        "posts_list": site_build.build_post_cards(posts),
        "year": year,
        "site_url": site_build.SITE_URL,
        "site_domain": site_build.SITE_DOMAIN,
        "post_count": str(len(posts)),
        "title": "Post Title",
        "date": dt.date.today().isoformat(),
        "date_human": dt.date.today().strftime("%b %d, %Y"),
        "tag": "Release",
        "version_badge": " · v1.x.x",
        "read_min": "3",
        "summary_text": "One-sentence summary of the changelog post.",
        "body": "<p>Post body content renders here.</p>",
        "post_nav": '<p>Newer: <a href="#">Next post</a></p>',
    }


def list_all_items() -> dict[str, object]:
    site_pages = []
    for p in CORE_PAGES:
        fp = ROOT / p["path"]
        if fp.exists():
            site_pages.append({**p, "kind": "page", "deletable": False})

    custom_pages = []
    if PAGES_DIR.exists():
        for fp in sorted(PAGES_DIR.rglob("*.html")):
            rel = str(fp.relative_to(ROOT))
            slug = fp.relative_to(PAGES_DIR).with_suffix("").as_posix()
            route = "/" if slug == "index" else f"/{slug}/"
            meta = extract_head_meta(fp.read_text(encoding="utf-8"))
            custom_pages.append(
                {
                    "path": rel,
                    "label": meta["title"] or slug,
                    "route": route,
                    "kind": "page",
                    "deletable": True,
                }
            )

    posts = []
    if POSTS_DIR.exists():
        paths = sorted(
            list(POSTS_DIR.glob("*.md")) + list(POSTS_DIR.glob("*.html")),
            key=lambda x: x.name,
            reverse=True,
        )
        for fp in paths:
            rel = str(fp.relative_to(ROOT))
            meta, _ = site_build.parse_frontmatter(fp.read_text(encoding="utf-8"))
            stem = fp.stem
            m = re.match(r"^(\d{4}-\d{2}-\d{2})-(.+)$", stem)
            slug = meta.get("slug") or (m.group(2) if m else stem)
            posts.append(
                {
                    "path": rel,
                    "label": meta.get("title") or slug,
                    "date": meta.get("date") or (m.group(1) if m else ""),
                    "version": meta.get("version") or "",
                    "route": f"/fogg/posts/{slug}/",
                    "kind": "post",
                    "format": "html" if fp.suffix.lower() == ".html" else "md",
                    "deletable": True,
                }
            )

    return {
        "site_pages": site_pages,
        "custom_pages": custom_pages,
        "posts": posts,
    }


def load_item(rel_path: str) -> dict[str, object]:
    fp = safe_resolve(rel_path)
    if not fp.exists() or not fp.is_file():
        raise FileNotFoundError(rel_path)

    raw = fp.read_text(encoding="utf-8")
    is_post = fp.is_relative_to(POSTS_DIR)

    if is_post:
        meta, body = site_build.parse_frontmatter(raw)
        is_html = fp.suffix.lower() == ".html"
        body_html = body.strip() if is_html else site_build.render_markdown(body)
        stem = fp.stem
        m = re.match(r"^(\d{4}-\d{2}-\d{2})-(.+)$", stem)
        slug = meta.get("slug") or (m.group(2) if m else stem)
        return {
            "path": rel_path,
            "kind": "post",
            "format": "html" if is_html else "md",
            "route": f"/fogg/posts/{slug}/",
            "deletable": True,
            "meta": {
                "title": meta.get("title", ""),
                "date": meta.get("date") or (m.group(1) if m else dt.date.today().isoformat()),
                "tag": meta.get("tag", "Release"),
                "version": meta.get("version", ""),
                "summary": meta.get("summary", ""),
                "draft": meta.get("draft", ""),
            },
            "body_html": body_html,
            "source": raw,
            "tokens": {},
        }

    meta = extract_head_meta(raw)
    route = "/"
    for p in CORE_PAGES:
        if p["path"] == rel_path:
            route = p["route"]
            break
    else:
        if fp.is_relative_to(PAGES_DIR):
            slug = fp.relative_to(PAGES_DIR).with_suffix("").as_posix()
            route = "/" if slug == "index" else f"/{slug}/"

    return {
        "path": rel_path,
        "kind": "page",
        "format": "html",
        "route": route,
        "deletable": rel_path not in PROTECTED_PATHS,
        "meta": meta,
        "body_html": extract_body(raw),
        "source": raw,
        "tokens": get_dynamic_tokens(),
    }


def save_item(payload: dict[str, object]) -> dict[str, object]:
    rel_path = str(payload.get("path") or "")
    fp = safe_resolve(rel_path)
    if not fp.exists():
        raise FileNotFoundError(rel_path)

    mode = str(payload.get("mode") or "visual")
    is_post = fp.is_relative_to(POSTS_DIR)

    if mode == "source":
        source = str(payload.get("source") or "")
        fp.write_text(source, encoding="utf-8")
    elif is_post:
        meta = payload.get("meta") or {}
        if not isinstance(meta, dict):
            meta = {}
        clean_meta = {str(k): str(v) for k, v in meta.items()}
        body_html = str(payload.get("body_html") or "")
        is_html = fp.suffix.lower() == ".html"
        body_out = body_html.strip() + "\n" if is_html else html_to_markdown(body_html)
        fp.write_text(format_frontmatter(clean_meta) + body_out, encoding="utf-8")
    else:
        original = fp.read_text(encoding="utf-8")
        meta = payload.get("meta") or {}
        if not isinstance(meta, dict):
            meta = {}
        body_html = str(payload.get("body_html") or "")
        updated = update_html_document(
            original,
            title=str(meta.get("title")) if "title" in meta else None,
            description=str(meta.get("description")) if "description" in meta else None,
            body_html=body_html,
        )
        fp.write_text(updated, encoding="utf-8")

    build_info = site_build.build()
    return {
        "ok": True,
        "build": build_info,
        "item": load_item(rel_path),
        "git": get_git_status(),
    }


def create_item(payload: dict[str, object]) -> dict[str, object]:
    kind = str(payload.get("kind") or "page")
    title = str(payload.get("title") or "").strip() or ("Untitled Page" if kind == "page" else "Untitled Post")
    raw_slug = str(payload.get("slug") or "").strip() or title
    slug = site_build.slugify(raw_slug)

    if kind == "post":
        today = dt.date.today().isoformat()
        fmt = "md" if str(payload.get("format") or "html") == "md" else "html"
        POSTS_DIR.mkdir(parents=True, exist_ok=True)
        fp = POSTS_DIR / f"{today}-{slug}.{fmt}"
        if fp.exists():
            raise FileExistsError(f"{fp.name} already exists")
        meta = {
            "title": title,
            "date": today,
            "tag": str(payload.get("tag") or "Release").strip(),
            "version": str(payload.get("version") or "").strip(),
            "summary": str(payload.get("summary") or "Short one-line summary.").strip(),
        }
        body = (
            "<p>Write your update directly here as pure HTML.</p>\n"
            if fmt == "html"
            else "Write your update here.\n"
        )
        fp.write_text(format_frontmatter(meta) + body, encoding="utf-8")
        rel = str(fp.relative_to(ROOT))
    else:
        PAGES_DIR.mkdir(parents=True, exist_ok=True)
        fp = PAGES_DIR / f"{slug}.html"
        if fp.exists():
            raise FileExistsError(f"{fp.name} already exists")
        esc_title = html_lib.escape(title)
        doc = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light dark">
  <title>{esc_title} — Eastern Vikings</title>
  <meta name="description" content="{esc_title} — Eastern Vikings OÜ.">
  <link rel="canonical" href="{{{{site_url}}}}/{slug}/">
  <link rel="icon" href="/favicon.svg" type="image/svg+xml">
</head>
<body>
  <header>
    <nav aria-label="Primary">
      <a href="/">Eastern Vikings</a> / <strong>{esc_title}</strong> &mdash;
      <a href="/fogg/">Fogg</a> &middot;
      <a href="/fogg/feed.xml">Changelog</a> &middot;
      <a href="https://github.com/easternvikings" rel="noopener">GitHub</a>
    </nav>
  </header>

  <hr>

  <main>
    <h1>{esc_title}</h1>
    <p>Pure HTML page. Click to edit directly.</p>
  </main>

  <hr>

  <footer>
    <small>
      &copy; {{{{year}}}} Eastern Vikings OÜ &middot;
      <a href="/">Eastern Vikings</a> &middot;
      <a href="/fogg/">Fogg</a> &middot;
      <a href="https://github.com/easternvikings" rel="noopener">GitHub</a>
    </small>
  </footer>
</body>
</html>
"""
        fp.write_text(doc, encoding="utf-8")
        rel = str(fp.relative_to(ROOT))

    site_build.build()
    return {
        "ok": True,
        "items": list_all_items(),
        "item": load_item(rel),
        "git": get_git_status(),
    }


def delete_item(rel_path: str) -> dict[str, object]:
    if rel_path in PROTECTED_PATHS:
        raise PermissionError("Core site templates cannot be deleted")
    fp = safe_resolve(rel_path)
    if not (fp.is_relative_to(PAGES_DIR) or fp.is_relative_to(POSTS_DIR)):
        raise PermissionError("Only custom pages and posts can be deleted")
    if fp.exists():
        fp.unlink()
    site_build.build()
    return {"ok": True, "items": list_all_items(), "git": get_git_status()}


def _run_git(*args: str) -> tuple[int, str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    output = (proc.stdout + proc.stderr).strip()
    return proc.returncode, output


def get_git_status() -> dict[str, object]:
    _, branch = _run_git("rev-parse", "--abbrev-ref", "HEAD")
    _, status_out = _run_git("status", "--porcelain")
    files = [line for line in status_out.splitlines() if line.strip()]
    _, diff_unstaged = _run_git("diff")
    _, diff_staged = _run_git("diff", "--cached")
    diff = "\n".join(x for x in (diff_staged, diff_unstaged) if x).strip()
    return {
        "branch": branch or "master",
        "dirty": bool(files),
        "files": files,
        "diff": diff[:40000],
    }


def publish_to_prod(message: str) -> dict[str, object]:
    msg = (message or "").strip() or "Update easternvikings.tech"
    site_build.build()
    status = get_git_status()
    if not status["dirty"]:
        return {"ok": True, "message": "Nothing to commit — already up to date.", "git": status}
    code, out = _run_git("add", "-A")
    if code != 0:
        return {"ok": False, "error": f"git add failed: {out}"}
    code, out = _run_git("commit", "-m", msg)
    if code != 0:
        return {"ok": False, "error": f"git commit failed: {out}"}
    commit_out = out
    code, push_out = _run_git("push", "origin", "HEAD")
    if code != 0:
        return {"ok": False, "error": f"Committed locally, but git push failed: {push_out}"}
    _, sha = _run_git("rev-parse", "--short", "HEAD")
    return {
        "ok": True,
        "sha": sha,
        "message": f"Pushed {sha} to origin/{status['branch']} — GitHub Pages deploy started.",
        "log": f"{commit_out}\n{push_out}".strip(),
        "git": get_git_status(),
    }


EDITOR_HTML = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Eastern Vikings — HTML Editor</title>
  <style>
    :root {
      --bg: #0f1014;
      --panel: #16181f;
      --raised: #1e212b;
      --ink: #eef0f6;
      --muted: #939aaf;
      --soft: #666d82;
      --line: rgba(255, 255, 255, 0.09);
      --line-strong: rgba(255, 255, 255, 0.16);
      --accent: #e56338;
      --accent-soft: rgba(229, 99, 56, 0.14);
      --ok: #34c77b;
      --danger: #eb5757;
      --sans: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", sans-serif;
      --mono: ui-monospace, "JetBrains Mono", "SF Mono", Menlo, monospace;
    }

    *, *::before, *::after { box-sizing: border-box; }

    html, body {
      margin: 0;
      height: 100%;
      background: var(--bg);
      color: var(--ink);
      font-family: var(--sans);
      font-size: 13px;
      -webkit-font-smoothing: antialiased;
    }

    .app {
      display: grid;
      grid-template-columns: 232px minmax(0, 1fr);
      height: 100vh;
      overflow: hidden;
    }

    /* Sidebar */
    .sidebar {
      background: var(--panel);
      border-right: 1px solid var(--line);
      display: flex;
      flex-direction: column;
      min-height: 0;
    }

    .side-head {
      padding: 14px 14px 12px;
      border-bottom: 1px solid var(--line);
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
    }

    .brand {
      display: flex;
      align-items: center;
      gap: 8px;
      font-weight: 600;
      letter-spacing: -0.02em;
      font-size: 13.5px;
    }

    .brand-dot {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: var(--accent);
    }

    .side-scroll {
      flex: 1;
      overflow-y: auto;
      padding: 12px 10px;
      display: flex;
      flex-direction: column;
      gap: 16px;
    }

    .group-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 0 6px 6px;
      font-family: var(--mono);
      font-size: 10px;
      letter-spacing: 0.1em;
      text-transform: uppercase;
      color: var(--soft);
    }

    .mini-add {
      border: 1px solid var(--line);
      background: transparent;
      color: var(--muted);
      font-family: var(--mono);
      font-size: 10px;
      padding: 2px 6px;
      border-radius: 5px;
      cursor: pointer;
    }

    .mini-add:hover { color: var(--ink); border-color: var(--line-strong); }

    .nav-list {
      list-style: none;
      margin: 0;
      padding: 0;
      display: flex;
      flex-direction: column;
      gap: 2px;
    }

    .nav-item {
      width: 100%;
      text-align: left;
      border: 0;
      background: transparent;
      color: var(--muted);
      font-family: var(--sans);
      font-size: 12.5px;
      padding: 7px 8px;
      border-radius: 7px;
      cursor: pointer;
      display: flex;
      flex-direction: column;
      gap: 2px;
      transition: background 0.12s ease, color 0.12s ease;
    }

    .nav-item:hover { background: rgba(255, 255, 255, 0.04); color: var(--ink); }
    .nav-item.active { background: var(--raised); color: var(--ink); font-weight: 500; }

    .nav-item-title {
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }

    .nav-item-sub {
      font-family: var(--mono);
      font-size: 10px;
      color: var(--soft);
    }

    .side-foot {
      padding: 12px;
      border-top: 1px solid var(--line);
      display: flex;
      flex-direction: column;
      gap: 8px;
    }

    .git-pill {
      display: flex;
      align-items: center;
      justify-content: space-between;
      font-family: var(--mono);
      font-size: 10.5px;
      color: var(--muted);
    }

    .git-badge {
      padding: 2px 7px;
      border-radius: 999px;
      background: rgba(52, 199, 123, 0.12);
      color: var(--ok);
    }

    .git-badge.dirty {
      background: var(--accent-soft);
      color: var(--accent);
    }

    /* Main workspace */
    .main {
      display: flex;
      flex-direction: column;
      min-width: 0;
      min-height: 0;
    }

    .topbar {
      padding: 10px 16px;
      border-bottom: 1px solid var(--line);
      background: var(--panel);
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      flex-wrap: wrap;
    }

    .file-info {
      display: flex;
      align-items: center;
      gap: 8px;
      min-width: 0;
    }

    .file-route {
      font-family: var(--mono);
      font-size: 12px;
      color: var(--ink);
      font-weight: 500;
    }

    .file-path {
      font-family: var(--mono);
      font-size: 11px;
      color: var(--soft);
    }

    .unsaved-dot {
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: var(--accent);
      display: none;
    }

    .unsaved-dot.show { display: inline-block; }

    .top-controls {
      display: flex;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
    }

    .seg {
      display: inline-flex;
      background: var(--bg);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 2px;
      gap: 2px;
    }

    .seg button {
      border: 0;
      background: transparent;
      color: var(--muted);
      font-family: var(--sans);
      font-size: 12px;
      font-weight: 500;
      padding: 4px 10px;
      border-radius: 6px;
      cursor: pointer;
    }

    .seg button.active {
      background: var(--raised);
      color: var(--ink);
    }

    .btn {
      border: 1px solid var(--line-strong);
      background: var(--raised);
      color: var(--ink);
      font-family: var(--sans);
      font-size: 12px;
      font-weight: 500;
      padding: 5px 11px;
      border-radius: 7px;
      cursor: pointer;
      text-decoration: none;
      display: inline-flex;
      align-items: center;
      gap: 6px;
      transition: border-color 0.14s ease, background 0.14s ease;
    }

    .btn:hover { border-color: var(--muted); }
    .btn:disabled { opacity: 0.45; cursor: not-allowed; }

    .btn-primary {
      background: var(--ink);
      color: var(--bg);
      border-color: transparent;
    }

    .btn-primary:hover { background: #ffffff; }

    .btn-accent {
      background: var(--accent);
      color: #ffffff;
      border-color: transparent;
      width: 100%;
      justify-content: center;
      padding: 7px 12px;
    }

    .btn-accent:hover { opacity: 0.92; }

    .btn-danger {
      color: var(--danger);
      border-color: rgba(235, 87, 87, 0.3);
      background: transparent;
    }

    /* Meta bar */
    .meta-drawer {
      display: none;
      padding: 12px 16px;
      border-bottom: 1px solid var(--line);
      background: #13151b;
      gap: 10px;
      grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
    }

    .meta-drawer.open { display: grid; }

    .field {
      display: flex;
      flex-direction: column;
      gap: 4px;
    }

    .field label {
      font-family: var(--mono);
      font-size: 10px;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      color: var(--soft);
    }

    .field input {
      background: var(--bg);
      border: 1px solid var(--line-strong);
      color: var(--ink);
      font-family: var(--sans);
      font-size: 12.5px;
      padding: 6px 9px;
      border-radius: 6px;
      outline: none;
    }

    .field input:focus { border-color: var(--accent); }

    /* Visual Toolbar */
    .toolbar {
      padding: 8px 16px;
      border-bottom: 1px solid var(--line);
      background: var(--bg);
      display: flex;
      align-items: center;
      gap: 5px;
      flex-wrap: wrap;
    }

    .toolbar.hidden { display: none; }

    .tb-btn {
      border: 1px solid var(--line);
      background: var(--panel);
      color: var(--ink);
      font-family: var(--mono);
      font-size: 11px;
      padding: 4px 8px;
      border-radius: 6px;
      cursor: pointer;
    }

    .tb-btn:hover { border-color: var(--line-strong); background: var(--raised); }

    .tb-sep {
      width: 1px;
      height: 18px;
      background: var(--line);
      margin: 0 3px;
    }

    .tb-hint {
      margin-left: auto;
      font-family: var(--mono);
      font-size: 10.5px;
      color: var(--soft);
    }

    /* Inline Link Bar */
    .link-bar {
      display: none;
      padding: 8px 16px;
      border-bottom: 1px solid var(--line);
      background: #171922;
      align-items: center;
      gap: 8px;
    }

    .link-bar.open { display: flex; }

    .link-bar input {
      flex: 1;
      max-width: 360px;
      background: var(--bg);
      border: 1px solid var(--line-strong);
      color: var(--ink);
      font-family: var(--mono);
      font-size: 12px;
      padding: 5px 9px;
      border-radius: 6px;
    }

    /* Workspace split */
    .workspace {
      flex: 1;
      min-height: 0;
      display: grid;
      grid-template-columns: 1fr;
      overflow: hidden;
    }

    .workspace.split {
      grid-template-columns: 1fr 1fr;
    }

    .visual-pane {
      overflow-y: auto;
      padding: 24px;
      background: #121318;
      display: flex;
      justify-content: center;
      align-items: flex-start;
    }

    .visual-pane.hidden { display: none; }

    /* Authentic Pure-HTML Document Canvas */
    .html-canvas {
      width: 100%;
      max-width: 780px;
      min-height: 460px;
      padding: 28px 34px;
      border-radius: 10px;
      border: 1px solid var(--line-strong);
      background: #ffffff;
      color: #000000;
      font-family: Times, "Times New Roman", Georgia, serif;
      font-size: 16px;
      line-height: 1.45;
      outline: none;
      box-shadow: 0 18px 48px rgba(0, 0, 0, 0.35);
    }

    .html-canvas[data-theme="dark"] {
      background: #121212;
      color: #e8e8e8;
    }

    .html-canvas[data-theme="dark"] a { color: #8ab4f8; }
    .html-canvas[data-theme="light"] a { color: #0000ee; }

    .html-canvas pre, .html-canvas code, .html-canvas kbd {
      font-family: ui-monospace, Menlo, Consolas, monospace;
      font-size: 0.9em;
    }

    .html-canvas pre {
      overflow-x: auto;
      white-space: pre-wrap;
    }

    .html-canvas table {
      border-collapse: collapse;
      margin: 12px 0;
    }

    .html-canvas th, .html-canvas td {
      border: 1px solid currentColor;
      padding: 5px 8px;
    }

    /* Protected dynamic template token slot */
    .ev-token-slot {
      display: block;
      position: relative;
      border: 1px dashed rgba(229, 99, 56, 0.65);
      border-radius: 6px;
      padding: 8px 10px;
      margin: 10px 0;
      background: rgba(229, 99, 56, 0.06);
      user-select: none;
    }

    .ev-token-slot::before {
      content: attr(data-token-label);
      display: inline-block;
      font-family: var(--mono);
      font-size: 10px;
      color: var(--accent);
      margin-bottom: 4px;
    }

    .ev-token-inline {
      display: inline-block;
      border: 1px dashed rgba(229, 99, 56, 0.65);
      border-radius: 4px;
      padding: 0 5px;
      background: rgba(229, 99, 56, 0.08);
      font-family: var(--mono);
      font-size: 0.85em;
      user-select: none;
    }

    /* Source Pane */
    .source-pane {
      display: flex;
      flex-direction: column;
      min-height: 0;
      border-left: 1px solid var(--line);
      background: #0b0c10;
    }

    .source-pane.hidden { display: none; }

    .source-head {
      padding: 7px 14px;
      border-bottom: 1px solid var(--line);
      font-family: var(--mono);
      font-size: 10.5px;
      color: var(--soft);
      display: flex;
      justify-content: space-between;
    }

    .source-editor {
      flex: 1;
      width: 100%;
      border: 0;
      resize: none;
      background: transparent;
      color: #dce2f2;
      font-family: var(--mono);
      font-size: 12.5px;
      line-height: 1.55;
      padding: 16px;
      outline: none;
      tab-size: 2;
    }

    /* Toast */
    .toast {
      position: fixed;
      right: 18px;
      bottom: 18px;
      background: var(--raised);
      border: 1px solid var(--line-strong);
      color: var(--ink);
      padding: 9px 14px;
      border-radius: 9px;
      font-size: 12.5px;
      box-shadow: 0 12px 32px rgba(0, 0, 0, 0.45);
      opacity: 0;
      transform: translateY(8px);
      pointer-events: none;
      transition: all 0.18s ease;
      z-index: 50;
    }

    .toast.show { opacity: 1; transform: translateY(0); }

    /* Modals */
    .backdrop {
      position: fixed;
      inset: 0;
      background: rgba(0, 0, 0, 0.62);
      display: none;
      align-items: center;
      justify-content: center;
      padding: 20px;
      z-index: 40;
    }

    .backdrop.open { display: flex; }

    .modal {
      width: min(640px, 100%);
      max-height: 85vh;
      background: var(--panel);
      border: 1px solid var(--line-strong);
      border-radius: 14px;
      display: flex;
      flex-direction: column;
      overflow: hidden;
      box-shadow: 0 24px 64px rgba(0, 0, 0, 0.6);
    }

    .modal-head {
      padding: 14px 18px;
      border-bottom: 1px solid var(--line);
      display: flex;
      align-items: center;
      justify-content: space-between;
      font-weight: 600;
    }

    .modal-body {
      padding: 16px 18px;
      overflow-y: auto;
      display: flex;
      flex-direction: column;
      gap: 12px;
    }

    .modal-foot {
      padding: 12px 18px;
      border-top: 1px solid var(--line);
      display: flex;
      justify-content: flex-end;
      gap: 8px;
    }

    .diff-box {
      background: #0a0b0e;
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 12px;
      font-family: var(--mono);
      font-size: 11px;
      line-height: 1.5;
      max-height: 280px;
      overflow: auto;
      white-space: pre;
      color: #c7cee0;
      margin: 0;
    }

    @media (max-width: 820px) {
      .app { grid-template-columns: 1fr; }
      .sidebar { display: none; }
    }
  </style>
</head>
<body>
  <div class="app">
    <aside class="sidebar">
      <div class="side-head">
        <div class="brand"><span class="brand-dot"></span>Eastern Vikings</div>
        <span style="font-family:var(--mono);font-size:10px;color:var(--soft)">HTML</span>
      </div>

      <div class="side-scroll">
        <div>
          <div class="group-head"><span>Site Pages</span></div>
          <ul class="nav-list" id="list-site"></ul>
        </div>
        <div>
          <div class="group-head">
            <span>Custom Pages</span>
            <button class="mini-add" type="button" id="btn-new-page">+ Page</button>
          </div>
          <ul class="nav-list" id="list-custom"></ul>
        </div>
        <div>
          <div class="group-head">
            <span>Fogg Posts</span>
            <button class="mini-add" type="button" id="btn-new-post">+ Post</button>
          </div>
          <ul class="nav-list" id="list-posts"></ul>
        </div>
      </div>

      <div class="side-foot">
        <div class="git-pill">
          <span id="git-branch">master</span>
          <span class="git-badge" id="git-badge">clean</span>
        </div>
        <button class="btn btn-accent" type="button" id="btn-publish">Publish to prod…</button>
      </div>
    </aside>

    <section class="main">
      <div class="topbar">
        <div class="file-info">
          <span class="unsaved-dot" id="unsaved-dot" title="Unsaved changes"></span>
          <span class="file-route" id="active-route">/</span>
          <span class="file-path" id="active-path">templates/home.html</span>
        </div>

        <div class="top-controls">
          <div class="seg" role="tablist" aria-label="Editor mode">
            <button type="button" class="active" data-mode="visual">Visual</button>
            <button type="button" data-mode="split">Split</button>
            <button type="button" data-mode="source">HTML</button>
          </div>

          <button class="btn" type="button" id="btn-meta">Meta</button>
          <button class="btn" type="button" id="btn-theme">Light</button>
          <a class="btn" id="btn-preview" href="/preview/" target="_blank" rel="noopener">Preview ↗</a>
          <button class="btn btn-danger" type="button" id="btn-delete" style="display:none">Delete</button>
          <button class="btn btn-primary" type="button" id="btn-save">Save ⌘S</button>
        </div>
      </div>

      <div class="meta-drawer" id="meta-drawer"></div>

      <div class="toolbar" id="toolbar">
        <button class="tb-btn" type="button" data-block="p" title="Paragraph">P</button>
        <button class="tb-btn" type="button" data-block="h1" title="Heading 1">H1</button>
        <button class="tb-btn" type="button" data-block="h2" title="Heading 2">H2</button>
        <button class="tb-btn" type="button" data-block="h3" title="Heading 3">H3</button>
        <span class="tb-sep"></span>
        <button class="tb-btn" type="button" data-cmd="bold" title="Bold (⌘B)"><b>B</b></button>
        <button class="tb-btn" type="button" data-cmd="italic" title="Italic (⌘I)"><i>I</i></button>
        <button class="tb-btn" type="button" data-wrap="code" title="Inline code">&lt;code&gt;</button>
        <button class="tb-btn" type="button" data-wrap="kbd" title="Keycap">&lt;kbd&gt;</button>
        <button class="tb-btn" type="button" id="btn-link" title="Link (⌘K)">Link</button>
        <span class="tb-sep"></span>
        <button class="tb-btn" type="button" data-cmd="insertUnorderedList" title="Bullet list">&bull; List</button>
        <button class="tb-btn" type="button" data-insert="pre" title="Code block">&lt;pre&gt;</button>
        <button class="tb-btn" type="button" data-insert="hr" title="Horizontal rule">&lt;hr&gt;</button>
        <button class="tb-btn" type="button" data-insert="details" title="Collapsible section">&lt;details&gt;</button>
        <span class="tb-sep"></span>
        <button class="tb-btn" type="button" data-cmd="undo" title="Undo">Undo</button>
        <button class="tb-btn" type="button" data-cmd="redo" title="Redo">Redo</button>
        <span class="tb-hint">Click anywhere on the page to edit</span>
      </div>

      <div class="link-bar" id="link-bar">
        <span style="font-family:var(--mono);font-size:11px;color:var(--muted)">URL</span>
        <input type="text" id="link-url" placeholder="https://... or /fogg/">
        <button class="btn btn-primary" type="button" id="link-apply">Apply</button>
        <button class="btn" type="button" id="link-remove">Unlink</button>
        <button class="btn" type="button" id="link-cancel">Cancel</button>
      </div>

      <div class="workspace" id="workspace">
        <div class="visual-pane" id="visual-pane">
          <div class="html-canvas" id="canvas" contenteditable="true" spellcheck="true" data-theme="light"></div>
        </div>
        <div class="source-pane hidden" id="source-pane">
          <div class="source-head">
            <span id="source-label">HTML Source</span>
            <span>Pure semantic HTML — zero CSS</span>
          </div>
          <textarea class="source-editor" id="source-editor" spellcheck="false"></textarea>
        </div>
      </div>
    </section>
  </div>

  <!-- New Page / Post Modal -->
  <div class="backdrop" id="modal-new">
    <div class="modal" style="max-width:460px">
      <div class="modal-head">
        <span id="new-modal-title">New Page</span>
        <button class="btn" type="button" data-close="modal-new">✕</button>
      </div>
      <div class="modal-body">
        <div class="field">
          <label for="new-title">Title</label>
          <input id="new-title" placeholder="About">
        </div>
        <div class="field">
          <label for="new-slug">URL Slug (optional)</label>
          <input id="new-slug" placeholder="about">
        </div>
        <div class="field" id="new-version-wrap" style="display:none">
          <label for="new-version">Version (optional)</label>
          <input id="new-version" placeholder="v1.2.0">
        </div>
        <div class="field" id="new-summary-wrap" style="display:none">
          <label for="new-summary">Summary</label>
          <input id="new-summary" placeholder="One-sentence summary">
        </div>
      </div>
      <div class="modal-foot">
        <button class="btn" type="button" data-close="modal-new">Cancel</button>
        <button class="btn btn-primary" type="button" id="new-confirm">Create</button>
      </div>
    </div>
  </div>

  <!-- Publish Modal -->
  <div class="backdrop" id="modal-publish">
    <div class="modal">
      <div class="modal-head">
        <span>Publish to easternvikings.tech</span>
        <button class="btn" type="button" data-close="modal-publish">✕</button>
      </div>
      <div class="modal-body">
        <div id="pub-files" style="font-family:var(--mono);font-size:11.5px;color:var(--muted)"></div>
        <pre class="diff-box" id="pub-diff"></pre>
        <div class="field">
          <label for="pub-msg">Commit message</label>
          <input id="pub-msg" placeholder="Update easternvikings.tech">
        </div>
      </div>
      <div class="modal-foot">
        <button class="btn" type="button" data-close="modal-publish">Cancel</button>
        <button class="btn btn-accent" style="width:auto" type="button" id="pub-confirm">Commit &amp; Push to Prod</button>
      </div>
    </div>
  </div>

  <div class="toast" id="toast"></div>

  <script>
    const CSRF_TOKEN = __CSRF_TOKEN__;
    let state = {
      items: null,
      active: null,
      mode: 'visual',
      dirty: false,
      canvasTheme: 'light',
      newKind: 'page',
      savedRange: null,
    };

    const $ = (id) => document.getElementById(id);

    function toast(msg) {
      const el = $('toast');
      el.textContent = msg;
      el.classList.add('show');
      clearTimeout(toast._t);
      toast._t = setTimeout(() => el.classList.remove('show'), 2600);
    }

    async function api(url, opts = {}) {
      const headers = { 'X-Editor-Token': CSRF_TOKEN, ...(opts.headers || {}) };
      if (opts.body && typeof opts.body !== 'string') {
        headers['Content-Type'] = 'application/json';
        opts.body = JSON.stringify(opts.body);
      }
      const res = await fetch(url, { ...opts, headers });
      const data = await res.json();
      if (!res.ok || data.error) throw new Error(data.error || res.statusText);
      return data;
    }

    function setDirty(val) {
      state.dirty = val;
      $('unsaved-dot').classList.toggle('show', val);
    }

    function updateGitUI(git) {
      if (!git) return;
      $('git-branch').textContent = git.branch || 'master';
      const badge = $('git-badge');
      if (git.dirty) {
        badge.textContent = `${git.files.length} changed`;
        badge.classList.add('dirty');
      } else {
        badge.textContent = 'clean';
        badge.classList.remove('dirty');
      }
    }

    function renderSidebar() {
      const renderGroup = (ulId, list) => {
        const ul = $(ulId);
        ul.innerHTML = '';
        if (!list.length) {
          const li = document.createElement('li');
          li.style.cssText = 'padding:4px 8px;color:var(--soft);font-size:11.5px';
          li.textContent = 'None yet';
          ul.appendChild(li);
          return;
        }
        list.forEach((entry) => {
          const li = document.createElement('li');
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'nav-item' + (state.active && state.active.path === entry.path ? ' active' : '');
          btn.innerHTML = `<span class="nav-item-title"></span><span class="nav-item-sub"></span>`;
          btn.querySelector('.nav-item-title').textContent = entry.label;
          btn.querySelector('.nav-item-sub').textContent = entry.date ? `${entry.date} · ${entry.version || entry.format}` : entry.route;
          btn.addEventListener('click', () => openItem(entry.path));
          li.appendChild(btn);
          ul.appendChild(li);
        });
      };
      renderGroup('list-site', state.items.site_pages);
      renderGroup('list-custom', state.items.custom_pages);
      renderGroup('list-posts', state.items.posts);
    }

    // Wrap {{tokens}} into protected visual slots so editing never corrupts dynamic template tags
    const BLOCK_TOKENS = new Set(['latest_post', 'earlier_posts', 'posts_list', 'body', 'post_nav']);

    function hydrateTokensForCanvas(bodyHtml, tokens) {
      if (!tokens || !Object.keys(tokens).length) return bodyHtml;
      return bodyHtml.replace(/\{\{([a-z_]+)\}\}/g, (full, name) => {
        const preview = tokens[name] !== undefined ? tokens[name] : full;
        if (BLOCK_TOKENS.has(name)) {
          return `<div class="ev-token-slot" contenteditable="false" data-ev-token="${name}" data-token-label="dynamic: {{${name}}}">${preview || '<em>(empty)</em>'}</div>`;
        }
        return `<span class="ev-token-inline" contenteditable="false" data-ev-token="${name}">${preview}</span>`;
      });
    }

    function cleanSerializeCanvas() {
      const clone = $('canvas').cloneNode(true);
      // Restore protected dynamic tokens first
      clone.querySelectorAll('[data-ev-token]').forEach((el) => {
        const token = el.getAttribute('data-ev-token');
        el.replaceWith(document.createTextNode(`{{${token}}}`));
      });
      // Strip accidental browser-injected styling so output stays 100% pure HTML
      clone.querySelectorAll('*').forEach((el) => {
        el.removeAttribute('style');
        el.removeAttribute('class');
        if (el.tagName === 'B') replaceTag(el, 'strong');
        else if (el.tagName === 'I') replaceTag(el, 'em');
        else if (el.tagName === 'SPAN' && el.attributes.length === 0) {
          el.replaceWith(...el.childNodes);
        }
      });
      return formatHtml(clone.innerHTML);
    }

    function replaceTag(el, newTag) {
      const replacement = document.createElement(newTag);
      while (el.firstChild) replacement.appendChild(el.firstChild);
      el.replaceWith(replacement);
    }

    function formatHtml(raw) {
      return raw
        .replace(/>\s+</g, '>\n<')
        .replace(/<\/(p|h1|h2|h3|h4|ul|ol|dl|pre|hr|header|main|section|article|footer|nav|details|blockquote|table)>/gi, '</$1>\n')
        .replace(/<hr\s*\/?>/gi, '\n<hr>\n')
        .replace(/\n{3,}/g, '\n\n')
        .trim();
    }

    function renderMetaDrawer(item) {
      const drawer = $('meta-drawer');
      drawer.innerHTML = '';
      const fields = item.kind === 'post'
        ? [
            ['title', 'Title'],
            ['date', 'Date (YYYY-MM-DD)'],
            ['tag', 'Tag'],
            ['version', 'Version'],
            ['summary', 'Summary'],
          ]
        : [
            ['title', 'Page <title>'],
            ['description', 'Meta description'],
          ];
      fields.forEach(([key, label]) => {
        const div = document.createElement('div');
        div.className = 'field';
        div.innerHTML = `<label></label><input type="text">`;
        div.querySelector('label').textContent = label;
        const input = div.querySelector('input');
        input.value = (item.meta && item.meta[key]) || '';
        input.dataset.metaKey = key;
        input.addEventListener('input', () => {
          item.meta[key] = input.value;
          setDirty(true);
        });
        drawer.appendChild(div);
      });
    }

    async function openItem(path, skipConfirm = false) {
      if (!skipConfirm && state.dirty && !confirm('Discard unsaved changes?')) return;
      try {
        const item = await api(`/api/item?path=${encodeURIComponent(path)}`);
        state.active = item;
        $('active-route').textContent = item.route;
        $('active-path').textContent = item.path;
        $('btn-preview').href = '/preview' + (item.route === '/fogg/posts/' ? '/fogg/' : item.route);
        $('btn-delete').style.display = item.deletable ? 'inline-flex' : 'none';
        $('source-label').textContent = item.kind === 'post' && item.format === 'md' ? 'Markdown + Frontmatter' : 'HTML Source';

        $('canvas').innerHTML = hydrateTokensForCanvas(item.body_html, item.tokens);
        $('source-editor').value = state.mode === 'split' ? cleanSerializeCanvas() : item.source;
        renderMetaDrawer(item);
        setDirty(false);
        renderSidebar();
      } catch (err) {
        toast('Load failed: ' + err.message);
      }
    }

    function setMode(mode) {
      const prev = state.mode;
      state.mode = mode;
      document.querySelectorAll('[data-mode]').forEach((b) => b.classList.toggle('active', b.dataset.mode === mode));
      $('toolbar').classList.toggle('hidden', mode === 'source');
      $('visual-pane').classList.toggle('hidden', mode === 'source');
      $('source-pane').classList.toggle('hidden', mode === 'visual');
      $('workspace').classList.toggle('split', mode === 'split');

      if (!state.active) return;
      if (mode === 'split') {
        $('source-label').textContent = 'Body HTML (live sync)';
        $('source-editor').value = cleanSerializeCanvas();
      } else if (mode === 'source') {
        $('source-label').textContent = state.active.kind === 'post' && state.active.format === 'md'
          ? 'Full File Source (Markdown)'
          : 'Full Document HTML';
        if (prev !== 'source' && state.dirty && state.active.kind === 'page') {
          // Reflect visual body edits in full source view
          const bodyHtml = cleanSerializeCanvas();
          $('source-editor').value = state.active.source.replace(
            /(<body\b[^>]*>)[\s\S]*?(<\/body>)/i,
            `$1\n${bodyHtml}\n$2`
          );
        } else {
          $('source-editor').value = state.active.source;
        }
      } else if (mode === 'visual' && prev === 'split') {
        $('canvas').innerHTML = hydrateTokensForCanvas($('source-editor').value, state.active.tokens);
      }
    }

    async function saveCurrent() {
      if (!state.active) return;
      const btn = $('btn-save');
      btn.disabled = true;
      try {
        const payload = {
          path: state.active.path,
          mode: state.mode === 'source' ? 'source' : 'visual',
          meta: state.active.meta,
          body_html: state.mode === 'split' ? $('source-editor').value : cleanSerializeCanvas(),
          source: $('source-editor').value,
        };
        const res = await api('/api/save', { method: 'POST', body: payload });
        state.active = res.item;
        if (state.mode === 'source') {
          $('canvas').innerHTML = hydrateTokensForCanvas(res.item.body_html, res.item.tokens);
        }
        setDirty(false);
        updateGitUI(res.git);
        toast('Saved & rebuilt dist/');
      } catch (err) {
        toast('Save error: ' + err.message);
      } finally {
        btn.disabled = false;
      }
    }

    // Visual formatting helpers
    function wrapSelection(tagName) {
      const sel = window.getSelection();
      if (!sel || sel.rangeCount === 0) return;
      const range = sel.getRangeAt(0);
      if (!$('canvas').contains(range.commonAncestorContainer)) return;
      const el = document.createElement(tagName);
      if (range.collapsed) {
        el.textContent = tagName === 'kbd' ? 'Key' : 'code';
        range.insertNode(el);
      } else {
        el.textContent = range.toString();
        range.deleteContents();
        range.insertNode(el);
      }
      onCanvasInput();
    }

    function insertBlock(kind) {
      $('canvas').focus();
      const map = {
        pre: '<pre><code>command here</code></pre><p></p>',
        hr: '<hr><p></p>',
        details: '<details open><summary>Summary</summary><p>Details here.</p></details><p></p>',
      };
      document.execCommand('insertHTML', false, map[kind] || '');
      onCanvasInput();
    }

    function onCanvasInput() {
      setDirty(true);
      if (state.mode === 'split') {
        $('source-editor').value = cleanSerializeCanvas();
      }
    }

    // Paste plain text only so external CSS never leaks into pure HTML
    $('canvas').addEventListener('paste', (e) => {
      e.preventDefault();
      const text = (e.clipboardData || window.clipboardData).getData('text/plain');
      document.execCommand('insertText', false, text);
    });

    $('canvas').addEventListener('input', onCanvasInput);

    $('source-editor').addEventListener('input', () => {
      setDirty(true);
      if (state.mode === 'split' && state.active) {
        $('canvas').innerHTML = hydrateTokensForCanvas($('source-editor').value, state.active.tokens);
      }
    });

    // Toolbar actions
    document.querySelectorAll('[data-mode]').forEach((b) =>
      b.addEventListener('click', () => setMode(b.dataset.mode))
    );
    document.querySelectorAll('[data-block]').forEach((b) =>
      b.addEventListener('click', () => {
        $('canvas').focus();
        document.execCommand('formatBlock', false, b.dataset.block);
        onCanvasInput();
      })
    );
    document.querySelectorAll('[data-cmd]').forEach((b) =>
      b.addEventListener('click', () => {
        $('canvas').focus();
        document.execCommand(b.dataset.cmd, false);
        onCanvasInput();
      })
    );
    document.querySelectorAll('[data-wrap]').forEach((b) =>
      b.addEventListener('click', () => wrapSelection(b.dataset.wrap))
    );
    document.querySelectorAll('[data-insert]').forEach((b) =>
      b.addEventListener('click', () => insertBlock(b.dataset.insert))
    );

    // Inline link popover
    $('btn-link').addEventListener('click', () => {
      const sel = window.getSelection();
      if (sel && sel.rangeCount > 0) state.savedRange = sel.getRangeAt(0).cloneRange();
      $('link-bar').classList.add('open');
      $('link-url').focus();
    });
    $('link-apply').addEventListener('click', () => {
      const url = $('link-url').value.trim();
      if (url && state.savedRange) {
        const sel = window.getSelection();
        sel.removeAllRanges();
        sel.addRange(state.savedRange);
        document.execCommand('createLink', false, url);
        onCanvasInput();
      }
      $('link-url').value = '';
      $('link-bar').classList.remove('open');
    });
    $('link-remove').addEventListener('click', () => {
      if (state.savedRange) {
        const sel = window.getSelection();
        sel.removeAllRanges();
        sel.addRange(state.savedRange);
        document.execCommand('unlink', false);
        onCanvasInput();
      }
      $('link-bar').classList.remove('open');
    });
    $('link-cancel').addEventListener('click', () => $('link-bar').classList.remove('open'));

    $('btn-meta').addEventListener('click', () => $('meta-drawer').classList.toggle('open'));

    $('btn-theme').addEventListener('click', () => {
      state.canvasTheme = state.canvasTheme === 'light' ? 'dark' : 'light';
      $('canvas').setAttribute('data-theme', state.canvasTheme);
      $('btn-theme').textContent = state.canvasTheme === 'light' ? 'Light' : 'Dark';
    });

    $('btn-save').addEventListener('click', saveCurrent);

    $('btn-delete').addEventListener('click', async () => {
      if (!state.active || !state.active.deletable) return;
      if (!confirm(`Delete ${state.active.path}?`)) return;
      try {
        const res = await api('/api/delete', { method: 'POST', body: { path: state.active.path } });
        state.items = res.items;
        updateGitUI(res.git);
        toast('Deleted');
        await openItem('templates/home.html', true);
      } catch (err) {
        toast('Delete failed: ' + err.message);
      }
    });

    // Modals
    document.querySelectorAll('[data-close]').forEach((b) =>
      b.addEventListener('click', () => $(b.dataset.close).classList.remove('open'))
    );

    function openNewModal(kind) {
      state.newKind = kind;
      $('new-modal-title').textContent = kind === 'post' ? 'New Fogg Changelog Post' : 'New Pure-HTML Page';
      $('new-title').value = '';
      $('new-slug').value = '';
      $('new-version').value = '';
      $('new-summary').value = '';
      $('new-version-wrap').style.display = kind === 'post' ? 'flex' : 'none';
      $('new-summary-wrap').style.display = kind === 'post' ? 'flex' : 'none';
      $('modal-new').classList.add('open');
      $('new-title').focus();
    }

    $('btn-new-page').addEventListener('click', () => openNewModal('page'));
    $('btn-new-post').addEventListener('click', () => openNewModal('post'));

    $('new-confirm').addEventListener('click', async () => {
      try {
        const res = await api('/api/create', {
          method: 'POST',
          body: {
            kind: state.newKind,
            title: $('new-title').value,
            slug: $('new-slug').value,
            version: $('new-version').value,
            summary: $('new-summary').value,
            format: 'html',
          },
        });
        state.items = res.items;
        updateGitUI(res.git);
        $('modal-new').classList.remove('open');
        await openItem(res.item.path, true);
        toast('Created & built');
      } catch (err) {
        toast('Create failed: ' + err.message);
      }
    });

    $('btn-publish').addEventListener('click', async () => {
      if (state.dirty) await saveCurrent();
      try {
        const git = await api('/api/git/status');
        updateGitUI(git);
        $('pub-files').textContent = git.dirty
          ? `${git.files.length} changed file(s) on ${git.branch}: ${git.files.join(', ')}`
          : `Working tree clean on ${git.branch}.`;
        $('pub-diff').textContent = git.diff || '(no diff)';
        $('pub-msg').value = 'Update easternvikings.tech';
        $('pub-confirm').disabled = !git.dirty;
        $('modal-publish').classList.add('open');
      } catch (err) {
        toast('Git status error: ' + err.message);
      }
    });

    $('pub-confirm').addEventListener('click', async () => {
      const btn = $('pub-confirm');
      btn.disabled = true;
      btn.textContent = 'Pushing…';
      try {
        const res = await api('/api/git/publish', {
          method: 'POST',
          body: { message: $('pub-msg').value },
        });
        updateGitUI(res.git);
        $('modal-publish').classList.remove('open');
        toast(res.message || 'Published!');
      } catch (err) {
        toast('Publish failed: ' + err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = 'Commit & Push to Prod';
      }
    });

    // Keyboard shortcuts
    window.addEventListener('keydown', (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's') {
        e.preventDefault();
        saveCurrent();
      } else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k' && state.mode !== 'source') {
        e.preventDefault();
        $('btn-link').click();
      } else if (e.key === 'Escape') {
        $('modal-new').classList.remove('open');
        $('modal-publish').classList.remove('open');
        $('link-bar').classList.remove('open');
      }
    });

    // Boot
    (async function init() {
      try {
        const [items, git] = await Promise.all([api('/api/items'), api('/api/git/status')]);
        state.items = items;
        updateGitUI(git);
        renderSidebar();
        await openItem('templates/home.html', true);
      } catch (err) {
        toast('Init failed: ' + err.message);
      }
    })();
  </script>
</body>
</html>
"""


def make_handler(csrf_token: str) -> type[BaseHTTPRequestHandler]:
    rendered_ui = EDITOR_HTML.replace("__CSRF_TOKEN__", json.dumps(csrf_token)).encode("utf-8")

    class EditorHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:
            return

        def _send_json(self, status: int, data: dict[str, object]) -> None:
            raw = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _check_csrf(self) -> bool:
            if self.headers.get("X-Editor-Token") != csrf_token:
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Invalid session token"})
                return False
            return True

        def _read_json(self) -> dict[str, object]:
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def _serve_preview(self, subpath: str) -> None:
            clean = urllib.parse.unquote(subpath).lstrip("/")
            candidate = (DIST_DIR / clean).resolve()
            try:
                candidate.relative_to(DIST_DIR.resolve())
            except ValueError:
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            if candidate.is_dir():
                candidate = candidate / "index.html"
            if not candidate.exists():
                not_found = DIST_DIR / "404.html"
                if not_found.exists():
                    data = not_found.read_bytes()
                    self.send_response(HTTPStatus.NOT_FOUND)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            mime, _ = mimetypes.guess_type(str(candidate))
            data = candidate.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            if path == "/" or path == "/index.html":
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(rendered_ui)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(rendered_ui)
                return

            if path == "/preview" or path.startswith("/preview/"):
                sub = path[len("/preview"):] or "/"
                self._serve_preview(sub)
                return

            if path.startswith("/api/"):
                if not self._check_csrf():
                    return
                try:
                    if path == "/api/items":
                        self._send_json(HTTPStatus.OK, list_all_items())
                    elif path == "/api/item":
                        qs = urllib.parse.parse_qs(parsed.query)
                        rel = (qs.get("path") or [""])[0]
                        self._send_json(HTTPStatus.OK, load_item(rel))
                    elif path == "/api/git/status":
                        self._send_json(HTTPStatus.OK, get_git_status())
                    else:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown endpoint"})
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            # Serve built static routes (/fogg/, /about/, /assets/, /favicon.svg) for preview links
            self._serve_preview(path)

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if not path.startswith("/api/") or not self._check_csrf():
                return
            try:
                payload = self._read_json()
                if path == "/api/save":
                    self._send_json(HTTPStatus.OK, save_item(payload))
                elif path == "/api/create":
                    self._send_json(HTTPStatus.OK, create_item(payload))
                elif path == "/api/delete":
                    self._send_json(HTTPStatus.OK, delete_item(str(payload.get("path") or "")))
                elif path == "/api/git/publish":
                    res = publish_to_prod(str(payload.get("message") or ""))
                    status = HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST
                    self._send_json(status, res)
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown endpoint"})
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    return EditorHandler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Local HTML UI editor for easternvikings.tech.")
    parser.add_argument("--port", type=int, default=4174, help="Local port (default: 4174)")
    parser.add_argument("--no-open", action="store_true", help="Do not auto-open browser")
    args = parser.parse_args(argv)

    site_build.build()
    token = secrets.token_hex(24)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(token))
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Eastern Vikings HTML Editor running at {url}")
    print("Press Ctrl+C to stop.")
    if not args.no_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

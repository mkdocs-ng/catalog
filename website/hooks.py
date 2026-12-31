"""Keep the generated detail pages out of the sidebar, and give pages search metadata.

generate.py writes one page per project under plugins/, and use-case, comparison
and report pages under best/, compare/ and reports/. They are reached from the
category tables, the index pages (best.md, reports.md) and search, so the sidebar
lists only the handful of overview pages. Without this, every page would carry a
nav of ~600 links.

Pages whose front matter has ``store: <path>`` show ``store/<path>`` (written by
storefront.py) in place of their rendered Markdown. The Markdown stays plain for
llms.txt, "Copy as Markdown" and text readers; the store HTML is the card grid,
filters and app-style project page that readers see.

Front matter can also carry ``seo_title`` (the browser and search result title,
when it should say more than the page's heading) and ``schema`` (JSON-LD that
describes the page's subject, added next to the theme's own).
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path

from mkdocs.structure.nav import Navigation, Section
from mkdocs.structure.pages import Page

HIDDEN = ("plugins/", "best/", "compare/", "reports/")
# Top-level order of the overview pages; anything else follows. ng-tested.md is
# linked from compatibility.md and old links, but kept out of the nav. health.md is
# linked from every project page and the footer: a seventh entry doesn't fit the header.
ORDER = ["index.md", "all.md", "best.md", "most-used.md", "rising.md", "compatibility.md", "reports.md"]
UNLISTED = {"ng-tested.md", "compare.md", "health.md"}


def _key(item) -> int:
    uri = item.file.src_uri if isinstance(item, Page) else ""
    return ORDER.index(uri) if uri in ORDER else len(ORDER)


def _visible(items: list) -> list:
    out = []
    for item in items:
        if isinstance(item, Section):
            item.children = _visible(item.children)
            if item.children:
                out.append(item)
        elif isinstance(item, Page) and (item.file.src_uri.startswith(HIDDEN) or item.file.src_uri in UNLISTED):
            item.parent = None
        else:
            out.append(item)
    return out


def _pages(items: list) -> list[Page]:
    pages = []
    for item in items:
        if isinstance(item, Section):
            pages += _pages(item.children)
        elif isinstance(item, Page):
            pages.append(item)
    return pages


def on_nav(nav: Navigation, **kwargs) -> Navigation:
    hidden = [p for p in nav.pages if p.file.src_uri.startswith(HIDDEN) or p.file.src_uri in UNLISTED]
    nav.items = sorted(_visible(nav.items), key=_key)
    pages = _pages(nav.items)
    nav.pages = pages  # llms.txt then lists the project pages as pages outside the nav
    for i, page in enumerate(pages):
        page.previous_page = pages[i - 1] if i else None
        page.next_page = pages[i + 1] if i + 1 < len(pages) else None
    for page in hidden:
        page.previous_page = page.next_page = None
    return nav


STORE = Path(__file__).resolve().parent / "store"


def on_page_content(html_out: str, page: Page, config, **kwargs) -> str:
    store = page.meta.get("store")
    if not store:
        return html_out
    return (STORE / store).read_text(encoding="utf-8")


_TITLE = re.compile(r"<title>.*?</title>", re.S)


def on_post_page(output: str, page: Page, config, **kwargs) -> str:
    title = page.meta.get("seo_title")
    if title:
        name = html.escape(f"{title} · {config.site_name}")
        output = _TITLE.sub(lambda _: f"<title>{name}</title>", output, count=1)
        output = output.replace(f'content="{html.escape(page.title or "")}"', f'content="{html.escape(title)}"')
    schema = page.meta.get("schema")
    if schema:
        data = json.dumps(schema, ensure_ascii=False).replace("</", "<\\/")
        output = output.replace("</head>", f'<script type="application/ld+json">{data}</script></head>', 1)
    return output

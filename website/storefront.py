"""The catalog's browsing pages: search, filters and project cards.

generate.py writes each page twice. The Markdown in ``docs/`` stays plain text
and tables: it is what search engines' text extractors, ``llms.txt`` and the
"Copy as Markdown" button read. The HTML that readers see comes from this module
and goes to ``store/<page>.html``; ``hooks.py`` puts it in place of the rendered
Markdown for pages whose front matter has ``store:``, and the ``catalog.html``
template (``overrides/``) shows it without the article chrome of a docs page.

``static/js/catalog.js`` adds search, filters and sorting to the card grids.
Without JavaScript every card is still there and links to its project page.
"""

from __future__ import annotations

import html
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import guides
import healthscore
import usage

STORE = Path(__file__).resolve().parent / "store"
HOME_CARDS = 12  # cards the home page shows before "Show all"
HOME_CHIPS = 12  # category chips before "More"
ALL_PAGE = 60  # cards the All projects page shows before "Show more"

SORTS = [
    ("popular", "Popular"),
    ("used", "Most used"),
    ("rising", "Rising"),
    ("released", "New releases"),
    ("stars", "Most stars"),
]

ICON = {
    "search": '<path d="M7 12.5a5.5 5.5 0 1 1 0-11 5.5 5.5 0 0 1 0 11Zm4-1.5 3.5 3.5"/>',
    "download": '<path d="M8 2v8.5m0 0L4.8 7.3M8 10.5l3.2-3.2M2.5 13.5h11"/>',
    "star": '<path d="m8 1.8 1.9 3.9 4.3.6-3.1 3 .7 4.3L8 11.6l-3.8 2 .7-4.3-3.1-3 4.3-.6Z"/>',
    "chevron": '<path d="m4.5 6.2 3.5 3.5 3.5-3.5"/>',
    "arrow": '<path d="M3 8h10m-4-4 4 4-4 4"/>',
    "copy": '<rect x="5.5" y="5.5" width="8" height="8" rx="1.6"/><path d="M10.5 5.5V3.6c0-.9-.7-1.6-1.6-1.6H3.6C2.7 2 2 2.7 2 3.6v5.3c0 .9.7 1.6 1.6 1.6h1.9"/>',
    "check": '<path d="m3 8.4 3.2 3.1L13 4.7"/>',
    "x": '<path d="m4 4 8 8m0-8-8 8"/>',
    "dot": '<circle cx="8" cy="8" r="2.6"/>',
    "dash": '<circle cx="8" cy="8" r="5" stroke-dasharray="2 2"/>',
    "github": None,
    "code": '<path d="m5.5 4.5-3.5 3.5 3.5 3.5m5-7 3.5 3.5-3.5 3.5m-1.5-9-2 11"/>',
    "external": '<path d="M9.5 2.5h4v4m0-4L7.5 8.5m-1-5h-3c-.6 0-1 .4-1 1v8c0 .6.4 1 1 1h8c.6 0 1-.4 1-1v-3"/>',
    "trophy": '<path d="M5 2.5h6v3.8a3 3 0 0 1-6 0Zm0 1H2.5v.8A2.2 2.2 0 0 0 5 6.5m6-3h2.5v.8A2.2 2.2 0 0 1 11 6.5M8 9.3v2.7m-2.5 1.5h5"/>',
    "filter": '<path d="M2.5 3.5h11M4.5 8h7m-5 4.5h3"/>',
    "pulse": '<path d="M1.5 8.5h2.8l1.9-5 3.4 9.5 1.9-4.5h3"/>',
    "users": '<circle cx="6" cy="5.5" r="2.5"/><path d="M1.8 13.5c.4-2.3 2.1-3.7 4.2-3.7s3.8 1.4 4.2 3.7M10.5 3.2a2.5 2.5 0 0 1 0 4.6m1.6 2.3c1.1.6 1.9 1.8 2.1 3.4"/>',
}
GITHUB_PATH = (
    "M8 .2a8 8 0 0 0-2.5 15.6c.4 0 .5-.2.5-.4v-1.5c-2.2.5-2.7-1-2.7-1-.4-.9-.9-1.2-.9-1.2-.7-.5.1-.5.1-.5.8"
    ".1 1.2.8 1.2.8.7 1.3 1.9.9 2.3.7.1-.5.3-.9.5-1.1-1.8-.2-3.6-.9-3.6-4 0-.9.3-1.6.8-2.1-.1-.2-.4-1 .1-2.1 0 "
    "0 .7-.2 2.2.8a7.6 7.6 0 0 1 4 0c1.5-1 2.2-.8 2.2-.8.4 1.1.2 1.9.1 2.1.5.6.8 1.3.8 2.1 0 3.1-1.9 3.7-3.6 4 "
    ".3.3.6.8.6 1.5v2.2c0 .2.1.5.6.4A8 8 0 0 0 8 .2Z"
)


def icon(name: str, cls: str = "") -> str:
    c = f' class="{cls}"' if cls else ""
    if name == "github":
        return f'<svg{c} viewBox="0 0 16 16" aria-hidden="true" data-fill><path d="{GITHUB_PATH}"/></svg>'
    return f'<svg{c} viewBox="0 0 16 16" aria-hidden="true">{ICON[name]}</svg>'


e = html.escape


def owner(p: dict) -> str:
    """The repository owner's name, on GitHub or any other forge."""
    return p.get("owner") or ""


def owner_url(p: dict) -> str:
    who = owner(p)
    if not who or not p.get("source"):
        return ""
    return p["source"].split(f"/{who}/", 1)[0] + f"/{who}"


def tile_hue(name: str) -> int:
    """A steady hue per project, so letter tiles differ without being random."""
    return sum(map(ord, name)) * 47 % 360


def avatar(p: dict, size: int = 40, cls: str = "") -> str:
    """The owner's avatar on GitHub, GitLab or Codeberg; a letter tile when there is none.

    Most MkDocs plugins live under a person's account, so this is usually the
    maintainer's face: tried letter tiles for people in 2026-12, went back to faces.
    """
    klass = f"cg-av {cls}".strip()
    if p.get("forge") == "GitHub" and owner(p):
        return (
            f'<img class="{klass}" style="--s:{size}px" src="https://avatars.githubusercontent.com/{quote(owner(p))}?s={size * 2}" '
            f'alt="" width="{size}" height="{size}" loading="lazy" decoding="async">'
        )
    name = re.sub(r"(?i)^(mkdocs|markdown)[-_ ]+|[-_ ]+plugin$", "", p["name"].strip()) or p["name"].strip() or "?"
    letter = e(name[0].upper())
    # Another forge's avatar sits on the letter tile and goes away if it can't load;
    # Gravatar's generated patterns are skipped (d=404) in favour of the tile.
    picture = ""
    if p.get("avatar"):
        src = re.sub(r"([?&]d=)identicon", r"\g<1>404", p["avatar"])
        picture = (f'<img src="{e(src)}" alt="" width="{size}" height="{size}" loading="lazy" decoding="async" '
                   'referrerpolicy="no-referrer" onerror="this.remove()">')
    return (f'<span class="{klass} cg-av--letter" style="--s:{size}px;--h:{tile_hue(p["name"])}" '
            f'aria-hidden="true">{letter}{picture}</span>')


def short_category(title: str) -> str:
    return title.split(" (")[0]


def is_own(p: dict, g) -> bool:
    return guides.own(p, g)


def growth(p: dict, g) -> str:
    if is_own(p, g):
        return ""
    return g.growth_text(p)


RISING_TAG = 0.2


def rising_tag(p: dict, g) -> str:
    """A green "Rising 56%" when downloads grew a fifth or more in three months."""
    if is_own(p, g) or p["growth"] is None or p["growth"] < RISING_TAG or p["last30"] < g.RISING_MIN:
        return ""
    return (f'<span class="cg-flag cg-flag--ok cg-rising" title="Downloads in the last 30 days against '
            f'three months earlier">Rising {round(p["growth"] * 100)}%</span>')


def works(p: dict, g, count: bool = False) -> str:
    """Four squares, one per engine; with ``count``, also how many it works on ("3/4")."""
    states = p["compat"]
    tested = [s for s in states.values() if s != "none"]
    if not tested:
        return '<span class="cg-works cg-works--na" title="Not in the weekly build test">Not tested</span>'
    good = sum(g.STATE_CLASS[s] == "ok" for s in states.values())
    title = "; ".join(f"{g.ENGINES[k]['name']}: {g.STATE_TEXT[s]}" for k, s in states.items())
    dots = "".join(f'<i class="cg-dot--{g.STATE_CLASS[s]}"></i>' for s in states.values())
    tone = "ok" if good == len(states) else ("part" if good else "no")
    number = f"{good}/{len(states)}" if count else f'<span class="cg-vh">Works on {good} of {len(states)} engines</span>'
    return (
        f'<span class="cg-works cg-works--{tone}" title="{e(title)}">'
        f'<span class="cg-dots">{dots}</span>{number}</span>'
    )


def card(p: dict, categories: dict, g, prefix: str, index: int, now: datetime, rank: bool = False,
         category: bool = True) -> str:
    """One project as a card. ``data-*`` carry what catalog.js filters and sorts by."""
    who = owner(p)
    by = [e(who)] if who else []
    if category:
        by.append(e(short_category(categories[p["category"]])))
    flag = ""
    if p["health"] == "unmaintained":
        flag = '<span class="cg-flag cg-flag--warn">Unmaintained</span>'
    elif p["replacement"]:
        flag = '<span class="cg-flag cg-flag--warn">Replaced</span>'
    elif p["new"]:
        flag = '<span class="cg-flag cg-flag--new">New</span>'
    # Two numbers and a tag, no red: stars, falling downloads and each engine's
    # result are on the project page; the sort tabs still use them all.
    meta = []
    if p["downloads"] and not is_own(p, g):
        meta.append(f'<span class="cg-m cg-m--dl" title="PyPI downloads last month">{g.short_number(p["downloads"])}/mo</span>')
    meta.append(usage.card_meta(p, g))
    meta.append(rising_tag(p, g))
    place = ""
    if rank:
        place = f'<span class="cg-rank">#{p["category_rank"]}{g.rank_change(p)}</span>'
    # Words to search besides the card's own text (catalog.js adds that).
    shown = f"{p['name']} {who} {p['description']}".lower()
    search = " ".join(dict.fromkeys(w for w in [p["pypi"], p["theme"], *p["plugins"]] if w and w.lower() not in shown)).lower()
    active = int(g.is_active(p, now))
    works_on = " ".join(k for k, s in p["compat"].items() if g.STATE_CLASS[s] == "ok")
    rising = p["growth"] if p["growth"] is not None and p["last30"] >= g.RISING_MIN and not is_own(p, g) else -99
    released = int(p["release_date"].timestamp()) if p["release_date"] else 0
    return (
        f'<a class="cg-card" href="{prefix}plugins/{p["slug"]}/" data-i="{index}" data-cat="{p["category"]}" '
        f'data-type="{p["type"]}" data-works="{works_on}" data-active="{active}" data-rising="{rising:.3f}" '
        f'data-released="{released}" data-stars="{p["stars"]}" data-used="{usage.repos(p)}"' + (f' data-q="{e(search)}"' if search else "") + ">"
        f'<span class="cg-card-top">{avatar(p)}<span class="cg-id"><span class="cg-name">{e(p["name"])}</span>'
        f'<span class="cg-by">{" · ".join(by)}</span></span>{place}{flag}</span>'
        f'<span class="cg-desc">{p["description"] or "&nbsp;"}</span>'
        f'<span class="cg-meta">{"".join(meta)}{works(p, g)}</span>'
        "</a>"
    )


def chips(categories: dict, counts: dict, total: int, limit: int | None = None) -> str:
    items = [f'<button type="button" class="cg-chip" data-cat="" aria-pressed="true">All <b>{total}</b></button>']
    ordered = sorted((k for k in categories if counts.get(k)), key=lambda k: -counts[k])
    for n, key in enumerate(ordered):
        extra = ' data-more' if limit and n >= limit else ""
        items.append(
            f'<button type="button" class="cg-chip" data-cat="{key}" aria-pressed="false"{extra}>'
            f'{e(short_category(categories[key]))} <b>{counts[key]}</b></button>'
        )
    if limit and len(ordered) > limit:
        items.append(f'<button type="button" class="cg-chip cg-chip--more" data-more-toggle>More {icon("chevron")}</button>')
    return f'<div class="cg-chips" role="group" aria-label="Category">{"".join(items)}</div>'


def sort_tabs(default: str = "popular") -> str:
    tabs = "".join(
        f'<button type="button" class="cg-tab" data-sort="{key}" aria-pressed="{str(key == default).lower()}">{label}</button>'
        for key, label in SORTS
    )
    return f'<div class="cg-tabs" role="group" aria-label="Sort by">{tabs}</div>'


def selects(g, types: bool = True) -> str:
    engines = "".join(f'<option value="{k}">{v["name"]}</option>' for k, v in g.ENGINES.items())
    out = f'<label class="cg-select"><span class="cg-vh">Works on</span><select data-works><option value="">Works on any engine</option>{engines}</select>{icon("chevron")}</label>'
    if types:
        kinds = "".join(f'<option value="{k}">{v}s</option>' if k != "project" else f'<option value="{k}">Other</option>'
                        for k, v in g.TYPES.items())
        out += f'<label class="cg-select"><span class="cg-vh">Type</span><select data-type><option value="">All types</option>{kinds}</select>{icon("chevron")}</label>'
    out += '<label class="cg-check"><input type="checkbox" data-active> Active in the last year</label>'
    return out


def search_box(total: int, big: bool = False, action: str = "") -> str:
    hint = f"Search {total} plugins, e.g. pdf, blog, i18n, diagrams" if big else "Search projects"
    return (
        f'<form class="cg-search{" cg-search--big" if big else ""}" role="search" action="{action}" method="get">'
        f'{icon("search")}<input type="search" name="q" data-q placeholder="{hint}" aria-label="Search projects" autocomplete="off">'
        '<kbd class="cg-kbd" aria-hidden="true">/</kbd></form>'
    )


def grid(projects: list[dict], categories: dict, g, prefix: str, now: datetime, rank: bool = False,
         category: bool = True, cls: str = "", show: int = 0) -> str:
    """Cards after ``show`` start hidden (the home page); catalog.js takes over from there."""
    cards = "".join(
        card(p, categories, g, prefix, n, now, rank, category).replace('<a class="cg-card"', '<a class="cg-card" hidden', 1)
        if show and n >= show else card(p, categories, g, prefix, n, now, rank, category)
        for n, p in enumerate(projects)
    )
    return f'<div class="cg-grid {cls}" data-grid>{cards}</div>'


def legend(g, prefix: str) -> str:
    names = ", ".join(v["name"] for v in g.ENGINES.values())
    return (
        f'<p class="cg-legend"><span class="cg-works cg-works--ok"><span class="cg-dots"><i class="cg-dot--ok"></i>'
        f'<i class="cg-dot--ok"></i><i class="cg-dot--ok"></i><i class="cg-dot--no"></i></span></span> '
        f"The squares are {names}, in that order: green builds, red doesn't, grey isn't tested. "
        f'<a href="{prefix}compatibility/">How the test works</a></p>'
    )


def empty() -> str:
    return ('<p class="cg-empty" data-empty hidden>No project matches. Try another word, or '
            '<a href="https://github.com/mkdocs-ng/catalog/issues/new/choose">suggest a project</a>.</p>')


# Pages --------------------------------------------------------------------------


def home(projects: list[dict], categories: dict, g, data_date: str, now: datetime, rising: list[dict],
         weekly: int, used: str = "") -> str:
    counts = {k: sum(p["category"] == k for p in projects) for k in categories}
    total = len(projects)
    tiles = []
    for key in sorted((k for k in categories if counts[k]), key=lambda k: -counts[k]):
        top = [p for p in projects if p["category"] == key][:3]
        stack = "".join(avatar(p, 28) for p in top)
        names = ", ".join(e(p["name"]) for p in top[:2])
        tiles.append(
            f'<a class="cg-tile" href="categories/{key}/"><span class="cg-stack">{stack}</span>'
            f'<span class="cg-tile-t"><b>{e(short_category(categories[key]))}</b><span>{counts[key]} projects · {names}</span></span></a>'
        )
    # The home page shows maintained projects; rising/ lists every one.
    up = [p for p in rising if not is_own(p, g) and p["health"] != "unmaintained"][:6]
    return f"""
<section class="cg-hero">
  <p class="cg-eyebrow">Updated every week<span class="cg-wide"> · data from {data_date}</span></p>
  <h1>Find the right MkDocs plugin</h1>
  <p class="cg-lead">{total} plugins, themes and Markdown extensions, ranked by real use and built every week on MkDocs 1.6.1, MkDocs NG, ProperDocs and Zensical.</p>
  {search_box(total, big=True, action="all/")}
  {chips(categories, counts, total, HOME_CHIPS)}
</section>
<section class="cg-browse" data-browse data-limit="{HOME_CARDS}" data-all="all/">
  <div class="cg-toolbar">{sort_tabs()}<span class="cg-sp"></span>{selects(g)}</div>
  {grid(projects, categories, g, "", now, show=HOME_CARDS)}
  {empty()}
  <div class="cg-more"><a class="cg-button" href="all/" data-show-all>Show all {total} projects {icon("arrow")}</a></div>
</section>
<section class="cg-section">
  <div class="cg-section-head"><h2>Rising this month</h2><p>Downloads in the last 30 days compared with three months earlier.</p><a href="rising/">All rising {icon("arrow")}</a></div>
  {grid(up, categories, g, "", now, cls="cg-grid--static")}
</section>
{used}
<section class="cg-section" id="categories">
  <div class="cg-section-head"><h2>Browse by category</h2><p>{len(tiles)} categories, from themes and API docs to search, i18n and AI.</p></div>
  <div class="cg-tiles">{"".join(tiles)}</div>
</section>
<section class="cg-section cg-how">
  <div><h3>Ranked by real use</h3><p>A score from GitHub, GitLab, Codeberg and PyPI data: stars, downloads, dependents, contributors and recent activity. Download trends come from <a href="https://clickpy.clickhouse.com/">ClickPy</a>.</p></div>
  <div><h3>Built on every engine</h3><p>The {weekly} most used projects are built every week on MkDocs 1.6.1, MkDocs NG and ProperDocs; Zensical's support comes from its own docs. <a href="compatibility/">How it works</a></p></div>
  <div><h3>For maintainers</h3><p>Every project page has a <a href="health/">health score</a> that says what would raise it, and README badges for its rank, its users and its health. Maintainers can <a href="https://github.com/mkdocs-ng/catalog/issues/new?template=06_claim-project.yml">claim their page</a> to add a note.</p></div>
</section>
"""


def all_page(projects: list[dict], categories: dict, g, data_date: str, now: datetime) -> str:
    counts = {k: sum(p["category"] == k for p in projects) for k in categories}
    total = len(projects)
    cats = [f'<button type="button" class="cg-rail-item" data-cat="" aria-pressed="true">All <b>{total}</b></button>']
    for key in sorted((k for k in categories if counts[k]), key=lambda k: -counts[k]):
        cats.append(f'<button type="button" class="cg-rail-item" data-cat="{key}" aria-pressed="false">'
                    f'{e(short_category(categories[key]))} <b>{counts[key]}</b></button>')
    kinds = "".join(
        f'<label class="cg-rail-check"><input type="radio" name="type" value="{k}" data-type-radio> {v if k == "project" else v + "s"}'
        f' <b>{sum(p["type"] == k for p in projects)}</b></label>'
        for k, v in [*g.TYPES.items()][:3] + [("project", "Other")]
    )
    kinds = f'<label class="cg-rail-check"><input type="radio" name="type" value="" data-type-radio checked> All types</label>' + kinds
    engines = "".join(
        f'<label class="cg-rail-check"><input type="radio" name="works" value="{k}" data-works-radio> {v["name"]}</label>'
        for k, v in g.ENGINES.items()
    )
    engines = '<label class="cg-rail-check"><input type="radio" name="works" value="" data-works-radio checked> Any engine</label>' + engines
    sort = "".join(f'<option value="{k}">{label}</option>' for k, label in SORTS)
    return f"""
<div class="cg-pagehead">
  <div><h1>All projects</h1><p class="cg-lead">{total} plugins, themes and Markdown extensions, most used and most active first. Data from <span class="cg-nw">{data_date}</span>.</p></div>
</div>
<div class="cg-layout" data-browse data-limit="{ALL_PAGE}" data-url>
  <aside class="cg-rail" aria-label="Filters">
    <details class="cg-rail-box" open><summary>{icon("filter")} Filters</summary>
    <h2>Category</h2><div class="cg-rail-list" role="group" aria-label="Category">{"".join(cats)}</div>
    <h2>Type</h2>{kinds}
    <h2>Works on</h2>{engines}
    <h2>Status</h2><label class="cg-rail-check"><input type="checkbox" data-active> Active in the last year</label>
    </details>
  </aside>
  <div class="cg-results">
    <div class="cg-toolbar cg-toolbar--all">{search_box(total)}<span class="cg-count" data-count aria-live="polite">{total} projects</span>
      <label class="cg-select"><span class="cg-vh">Sort by</span><select data-sort-select>{sort}</select>{icon("chevron")}</label></div>
    {grid(projects, categories, g, "../", now)}
    {empty()}
    <div class="cg-more"><button type="button" class="cg-button" data-show-more hidden>Show more</button></div>
    {legend(g, "../")}
  </div>
</div>
"""


def category_page(key: str, items: list[dict], categories: dict, g, data_date: str, now: datetime,
                  up: list[dict]) -> str:
    title = categories[key]
    lead = f"{len(items)} projects, ranked by usage and activity. Arrows show how a project moved in the last four weeks."
    if up:
        lead += " Rising fastest: " + ", ".join(
            f'<a href="../../plugins/{p["slug"]}/">{e(p["name"])}</a> ({g.growth_text(p, html_tags=False)})' for p in up
        ) + "."
    return f"""
<nav class="cg-crumbs" aria-label="Breadcrumb"><a href="../../">Catalog</a><span>/</span><a href="../../#categories">Categories</a><span>/</span>{e(short_category(title))}</nav>
<div class="cg-pagehead">
  <div><h1>{e(title)}</h1><p class="cg-lead">{lead}</p></div>
</div>
<section class="cg-browse" data-browse>
  <div class="cg-toolbar">{search_box(len(items))}{sort_tabs()}<span class="cg-sp"></span>{selects(g, types=False)}</div>
  {grid(items, categories, g, "../../", now, rank=True, category=False)}
  {empty()}
  {legend(g, "../../")}
  <p class="cg-note">Data from {data_date}. Rising compares downloads in the last 30 days with the same 30 days three months earlier. <a href="../../all/">All projects</a> can be filtered by type, engine and activity.</p>
</section>
"""


def project_page(p: dict, categories: dict, alternatives: list[dict], g, meta: dict, data_date: str, now: datetime,
                 compares: list[tuple[str, str]]) -> str:
    """A project as an app page: header with install, main column, details sidebar."""
    who = owner(p)
    category = categories[p["category"]]
    own = is_own(p, g)
    stats = []
    if who:
        where = f' on {e(p["forge"])}' if p["forge"] != "GitHub" else ""
        stats.append(f'<span>by <a href="{e(owner_url(p))}"><b>{e(who)}</b></a>{where}</span>')
    stats.append(f'<span class="cg-pill">{g.TYPES[p["type"]]}</span>')
    stats.append(f'<span>{icon("trophy")}<b>#{p["category_rank"]}</b> in <a href="../../categories/{p["category"]}/">'
                 f'{e(short_category(category))}</a>{g.rank_change(p)}</span>')
    if p["downloads"] and not own:
        stats.append(f'<span>{icon("download")}<span><b>{g.short_number(p["downloads"])}</b>/month</span>{growth(p, g)}</span>')
    if p["stars"]:
        stats.append(f'<span>{icon("star")}<b>{g.short_number(p["stars"])}</b> stars</span>')
    if p.get("usage"):
        stats.append(f'<span>{icon("users")}<a href="#used-by"><b>{usage.repos_text(p["usage"]["repos"], g)}</b></a> use it</span>')
    stats.append(healthscore.stat(p, icon))
    flags = []
    if p["health"] == "unmaintained":
        flags.append('<span class="cg-flag cg-flag--warn">Unmaintained</span>')
    elif p["health"] == "quiet":
        flags.append('<span class="cg-flag cg-flag--quiet">Quiet</span>')
    if p["new"]:
        flags.append('<span class="cg-flag cg-flag--new">New</span>')
    if p["maintainers"]:
        flags.append('<span class="cg-flag cg-flag--ok">Claimed by maintainers</span>')

    install = ""
    if p["pypi"]:
        cmd = f"pip install {p['pypi']}"
        install = (
            f'<div class="cg-cmd"><code>{e(cmd)}</code><button type="button" class="cg-copy" data-copy="{e(cmd)}" '
            f'aria-label="Copy the install command">{icon("copy")}{icon("check", "cg-copied")}</button></div>'
        )
    links = []
    if p["github"]:
        links.append(f'<a class="cg-button cg-button--ghost" href="{e(p["github"])}">{icon("github")}GitHub</a>')
    elif p["source"]:
        links.append(f'<a class="cg-button cg-button--ghost" href="{e(p["source"])}">{icon("code")}{e(p["forge"])}</a>')
    if p["pypi"]:
        links.append(f'<a class="cg-button cg-button--ghost" href="https://pypi.org/project/{e(p["pypi"])}/">PyPI</a>')
    if p["homepage"] and p["homepage"].rstrip("/") != p["source"].rstrip("/"):
        links.append(f'<a class="cg-button cg-button--ghost" href="{e(p["homepage"])}">Docs {icon("external")}</a>')

    main = []
    note = ""
    if p["replacement"]:
        r = p["replacement"]
        target = (f'<a href="../{r["project"]["slug"]}/">{e(r["project"]["name"])}</a>' if r["project"]
                  else f'the built-in <code>{e(r["builtin"])}</code> setting')
        note = f'<div class="cg-callout cg-callout--tip"><b>Consider {target} instead.</b> {e(r["note"])}</div>'
    elif p["health"] == "unmaintained":
        note = (f'<div class="cg-callout cg-callout--warn">{g.quiet_note(p)}, more than two '
                "years ago. Check that it still fits your setup.</div>")
    elif p["health"] == "quiet":
        check = "; check its issues before you depend on it" if p["source"] else ", so it may still work well"
        note = (f'<div class="cg-callout">{g.quiet_note(p)}. Some projects are simply '
                f"finished{check}.</div>")
    if note:
        main.append(note)
    if p["maintainers"] and p["notes"]:
        people = guides.and_list([f'<a href="https://github.com/{e(m)}">@{e(m)}</a>' for m in p["maintainers"]])
        main.append(f'<section class="cg-panel"><h2>From the maintainers</h2><p>{e(p["notes"])}</p>'
                    f'<p class="cg-small">Written by {people}.</p></section>')

    snippet = g.config_snippet(p)
    if snippet:
        main.append(
            f'<section class="cg-panel" id="setup"><h2>Set up</h2><p>Install it, then turn it on in <code>mkdocs.yml</code>:</p>'
            f'<pre class="cg-yaml"><code>{yaml_html(snippet)}</code></pre></section>'
        )

    chart = g.trend_chart(meta["trends"].get("months", []), p["months"]) if p["months"] and not own else ""
    if chart:
        change = growth(p, g)
        summary = f"<b>{p['last30']:,}</b> downloads in the last 30 days"
        if change:
            summary += f", {change} compared with three months before"
        main.append(f'<section class="cg-panel" id="downloads"><h2>Downloads</h2>{chart}<p class="cg-small">{summary}.</p></section>')
    main.append(usage.panel(p, meta, g))
    main.append(healthscore.panel(p, meta, icon))

    if alternatives:
        cards = "".join(card(a, categories, g, "../../", n, now, category=False) for n, a in enumerate(alternatives))
        head_to_head = ""
        if compares:
            head_to_head = '<p class="cg-small">Head to head: ' + " · ".join(
                f'<a href="../../{path.removesuffix(".md")}/">{e(t)}</a>' for t, path in compares) + "</p>"
        main.append(
            f'<section class="cg-section cg-section--tight" id="alternatives"><div class="cg-section-head"><h2>Alternatives in '
            f'{e(short_category(category))}</h2><a href="../../categories/{p["category"]}/">All {e(short_category(category))} {icon("arrow")}</a></div>'
            f'<div class="cg-grid cg-grid--two">{cards}</div>{head_to_head}</section>'
        )

    badge = f"{g.SITE_URL}badge/{p['slug']}.svg"
    page_url = f"{g.SITE_URL}plugins/{p['slug']}/"
    alt = f"MkDocs Catalog {g.badge_message(p)}"
    md = f"[![{alt}]({badge})]({page_url})"
    main.append(
        f'<section class="cg-panel" id="badge"><h2>README badge</h2><p>Show where {e(p["name"])} ranks. The badge updates every week.</p>'
        f'<p><img class="cg-badge" src="../../badge/{p["slug"]}.svg" alt="{e(alt)}" height="20"></p>'
        f'<div class="cg-cmd cg-cmd--wrap"><code>{e(md)}</code><button type="button" class="cg-copy" data-copy="{e(md)}" '
        f'aria-label="Copy the badge Markdown">{icon("copy")}{icon("check", "cg-copied")}</button></div>'
        f'{usage.badge_html(p, g)}{healthscore.badge_html(p, g, icon)}</section>'
    )

    # Sidebar
    versions = meta["compat"].get("engines", {})
    rows = []
    for k, info in g.ENGINES.items():
        state = p["compat"][k]
        cls = g.STATE_CLASS[state]
        sym = {"ok": "check", "no": "x", "part": "dot"}.get(cls, "dash")
        name = info["name"] + (f" {versions[k]}" if versions.get(k) and k != "mkdocs" else "")
        detail = g.STATE_TEXT[state]
        if k == "zensical" and p["zensical"] and p["zensical"].get("since") and state in ("native", "partial"):
            detail += f" (since {p['zensical']['since']})"
        rows.append(f'<li><a href="{info["url"]}">{e(name)}</a><span class="cg-state cg-state--{cls}">{icon(sym)}{e(detail)}</span></li>')
    entry = p["compat_entry"]
    if entry and "pass" in {r.get("status") for r in entry["results"].values()}:
        how = f'Built with <code>{e(entry["config"])}</code>' if entry.get("config") else "Built with its default setup"
        test = f"{how} on {meta['compat'].get('updated', '')}, a fresh environment per engine."
    elif entry:
        test = "The weekly test couldn't build it on any engine; it probably needs more setup than the test gives it."
    elif p["tested"]:
        test = "Built every week in the MkDocs NG plugin compatibility test."
    else:
        test = "Not in the weekly build test, which covers the most used projects."
    if meta["zensical"] and p["type"] == "plugin":
        test += " Zensical's column comes from its own plugin list."
    side = [f'<section class="cg-panel" id="works-on"><h2>Works on</h2><ul class="cg-engines">{"".join(rows)}</ul>'
            f'<p class="cg-small">{test} <a href="../../compatibility/">How we test</a></p></section>']

    facts = []
    if p["release"]:
        when = f' <span class="cg-dim">{p["release_date"]:%Y-%m-%d}</span>' if p["release_date"] else ""
        facts.append(("Version", f"{e(p['release'])}{when}"))
    if p["license"]:
        facts.append(("License", e(p["license"])))
    if p["last_commit"]:
        facts.append(("Last commit", f"{p['last_commit']:%Y-%m-%d}"))
    noun = g.activity(p)[1] or "commit"
    health = {"active": ("ok", "Active"), "quiet": ("part", f"Quiet, no {noun}s in a year"),
              "unmaintained": ("no", f"No {noun}s in two years")}.get(p["health"])
    if health:
        facts.append(("Maintenance", f'<span class="cg-state cg-state--{health[0]}">{icon("dot")}{health[1]}</span>'))
    if p["contributors"]:
        facts.append(("Contributors", f"{p['contributors']:,}"))
    if p["dependents"]:
        facts.append(("Dependents", f"{p['dependents']:,}"))
    if p["pypi"]:
        facts.append(("Package", f"<code>{e(p['pypi'])}</code>"))
    dl = "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in facts)
    side.append(f'<section class="cg-panel"><h2>Details</h2><dl class="cg-facts">{dl}</dl>'
                f'<p class="cg-small">Data from {data_date}, refreshed every Thursday.</p></section>')

    edit = f"{g.REPO}/blob/main/projects.yaml" + (f"#L{p['line']}" if p["line"] else "")
    claim = f"{g.REPO}/issues/new?template=06_claim-project.yml&title=" + quote(f"Claim: {p['name']}") + "&project=" + quote(p["pypi"] or p["name"])
    report = g.NG_ISSUE_URL + quote(f"Plugin compatibility: {p['name']}")
    if p["maintainers"]:
        people = guides.and_list([f'<a href="https://github.com/{e(m)}">@{e(m)}</a>' for m in p["maintainers"]])
        owner_line = f"Claimed by {people}. Maintainers can <a href=\"{e(claim)}\">update the note</a>."
    else:
        owner_line = f'Maintain this project? <a href="{e(claim)}">Claim this page</a> to add a note for readers.'
    side.append(
        f'<section class="cg-panel cg-panel--soft"><p class="cg-small">{owner_line}</p><p class="cg-small">Something wrong? '
        f'<a href="{e(edit)}">Edit this entry</a> or <a href="{g.REPO}/issues/new/choose">open an issue</a>. '
        f'A problem on MkDocs NG? <a href="{e(report)}">Report it</a>.</p></section>'
    )

    tabs = [("setup", "Set up") if snippet else None, ("works-on", "Works on"), ("downloads", "Downloads") if chart else None,
            ("used-by", "Used by") if p.get("usage") else None, ("health", "Health") if p.get("hs") else None,
            ("alternatives", "Alternatives") if alternatives else None, ("badge", "Badge")]
    tabs_html = "".join(f'<a href="#{k}">{v}</a>' for k, v in filter(None, tabs))

    return f"""
<nav class="cg-crumbs" aria-label="Breadcrumb"><a href="../../">Catalog</a><span>/</span><a href="../../categories/{p["category"]}/">{e(short_category(category))}</a><span>/</span>{e(p["name"])}</nav>
<header class="cg-app">
  {avatar(p, 72, "cg-av--lg")}
  <div class="cg-app-main">
    <h1>{e(p["name"])}{"".join(flags)}</h1>
    <p class="cg-lead">{p["description"] or "An MkDocs " + g.TYPES[p["type"]].lower() + "."}</p>
    <div class="cg-stats">{"".join(stats)}</div>
  </div>
  <div class="cg-install">{install}<div class="cg-install-links">{"".join(links)}</div></div>
</header>
<nav class="cg-anchors" aria-label="On this page">{tabs_html}</nav>
<div class="cg-detail">
  <div class="cg-detail-main">{"".join(main)}</div>
  <aside class="cg-detail-side">{"".join(side)}</aside>
</div>
"""


def yaml_html(lines: list[str]) -> str:
    """mkdocs.yml lines with keys and comments marked, for the Set up panel."""
    out = []
    for line in lines:
        body, hash_, comment = line.partition("#")
        body_e = e(body)
        m = re.match(r"^(\s*)([\w.-]+):(.*)$", body_e)
        if m and not body_e.lstrip().startswith("-"):
            body_e = f'{m.group(1)}<span class="cg-k">{m.group(2)}:</span>{m.group(3)}'
        out.append(body_e + (f'<span class="cg-c">#{e(comment)}</span>' if hash_ else ""))
    return "\n".join(out)


def write(path: str, content: str) -> None:
    target = STORE / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content.strip() + "\n", encoding="utf-8")


def reset() -> None:
    import shutil

    if STORE.exists():
        shutil.rmtree(STORE)

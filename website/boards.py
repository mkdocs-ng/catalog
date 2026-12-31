"""The ranking and report pages, in the store look of ``storefront.py``.

generate.py and guides.py write these pages' Markdown (plain tables, for
``llms.txt``, "Copy as Markdown" and text readers); this module writes the HTML
that readers see, to ``store/<page>.html``, the same way storefront.py does for
the home page, category pages and project pages:

- ``rising.html`` and ``most-used.html``: ranked lists;
- ``compatibility.html``: the weekly build test, engine by engine;
- ``health.html``: the health scores and how they are worked out;
- ``best.html`` and ``best/<case>.html``: the use-case pages;
- ``compare.html`` and ``compare/<a>-vs-<b>.html``: two projects side by side;
- ``reports.html`` and ``reports/<period>.html``: monthly and yearly reports.

The building block is :func:`board`, a ranked list of project rows inside one
panel: avatar, name and a line under it, then a few columns of numbers. On
phones the columns marked ``extra`` drop out.

MkDocs NG's own projects (guides.own) show no download numbers here, and stay
out of the rankings that are about downloads.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Callable

import guides
import healthscore
import storefront
import usage
from storefront import avatar, icon, owner, short_category

e = html.escape


# Building blocks -----------------------------------------------------------------


@dataclass
class Col:
    label: str
    width: str
    cell: Callable[[dict], str]
    cls: str = ""  # "r" right-aligns, "x" hides it on phones, "m" shows it only on phones
    sm: str = "auto"  # its width on phones


def board(items: list[dict], cols: list[Col], prefix: str, sub: Callable[[dict], str] | None = None,
          numbered: bool = True, start: int = 1, name: Callable[[dict], str] | None = None,
          label: str = "Project", search: bool = False) -> str:
    """Projects as rows of one panel. ``prefix`` leads from the page to the site root."""
    if not items:
        return ""
    lead = ["2em"] if numbered else []
    widths = [*lead, "36px", "minmax(0, 1fr)", *[c.width for c in cols if "m" not in c.cls.split()]]
    small = [*(["1.5em"] if numbered else []), "32px", "minmax(0, 1fr)", *[c.sm for c in cols if "x" not in c.cls.split()]]
    head = ([""] if numbered else []) + ["", label] + [c.label for c in cols]
    head_cls = ([""] if numbered else []) + ["", ""] + [c.cls for c in cols]
    head_html = "".join(f'<span class="{c}">{e(h)}</span>' for h, c in zip(head, head_cls))
    rows = []
    for n, p in enumerate(items, start):
        title = name(p) if name else e(p["name"])
        under = sub(p) if sub else ""
        cells = "".join(f'<span class="cg-col {c.cls}">{c.cell(p)}</span>' for c in cols)
        number = f'<span class="cg-row-n">{n}</span>' if numbered else ""
        text = f'{p["name"]} {owner(p)} {p.get("description", "")}'.lower()
        attr = f' data-text="{e(text)}"' if search else ""
        rows.append(
            f'<li{attr}><a class="cg-row" href="{prefix}plugins/{p["slug"]}/">{number}{avatar(p, 36)}'
            f'<span class="cg-row-id"><b>{title}</b>{f"<span>{under}</span>" if under else ""}</span>{cells}</a></li>'
        )
    style = f'--cols: {" ".join(widths)}; --cols-sm: {" ".join(small)}'
    return (f'<div class="cg-board" style="{style}"><div class="cg-board-head" aria-hidden="true">{head_html}</div>'
            f'<ol class="cg-rows"{" data-rows" if search else ""}>{"".join(rows)}</ol></div>')


def is_own(p: dict, g) -> bool:
    return guides.own(p, g)


def category_sub(p: dict, g) -> str:
    """The category in a narrow column: the short name."""
    return e(g.SHORT_CATEGORIES.get(p["category"], ""))


def category_line(p: dict, g) -> str:
    """The category under a project's name, as the cards and chips name it."""
    return e(p.get("category_name") or g.SHORT_CATEGORIES.get(p["category"], ""))


def desc_sub(p: dict, g, limit: int = 90) -> str:
    return g.shorten(p["description"], limit) if p["description"] else category_line(p, g)


def downloads_cell(p: dict, g, value: int | None = None) -> str:
    if is_own(p, g):
        return '<span class="cg-dim">–</span>'
    n = p["downloads"] if value is None else value
    return g.short_number(n) if n else '<span class="cg-dim">–</span>'


def trend_cell(p: dict, g) -> str:
    if is_own(p, g):
        return ""
    return f'{g.sparkline(p["months"][-12:], 72, 20)}'


def change_html(now: int, before: int) -> str:
    text = guides.change(now, before)
    cls = "up" if text.startswith("▲") else "down" if text.startswith("▼") else "flat"
    if text == "new":
        return '<span class="cg-flag cg-flag--new">New</span>'
    return f'<span class="catalog-growth catalog-growth--{cls}">{text}</span>'


def state_cell(state: str, g, short: bool = False) -> str:
    cls = g.STATE_CLASS[state]
    sym = {"ok": "check", "no": "x", "part": "dot"}.get(cls, "dash")
    words = {"pass": "Builds", "fail": "Fails", "conflict": "Conflict", "native": "Built in", "partial": "Partly",
             "planned": "Planned", "unsupported": "No", "none": "Not tested"}
    text = words[state] if short else g.STATE_TEXT[state]
    return f'<span class="cg-state cg-state--{cls}" title="{e(g.STATE_TEXT[state])}">{icon(sym)}{e(text)}</span>'


def kpis(items: list[tuple[str, str]]) -> str:
    """Big numbers in a row: (value, what it counts)."""
    return '<div class="cg-kpis">' + "".join(
        f'<div class="cg-kpi"><b>{v}</b><span>{t}</span></div>' for v, t in items) + "</div>"


def pagehead(title: str, lead: str, eyebrow: str = "", crumbs: str = "", extra: str = "") -> str:
    eb = f'<p class="cg-eyebrow">{eyebrow}</p>' if eyebrow else ""
    return (f'{crumbs}<div class="cg-pagehead cg-pagehead--board">{eb}<h1>{title}</h1>'
            f'<p class="cg-lead">{lead}</p>{extra}</div>')


def crumbs(prefix: str, *parts: tuple[str, str]) -> str:
    """Catalog / part / part; a part with an empty link is the current page."""
    out = [f'<a href="{prefix}">Catalog</a>']
    for label, link in parts:
        out.append(f'<a href="{link}">{e(label)}</a>' if link else e(label))
    return f'<nav class="cg-crumbs" aria-label="Breadcrumb">{"<span>/</span>".join(out)}</nav>'


def section(title: str, body: str, lead: str = "", more: str = "", sid: str = "") -> str:
    if not body:
        return ""
    attr = f' id="{sid}"' if sid else ""
    return (f'<section class="cg-section cg-section--board"{attr}><div class="cg-section-head"><h2>{title}</h2>'
            f'{f"<p>{lead}</p>" if lead else ""}{more}</div>{body}</section>')


def filter_box(placeholder: str) -> str:
    return (f'<form class="cg-search cg-search--filter" role="search" onsubmit="return false">{icon("search")}'
            f'<input type="search" data-filter placeholder="{e(placeholder)}" aria-label="{e(placeholder)}" autocomplete="off">'
            '<kbd class="cg-kbd" aria-hidden="true">/</kbd></form>')


_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")


def inline(md: str, up: str = "../") -> str:
    """A sentence of the pages' Markdown as HTML. Links to ``x.md`` become ``x/`` one
    level further up, since every page is served as a directory."""

    def link(m: re.Match) -> str:
        text, href = m.group(1).replace("\\|", "|"), m.group(2)
        if not re.match(r"[a-z]+:", href):
            path, _, frag = href.partition("#")
            if path.endswith(".md"):
                path = path[:-3] + "/"
            href = up + path + (f"#{frag}" if frag else "")
        return f'<a href="{href}">{text}</a>'

    out = _LINK.sub(link, md)
    out = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", out)
    out = re.sub(r"(?<![*\w])\*(?!\s)(.+?)\*(?!\w)", r"<em>\1</em>", out)
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", out)


def note(text: str) -> str:
    return f'<p class="cg-note">{text}</p>'


# Rising --------------------------------------------------------------------------


def rising_page(items: list[dict], meta: dict, g, trends_date: str, minimum: int) -> str:
    items = [p for p in items if not is_own(p, g)]
    cols = [
        Col("Category", "120px", lambda p: category_sub(p, g), "x"),
        Col("Downloads/mo", "96px", lambda p: downloads_cell(p, g, p["last30"]), "r x"),
        Col("12 months", "84px", lambda p: trend_cell(p, g), "x"),
        Col("3 months", "76px", lambda p: g.growth_text(p), "r"),
    ]
    top = items[:3]
    picks = "".join(storefront.card(p, meta["categories"], g, "../", n, meta["now"]) for n, p in enumerate(top))
    return (
        pagehead("Rising", f"The projects whose PyPI downloads grew most: the last 30 days against the same 30 days three "
                 f"months earlier. Only projects with at least {minimum:,} downloads in the last 30 days count, so small "
                 "numbers don't swing the list.", eyebrow=f"Updated every week · data up to {trends_date}")
        + (f'<div class="cg-grid cg-grid--picks">{picks}</div>' if picks else "")
        + section("Fastest growing", board(items, cols, "../", sub=lambda p: desc_sub(p, g, 80)),
                  lead=f"{len(items)} projects, one per repository.")
        + note('Download counts come from <a href="https://clickpy.clickhouse.com/">ClickPy</a> and include CI runs '
               'and mirrors. A plugin family released from one repository counts once. '
               '<a href="../most-used/">Most used</a> ranks by real sites instead.')
    )


# Most used -------------------------------------------------------------------------


def most_used_page(projects: list[dict], used: dict, by_pypi: dict, g) -> str:
    items = usage.ranked(projects)
    total = used["repos"]
    top = items[0]["usage"]["repos"] if items else 0

    def bar(p: dict, lead: int) -> str:
        n = p["usage"]["repos"]
        width = max(2, round(n / lead * 100)) if lead else 0
        return (f'<span class="cg-bar" title="{n / total * 100:.1f}% of {total:,} MkDocs sites"><i style="width:{width}%"></i></span>'
                f'<span class="cg-bar-n">{usage.repos_text(n, g)}</span>')

    def who(p: dict) -> str:
        """The best known users: the first two by name, the others as faces."""
        notable = p["usage"]["notable"]
        named = "".join(f'<span class="cg-user" title="{e(r)}">{usage.owner_avatar(r, 18)}{e(r.split("/")[-1])}</span>'
                        for r, _ in notable[:2])
        faces = "".join(f'<span title="{e(r)}">{usage.owner_avatar(r, 18)}</span>' for r, _ in notable[2:4])
        return named + (f'<span class="cg-faces">{faces}</span>' if faces else "")

    cols = [
        Col("Used by", "minmax(150px, 220px)", lambda p: bar(p, top)),
        Col("Notable users", "minmax(200px, 300px)", who, "x"),
    ]
    rows = board(items[:usage.LEADERBOARD], cols, "../", sub=lambda p: category_line(p, g), search=True)
    themes = [p for p in items if p["type"] == "theme"][:15]
    theme_rows = board(themes, [Col("Used by", "minmax(150px, 220px)", lambda p: bar(p, themes[0]["usage"]["repos"])),
                                Col("Notable users", "minmax(200px, 300px)", who, "x")], "../", sub=lambda p: e(owner(p))) if themes else ""

    side = []
    up = usage.gains(projects, used, g)
    if up:
        old_date, _ = usage.old_counts(used)
        side.append(section("Growing", board([p for p, _, _ in up[:10]], [Col("New repos", "84px", lambda p, d={id(p): gained for p, _, gained in up}: f"+{d[id(p)]:,}", "r")],
                                             "../", sub=lambda p: usage.repos_text(p["usage"]["repos"], g)),
                            lead=f"Most new repositories since {old_date}."))
    plugins_only = {g.normalize(p["pypi"]) for p in projects if p.get("usage") and p["type"] == "plugin"}
    pairs = [(by_pypi[a], by_pypi[b], n) for a, b, n in used.get("pairs", [])
             if a in plugins_only and b in plugins_only and a in by_pypi and b in by_pypi][:12]
    if pairs:
        lis = "".join(
            f'<li><a href="../plugins/{a["slug"]}/">{avatar(a, 28)}<b>{e(a["name"])}</b></a><span class="cg-plus">+</span>'
            f'<a href="../plugins/{b["slug"]}/">{avatar(b, 28)}<b>{e(b["name"])}</b></a><span class="cg-pair-n">{n:,}</span></li>'
            for a, b, n in pairs)
        side.append(section("Used together", f'<ol class="cg-pairs">{lis}</ol>',
                            lead="Plugins most often in the same mkdocs.yml, by repositories."))
    complete = "" if used.get("complete", True) else " This week's search stopped early, so the numbers are a little low."
    how = (
        '<section class="cg-panel cg-how-panel" id="how-its-counted"><h2>How it\'s counted</h2>'
        "<p>Every week the catalog asks GitHub code search for all <code>mkdocs.yml</code> files on the default branch "
        "of public repositories (forks are left out), reads each one, and matches its theme, <code>plugins</code> and "
        "<code>markdown_extensions</code> to the projects in the catalog. A repository counts once however many "
        "<code>mkdocs.yml</code> files it has, and a project's own repository doesn't count. Notable users are the most "
        "starred of them.</p><p>Private sites, sites outside GitHub and configs generated at build time aren't seen, so "
        f"these numbers are a floor, not a total.{complete} The data is in "
        f'<a href="{g.REPO}/blob/main/data/usage.json"><code>data/usage.json</code></a>. Every project page has a '
        "<b>used by</b> badge for READMEs.</p></section>"
    )
    return (
        pagehead("Most used", "What public MkDocs sites on GitHub turn on in their <code>mkdocs.yml</code>: how many "
                 "repositories use each project, and some of the best known among them.",
                 eyebrow=f"Scanned {used['updated']} · every week",
                 extra=kpis([(f"{total:,}", "public MkDocs sites read"), (f"{len(items):,}", "catalog projects in use"),
                             (f"{used.get('files', 0):,}" if used.get("files") else "–", "mkdocs.yml files")]))
        + f'<section class="cg-section cg-section--board"><div class="cg-section-head cg-section-head--tools"><h2>Leaderboard</h2>'
        f'<p>Top {min(len(items), usage.LEADERBOARD)}</p>{filter_box("Filter projects")}</div>{rows}'
        '<p class="cg-empty" data-empty hidden>No project matches.</p></section>'
        + (f'<div class="cg-split">{"".join(side)}</div>' if len(side) > 1 else "".join(side).replace("cg-pairs", "cg-pairs cg-pairs--wide"))
        + section("Themes", theme_rows, lead="The themes MkDocs sites use most.")
        + f'<div class="cg-section cg-section--board">{how}</div>'
    )


# Compatibility ---------------------------------------------------------------------


def compat_page(projects: list[dict], meta: dict, s: dict, g) -> str:
    compat, zensical = meta["compat"], meta["zensical"]
    versions = compat.get("engines", {})
    tested, verdict = s["tested"], s["verdict"]

    def version(k: str) -> str:
        return f" {versions[k]}" if versions.get(k) and k != "mkdocs" else ""

    tiles = []
    for k in ("mkdocs", "ng", "properdocs"):
        tiles.append(
            f'<a class="cg-engine" href="{g.ENGINES[k]["url"]}"><span class="cg-engine-name">{e(g.ENGINES[k]["name"] + version(k))}</span>'
            f'<b>{s["counts"][k]}<small>/{len(verdict)}</small></b><span>build in the weekly test'
            + (f', {s["fails"][k]} fail' if s["fails"][k] else "") + "</span></a>"
        )
    if zensical:
        tiles.append(
            f'<a class="cg-engine" href="{e(zensical["source"])}"><span class="cg-engine-name">Zensical</span>'
            f'<b>{s["z_ok"]}<small>/{len(s["plugins_tested"])}</small></b><span>plugins built in, from Zensical\'s own list</span></a>'
        )
    cols = [Col(g.ENGINES[k]["name"], "minmax(92px, 118px)", lambda p, k=k: state_cell(p["compat"][k], g, short=True), "x")
            for k in g.ENGINES]
    cols.append(Col("Works on", "auto", lambda p: storefront.works(p, g, count=True), "r m"))
    rows = board(tested, cols, "../", sub=lambda p: category_line(p, g), search=True)
    native = s["native"]
    chips = "".join(f'<a class="cg-chiplink" href="../plugins/{p["slug"]}/">{avatar(p, 22)}{e(p["name"])}</a>' for p in native)
    run = f' (<a href="{compat["run"]}">run</a>)' if compat.get("run") else ""
    steps = [
        "One fresh virtual environment per project and engine, with the newest releases from PyPI.",
        "A two-page site that turns the project on with the smallest setup: <code>theme: name</code>, the plugin's name "
        "under <code>plugins:</code>, or the Markdown extension. Popular projects that need more use the hand-written "
        f'cases of the <a href="{g.CASES_URL}">MkDocs NG compatibility test</a>.',
        "The site is in a git repository with one commit, for plugins that read git history.",
        "MkDocs NG is installed before the project, the way users switch; ProperDocs gets "
        "<code>properdocs-theme-mkdocs</code> for its default theme.",
        "A project that fails on every engine probably needs options, an API key or system libraries the test doesn't "
        "have. It counts as <em>not tested</em>, not as broken.",
        f'Zensical\'s column comes from <a href="{e(zensical.get("source", g.ENGINES["zensical"]["url"]))}">its own '
        "documentation</a>: Zensical rewrites some plugins natively and ignores the configuration of all others.",
    ]
    how = ('<section class="cg-panel cg-how-panel" id="how-the-test-works"><h2>How the test works</h2><ol class="cg-steps">'
           + "".join(f"<li>{x}</li>" for x in steps)
           + f'</ol><p class="cg-small">The test is <a href="{g.REPO}/blob/main/.github/scripts/compat_test.py">compat_test.py</a>. '
           f'Wrong result? <a href="{g.REPO}/issues/new/choose">Open an issue</a>.</p></section>')
    return (
        pagehead("Compatibility",
                 f"Every week the catalog builds a small site with each of the {len(tested)} most downloaded projects on "
                 "MkDocs 1.6.1, MkDocs NG and ProperDocs. Zensical doesn't run MkDocs plugins; its column shows the ones it "
                 "has rewritten.",
                 eyebrow=f"Last test {compat.get('updated', 'not run yet')}" + (f" · Zensical's list checked {zensical.get('checked')}" if zensical else ""))
        + f'<div class="cg-engines-row">{"".join(tiles)}</div>'
        + f'<section class="cg-section cg-section--board"><div class="cg-section-head cg-section-head--tools"><h2>Results</h2>'
        f'<p>{len(tested)} projects, most downloaded first{run}.</p>{filter_box("Filter projects")}</div>{rows}'
        '<p class="cg-empty" data-empty hidden>No project matches.</p><div class="cg-phone">' + storefront.legend(g, "../") + '</div></section>'
        + section("Rewritten in Zensical", f'<div class="cg-chiplinks">{chips}</div>' if chips else "",
                  lead="Zensical ships its own version of these, so they keep working without the original package.")
        + f'<div class="cg-section cg-section--board">{how}</div>'
    )


# Health -------------------------------------------------------------------------------


def health_page(projects: list[dict], meta: dict, g) -> str:
    h = meta["health"]
    ctx = h["context"]
    scored = healthscore.ranked(projects)
    bands = {key: n for key, _, n in healthscore.distribution(projects)}
    good, fair = healthscore.GRADES[0][0], healthscore.GRADES[1][0]

    tiles = []
    for key, name, total, rows in healthscore.reference(ctx):
        question = next(q for k, _, q in healthscore.GROUPS if k == key)
        items = "".join(
            f'<li><span><b>{e(check)}</b><span>{inline(e(rule, quote=False))}</span></span><i>{points}</i></li>'
            for check, points, rule in rows
        )
        tiles.append(f'<section class="cg-panel cg-hs-group" id="{key}"><h2>{e(name)}<i>{total} points</i></h2>'
                     f'<p>{e(question)}</p><ul>{items}</ul></section>')

    gaps = healthscore.common_gaps(projects)[:8]
    gap_rows = "".join(
        f'<li><span class="cg-hs-gap-name"><b>{e(c.name)}</b><span>{healthscore._inline(healthscore.TIPS[c.key])}</span></span>'
        f'<span class="cg-hs-bar"><i style="width:{100 * n / of:.0f}%"></i></span>'
        f'<span class="cg-hs-gap-n"><b>{round(100 * n / of)}%</b> {n} of {of}</span></li>'
        for c, n, of in gaps
    )

    def score_cell(p: dict) -> str:
        hs = p["hs"]
        return f'<span class="cg-hs-num cg-hs--{hs["grade"]}" title="{hs["label"]}">{hs["score"]}</span>'

    def group_cell(key: str):
        def cell(p: dict) -> str:
            earned, possible = p["hs"]["groups"][key]
            if not possible:
                return '<span class="cg-dim">–</span>'
            return f'{earned}<small class="cg-dim">/{possible}</small>'
        return cell

    cols = [Col("Health", "64px", score_cell, "r")]
    cols += [Col(name, "minmax(84px, 108px)", group_cell(key), "r x") for key, name, _ in healthscore.GROUPS]
    rows = board(scored, cols, "../", sub=lambda p: category_line(p, g), search=True, numbered=False)

    maintainers = [
        "Your project's page lists every check under <b>Health score</b>: what was found and what would raise it.",
        "The data is refreshed every Thursday, so a fix shows up within a week of your next release.",
        f'A result that looks wrong is a bug here. <a href="{g.REPO}/issues/new/choose">Open an issue</a> and it gets fixed.',
        "The score has a README badge, next to the rank badge at the end of each project page.",
        'The same numbers are in <a href="../catalog.json">catalog.json</a>, under <code>health_score</code> and '
        "<code>health_to_improve</code>.",
    ]
    return (
        pagehead("Health scores",
                 "A score from 0 to 100 for how well a project is looked after. The rank says how much a project is used; "
                 "the health score looks only at what its maintainers decide, and each project page says what would raise it.",
                 eyebrow=f"Updated every week · packaging data from {h['updated']}")
        + kpis([(f"{len(scored)}", "projects scored"), (f"{h['median']}", "median score"),
                (f"{bands['good']}", f"healthy, {good} and up"), (f"{bands['fair']}", f"fair, {fair} to {good - 1}"),
                (f"{bands['low']}", f"need care, below {fair}")])
        + f'<section class="cg-section cg-section--board" id="how-its-scored"><div class="cg-section-head"><h2>How it\'s scored</h2>'
        f'<p>{sum(len(rows_) for _, _, _, rows_ in healthscore.reference(ctx))} checks, 100 points. A check that can\'t be '
        f'judged for a project is left out; the score is the share of the points that apply.</p></div>'
        f'<div class="cg-hs-groups-row">{"".join(tiles)}</div>'
        + note(f"\"Current\" is read from the catalog itself: Python 3.{ctx['python']} is the newest version that at least "
               f"{round(healthscore.PYTHON_SHARE * 100)}% of the projects with classifiers name, and MkDocs {e(ctx['mkdocs'])} "
               f"is the version the weekly test builds on. A project with fewer than {healthscore.MIN_POINTS} points to "
               "judge gets no score.")
        + "</section>"
        + section("What the catalog misses most",
                  f'<div class="cg-panel"><ul class="cg-hs-gaps">{gap_rows}</ul></div>' if gap_rows else "",
                  lead="The checks most projects lose points on. Each is a small change to pyproject.toml or the release workflow.",
                  sid="most-missed")
        + '<div class="cg-section cg-section--board"><section class="cg-panel cg-how-panel" id="for-maintainers">'
        '<h2>For maintainers</h2><ul class="cg-steps cg-steps--plain">' + "".join(f"<li>{x}</li>" for x in maintainers)
        + "</ul></section></div>"
        + f'<section class="cg-section cg-section--board" id="all-scores"><div class="cg-section-head cg-section-head--tools">'
        f'<h2>All scores</h2><p>{len(scored)} projects, most used first.</p>{filter_box("Filter projects")}</div>{rows}'
        '<p class="cg-empty" data-empty hidden>No project matches.</p></section>'
    )


# Best plugins ------------------------------------------------------------------------


def case_name(case: dict) -> str:
    what = case["what"]
    return what[0].upper() + what[1:]


def best_index(cases: list[tuple[dict, list[dict]]], year: int, g) -> str:
    tiles = []
    for case, items in cases:
        pool = sorted([p for p in items if p["downloads"] and not is_own(p, g)], key=lambda p: -p["downloads"])
        stack = "".join(avatar(p, 28) for p in pool[:3])
        top = f" · {e(pool[0]['name'])}" if pool else ""
        tiles.append(
            f'<a class="cg-tile" href="{case["slug"]}/"><span class="cg-stack">{stack}</span>'
            f'<span class="cg-tile-t"><b>{e(case_name(case))}</b><span>{len(items)} projects{top}</span></span></a>'
        )
    return (
        pagehead("Best plugins", "Pick a need to see every project that covers it, ranked, with which ones are maintained, "
                 "rising, and building on each engine.", eyebrow=f"{len(cases)} use cases · {year}")
        + f'<div class="cg-tiles cg-tiles--three">{"".join(tiles)}</div>'
        + note('Missing a need? <a href="' + g.REPO + '/edit/main/data/use-cases.yaml">Add a use case</a>. '
               'Two projects side by side: <a href="../compare/">all comparisons</a>.')
    )


def ranked_cols(g) -> list[Col]:
    return [
        Col("Downloads/mo", "92px", lambda p: downloads_cell(p, g), "r"),
        Col("12 months", "80px", lambda p: trend_cell(p, g), "x"),
        Col("3 months", "70px", lambda p: "" if is_own(p, g) else g.growth_text(p), "r x"),
        Col("Stars", "56px", lambda p: g.short_number(p["stars"]) if p["stars"] else '<span class="cg-dim">–</span>', "r x"),
        Col("Released", "86px", lambda p: release(p), "r x"),
        Col("Works on", "70px", lambda p: storefront.works(p, g, count=True), "r"),
    ]


def release(p: dict) -> str:
    if not p["release_date"]:
        return '<span class="cg-dim">–</span>'
    cls = {"quiet": "cg-dim", "unmaintained": "cg-warn"}.get(p["health"], "")
    return f'<span class="{cls}">{p["release_date"]:%Y-%m-%d}</span>' if cls else f"{p['release_date']:%Y-%m-%d}"


def vs_tile(a: dict, b: dict, prefix: str, g) -> str:
    def dl(p: dict) -> str:
        return f"{g.short_number(p['downloads'])}/mo" if p["downloads"] and not is_own(p, g) else e(short_category(g.SHORT_CATEGORIES.get(p["category"], "")))

    return (f'<a class="cg-tile cg-vs-tile" href="{prefix}compare/{guides.compare_slug(a, b)}/">'
            f'<span class="cg-stack">{avatar(a, 28)}{avatar(b, 28)}</span>'
            f'<span class="cg-tile-t"><b>{e(a["name"])} <i>vs</i> {e(b["name"])}</b>'
            f'<span>{dl(a)} · {dl(b)}</span></span></a>')


def use_case_page(case: dict, items: list[dict], year: int, data_date: str, meta: dict, g) -> str:
    maintained = [p for p in items if p["health"] != "unmaintained"]
    gone = [p for p in items if p["health"] == "unmaintained"]
    lead = inline(guides.lead(items, "../plugins/", g), "../")
    picks = [p for p in sorted(maintained, key=lambda p: -p["downloads"]) if not is_own(p, g)][:3]
    pick_cards = "".join(storefront.card(p, meta["categories"], g, "../../", n, meta["now"], category=False)
                         for n, p in enumerate(picks))

    def instead(p: dict) -> str:
        r = p["replacement"]
        if not r:
            return desc_sub(p, g, 80)
        target = e(r["project"]["name"]) if r["project"] else f"the built-in {e(r['builtin'])}"
        return f'<span class="cg-instead">{icon("arrow")} Use {target} instead</span>'

    duels = guides.pairs(items, g)
    vs = "".join(vs_tile(a, b, "../../", g) for a, b in duels)
    return (
        crumbs("../../", ("Best plugins", "../"), (case_name(case), ""))
        + pagehead(f"Best MkDocs {e(case['what'])}", lead, eyebrow=f"{year} · updated every week")
        + f'<div class="cg-callout cg-guide"><b>How to choose.</b> {inline(e(case["guide"].strip()), "../")}</div>'
        + section("Most used", f'<div class="cg-grid cg-grid--picks">{pick_cards}</div>' if pick_cards else "",
                  lead="The three most downloaded maintained projects.")
        + section(f"All {len(maintained)} maintained, ranked", board(maintained, ranked_cols(g), "../../", sub=lambda p: desc_sub(p, g, 80)),
                  lead="By usage and activity: downloads, stars, dependents and recent commits.")
        + storefront.legend(g, "../../")
        + section("Head to head", f'<div class="cg-tiles cg-tiles--three">{vs}</div>' if vs else "")
        + section(f"Unmaintained ({len(gone)})", board(gone, ranked_cols(g), "../../", sub=instead),
                  lead="No commits in over two years. They may still work; the line under each points to a maintained replacement.")
        + note(f"Data from {data_date}, refreshed every Thursday. <em>3 months</em> compares downloads in the last 30 days "
               f'with the same 30 days three months earlier. Missing a project? <a href="{g.REPO}/edit/main/projects.yaml">Add it</a>, '
               f'or <a href="{g.REPO}/edit/main/data/use-cases.yaml">change this list</a>.')
    )


# Compare -------------------------------------------------------------------------------


def compare_index(duels: list[tuple[dict, dict, dict]], g) -> str:
    by_case: dict[str, list] = {}
    for case, a, b in duels:
        by_case.setdefault(case["slug"], [case, []])[1].append((a, b))
    out = []
    for case, pairs in by_case.values():
        tiles = "".join(vs_tile(a, b, "../", g) for a, b in pairs)
        out.append(section(e(case_name(case)), f'<div class="cg-tiles cg-tiles--three">{tiles}</div>',
                           more=f'<a href="../best/{case["slug"]}/">Best {e(case["what"])} {icon("arrow")}</a>'))
    return (
        pagehead("Compare", "The most used projects of each need, two at a time: downloads, trends, maintenance and "
                 "whether each builds on MkDocs 1.6.1, MkDocs NG, ProperDocs and Zensical.",
                 eyebrow=f"{len(duels)} comparisons · updated every week")
        + "".join(out)
    )


def compare_page(a: dict, b: dict, case: dict, year: int, data_date: str, meta: dict, g, others: list[tuple[dict, dict]]) -> str:
    def side(x: dict) -> str:
        who = owner(x)
        cmd = f"pip install {x['pypi']}" if x["pypi"] else ""
        install = (f'<div class="cg-cmd"><code>{e(cmd)}</code><button type="button" class="cg-copy" data-copy="{e(cmd)}" '
                   f'aria-label="Copy the install command">{icon("copy")}{icon("check", "cg-copied")}</button></div>') if cmd else ""
        stats = []
        if x["downloads"] and not is_own(x, g):
            stats.append(f'<span>{icon("download")}<span><b>{g.short_number(x["downloads"])}</b>/mo</span></span>')
        if x["stars"]:
            stats.append(f'<span>{icon("star")}<b>{g.short_number(x["stars"])}</b></span>')
        if x.get("usage"):
            stats.append(f'<span>{icon("users")}<b>{usage.repos_text(x["usage"]["repos"], g)}</b></span>')
        return (
            f'<div class="cg-vs-side"><a class="cg-vs-id" href="../../plugins/{x["slug"]}/">{avatar(x, 56, "cg-av--lg")}'
            f'<span><b>{e(x["name"])}</b><span>{e(who) if who else e(g.TYPES[x["type"]])}</span></span></a>'
            f'<p>{x["description"] or "&nbsp;"}</p><div class="cg-stats">{"".join(stats)}</div>{install}</div>'
        )

    def better(key: str) -> int:
        """1 if a has the better value, 2 if b does, 0 if neither."""
        va, vb = a.get(key) or 0, b.get(key) or 0
        if key == "growth":
            va, vb = (a["growth"] if a["growth"] is not None else -9), (b["growth"] if b["growth"] is not None else -9)
        if key in ("release", "last_commit"):
            da, db = a["release_date" if key == "release" else "last_commit"], b["release_date" if key == "release" else "last_commit"]
            va, vb = (da.timestamp() if da else 0), (db.timestamp() if db else 0)
        if not isinstance(va, (int, float)) or va == vb:
            return 0
        return 1 if va > vb else 2

    def value(x: dict, key: str) -> str:
        if key == "downloads":
            return f"{x['downloads']:,}" if x["downloads"] and not is_own(x, g) else "–"
        if key == "growth":
            return ("" if is_own(x, g) else g.growth_text(x)) or "–"
        if key == "release":
            return f"{e(x['release'])} <span class=\"cg-dim\">{x['release_date']:%Y-%m-%d}</span>" if x["release"] and x["release_date"] else (e(x["release"]) or "–")
        if key == "last_commit":
            return f"{x['last_commit']:%Y-%m-%d}" if x["last_commit"] else "–"
        if key == "health":
            cls = {"active": "ok", "quiet": "part", "unmaintained": "no"}.get(x["health"], "na")
            return f'<span class="cg-state cg-state--{cls}">{icon("dot")}{e(guides.health_words(x, g))}</span>'
        n = x.get(key)
        return f"{n:,}" if isinstance(n, int) and n else (e(str(n)) if n else "–")

    rows = []
    for label, key in guides.COMPARE_ROWS:
        win = better(key) if key in ("downloads", "growth", "stars", "contributors", "dependents", "release", "last_commit") else 0
        if is_own(a, g) or is_own(b, g):
            win = 0 if key in ("downloads", "growth") else win
        rows.append(f'<tr><th scope="row">{label}</th><td{" class=win" if win == 1 else ""}>{value(a, key)}</td>'
                    f'<td{" class=win" if win == 2 else ""}>{value(b, key)}</td></tr>')
    for k, info in g.ENGINES.items():
        rows.append(f'<tr><th scope="row">{e(info["name"])}</th><td>{state_cell(a["compat"][k], g)}</td><td>{state_cell(b["compat"][k], g)}</td></tr>')
    table = (f'<table class="cg-vt"><thead><tr><th></th><th>{e(a["name"])}</th><th>{e(b["name"])}</th></tr></thead>'
             f'<tbody>{"".join(rows)}</tbody></table>')
    chart = guides.compare_chart(meta["trends"].get("months", []), a, b, g, width=1100, height=240)
    more = "".join(vs_tile(x, y, "../../", g) for x, y in others)
    return (
        crumbs("../../", ("Compare", "../"), (case_name(case), f"../../best/{case['slug']}/"), (f"{a['name']} vs {b['name']}", ""))
        + f'<div class="cg-pagehead cg-pagehead--board"><p class="cg-eyebrow">MkDocs {e(case["what"])} compared · {year}</p>'
        f'<h1>{e(a["name"])} <span class="cg-vs-word">vs</span> {e(b["name"])}</h1></div>'
        + f'<div class="cg-vs">{side(a)}<span class="cg-vs-mid" aria-hidden="true">vs</span>{side(b)}</div>'
        + f'<p class="cg-lead cg-vs-lead">{inline(guides.compare_facts(a, b, g), "../")}</p>'
        + f'<section class="cg-section cg-section--board"><div class="cg-panel cg-panel--flush">{table}</div>'
        '<p class="cg-note">A green mark shows which of the two is ahead on that line.</p></section>'
        + (section("Downloads", f'<div class="cg-panel">{chart}</div>', lead="Monthly PyPI downloads.") if chart and not (is_own(a, g) or is_own(b, g)) else "")
        + section("More comparisons", f'<div class="cg-tiles cg-tiles--three">{more}</div>' if more else "",
                  more=f'<a href="../../best/{case["slug"]}/">Best {e(case["what"])} {icon("arrow")}</a>')
        + note(f"Data from {data_date}, refreshed every Thursday.")
    )


# Reports ---------------------------------------------------------------------------------


def reports_index(monthly: list[str], yearly: list[str], months: list[str], projects: list[dict], g) -> str:
    pool = guides.report_pool(months, projects, g)
    tiles = []
    for m in monthly:
        i = months.index(m)
        total, before = sum(p["months"][i] for p in pool), sum(p["months"][i - 1] for p in pool)
        lists = guides.month_lists(pool, i)
        stack = "".join(avatar(p, 26) for p in lists["risers"][:3])
        riser = f" · fastest: {e(lists['risers'][0]['name'])}" if lists["risers"] else ""
        tiles.append(
            f'<a class="cg-report" href="{m}/"><span class="cg-report-m">{guides.month_name(m)}</span>'
            f'<b>{g.short_number(total)}</b><span class="cg-report-d">downloads {change_html(total, before)}</span>'
            f'<span class="cg-report-r"><span class="cg-stack">{stack}</span><span>{len(lists["risers"])} rising{riser}</span></span></a>'
        )
    years = "".join(
        f'<a class="cg-report cg-report--year" href="{y}/"><span class="cg-report-m">Yearly</span><b>MkDocs Rising Stars {y}</b>'
        f'<span class="cg-report-d">The year\'s biggest growth, newcomers and most downloaded.</span></a>' for y in yearly)
    return (
        pagehead("Reports", "What moved in the MkDocs ecosystem, written from the catalog's data every week: what is "
                 "downloaded most, what is rising, what is new.", eyebrow="Monthly and yearly")
        + section("Yearly", f'<div class="cg-reports">{years}</div>' if years else "")
        + section("Monthly", f'<div class="cg-reports">{"".join(tiles)}</div>')
        + note(inline(guides.REPORT_NOTE))
    )


def _report_boards(rows: list[tuple[str, str, list[dict], list[Col], Callable | None]]) -> str:
    return "".join(section(t, board(items, cols, "../../", sub=sub or None), lead=lead) for t, lead, items, cols, sub in rows if items)


def _used_board(projects: list[dict], used: dict, g) -> str:
    items = [p for p in usage.ranked(projects) if not is_own(p, g)][:10]
    if not items:
        return ""
    top = items[0]["usage"]["repos"]

    def bar(p: dict) -> str:
        n = p["usage"]["repos"]
        return (f'<span class="cg-bar"><i style="width:{max(2, round(n / top * 100))}%"></i></span>'
                f'<span class="cg-bar-n">{usage.repos_text(n, g)}</span>')

    return section("Most used on GitHub", board(items, [Col("Used by", "minmax(150px, 220px)", bar)], "../../",
                                                sub=lambda p: category_line(p, g)),
                   lead=f"From the scan of {used['updated']}.", more=f'<a href="../../most-used/">All {icon("arrow")}</a>')


def month_nav(months: list[str], i: int, first: int) -> str:
    prev = f'<a href="../{months[i - 1]}/">{icon("arrow", "cg-flip")} {guides.month_name(months[i - 1])}</a>' if i - 1 >= first else "<span></span>"
    nxt = f'<a href="../{months[i + 1]}/">{guides.month_name(months[i + 1])} {icon("arrow")}</a>' if i + 1 < len(months) else "<span></span>"
    return f'<nav class="cg-pager" aria-label="Other months">{prev}{nxt}</nav>'


def monthly_report(months: list[str], i: int, projects: list[dict], g, first: int) -> str:
    month, before = months[i], months[i - 1]
    pool = guides.report_pool(months, projects, g)
    total, total_before = sum(p["months"][i] for p in pool), sum(p["months"][i - 1] for p in pool)
    lists = guides.month_lists(pool, i)
    dl = Col("Downloads", "100px", lambda p: f"{p['months'][i]:,}", "r")
    vs = Col("vs last month", "96px", lambda p: change_html(p["months"][i], p["months"][i - 1]), "r")
    cat = Col("Category", "120px", lambda p: category_sub(p, g), "x")
    used = ""
    if i == len(months) - 1 and usage.load(g):
        used = _used_board(projects, usage.load(g), g)
    return (
        crumbs("../../", ("Reports", "../"), (guides.month_name(month), ""))
        + pagehead(f"MkDocs plugins in {guides.month_name(month)}",
                   f"The {len(pool)} projects in the catalog were downloaded {total:,} times in {guides.month_name(month)}.",
                   eyebrow="Monthly report",
                   extra=kpis([(g.short_number(total), "downloads"), (change_html(total, total_before), f"on {guides.month_name(before)}"),
                               (str(len(lists["risers"])), "rising 25% or more"), (str(len(lists["new"])), "new on PyPI")]))
        + _report_boards([
            ("Most downloaded", "", lists["top"], [cat, dl, vs], lambda p: desc_sub(p, g, 80)),
            ("Rising", f"Up at least 25% on the month before, with {guides.RISER_MIN:,} or more downloads.", lists["risers"], [cat, dl, vs], lambda p: desc_sub(p, g, 80)),
            ("New on PyPI", "Projects whose first downloads came this month.", lists["new"], [cat, dl], lambda p: desc_sub(p, g, 80)),
        ])
        + used
        + month_nav(months, i, first)
        + note(inline(guides.REPORT_NOTE))
    )


def yearly_report(months: list[str], year: str, projects: list[dict], g, draft: bool) -> str:
    data = guides.year_lists(months, year, projects, g)
    if not data:
        return ""
    cur, prev = data["cur"], data["prev"]
    dl = Col("Downloads", "110px", lambda p: f"{cur[p['slug']]:,}", "r")
    vs = Col("vs year before", "110px", lambda p: change_html(cur[p["slug"]], prev[p["slug"]]), "r")
    cat = Col("Category", "120px", lambda p: category_sub(p, g), "x")
    banner = (f'<div class="cg-callout">Draft from the data so far ({data["span"]}). The page is published in January.</div>'
              if draft else "")
    used = _used_board(projects, usage.load(g), g) if usage.load(g) else ""
    return (
        crumbs("../../", ("Reports", "../"), (f"Rising Stars {year}", ""))
        + pagehead(f"MkDocs Rising Stars {year}", f"Downloads from {data['span']}, compared with the twelve months before.",
                   eyebrow="Yearly report")
        + banner
        + _report_boards([
            ("Rising stars", f"The biggest growth among projects with at least {guides.YEAR_RISER_MIN:,} downloads in the year.",
             data["stars"], [cat, dl, vs], lambda p: desc_sub(p, g, 80)),
            ("Newcomers", f"First released in {year}, most downloaded first.", data["new"], [cat, dl], lambda p: desc_sub(p, g, 80)),
            ("Most downloaded", "", data["top"], [cat, dl, vs], lambda p: desc_sub(p, g, 80)),
        ])
        + used
        + note(inline(guides.REPORT_NOTE))
    )

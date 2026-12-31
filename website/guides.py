"""The pages built on top of the ranked project list.

- ``best/<slug>.md``: "Best MkDocs PDF plugins" and the like, one per use case
  in ``data/use-cases.yaml``, with ``best.md`` as their index;
- ``compare/<a>-vs-<b>.md``: the leading projects of each use case, two at a time;
- ``reports/<yyyy-mm>.md``: what moved in each of the last months, and
  ``reports/<yyyy>.md`` once a year is complete ("MkDocs Rising Stars");
- ``catalog.json``: the whole catalog as data.

generate.py calls :func:`write_all` and passes itself as ``g`` for the shared
helpers (tables, chips, number formats), so the two files don't import each other.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime

# MkDocs NG's own projects. They stay in the tables (the data is the data) but
# are never named in a lead sentence or a report: the catalog shouldn't pick its
# own maintainers' projects as winners.
OWN = {"mkdocs-ng", "mkdocs-sumi", "mkdocs-ng-material"}

REPORT_MONTHS = 6
RISER_MIN = 2000  # downloads in the month for a month-on-month riser
NEWCOMER_MIN = 100
PAIR_MIN = 1000  # downloads a month for a project to get comparison pages
YEAR_RISER_MIN = 20000  # downloads in the year for a yearly rising star
STATE_WORDS = {"pass": "builds", "fail": "fails", "conflict": "conflicts", "native": "built in",
               "partial": "partly built in", "planned": "planned", "unsupported": "not supported", "none": "not tested"}
HEALTH_WORDS = {"active": "Active", "quiet": "Quiet (no commits in a year)",
                "unmaintained": "Unmaintained (no commits in two years)", "unknown": "Unknown"}
# Without a public repository the last release stands in for the last commit.
RELEASE_HEALTH_WORDS = {"quiet": "Quiet (no releases in a year)", "unmaintained": "Unmaintained (no releases in two years)"}


def health_words(p: dict, g) -> str:
    if g.activity(p)[1] == "release":
        return RELEASE_HEALTH_WORDS.get(p["health"], HEALTH_WORDS[p["health"]])
    return HEALTH_WORDS[p["health"]]


def own(p: dict, g) -> bool:
    return bool(p["pypi"]) and g.normalize(p["pypi"]) in OWN


def schema_line(obj: dict) -> str:
    """Front matter carrying JSON-LD; hooks.py puts it into the page head."""
    return "schema: " + json.dumps({"@context": "https://schema.org", **obj}, ensure_ascii=False)


def quoted(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def and_list(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def link(p: dict, prefix: str, g) -> str:
    return f"[{g.cell(p['name'])}]({prefix}{p['slug']}.md)"


def select(projects: list[dict], case: dict, g) -> list[dict]:
    match = re.compile(case["match"], re.I) if case.get("match") else None
    skip = re.compile(case["skip"], re.I) if case.get("skip") else None
    include = {g.normalize(n) for n in case.get("include", [])}
    out = []
    for p in projects:
        haystack = f"{p['name']} {p['pypi']} {p['description']}"
        keys = {g.normalize(p["pypi"]), g.normalize(p["name"])} if p["pypi"] else {g.normalize(p["name"])}
        if keys & include:
            out.append(p)
            continue
        if case.get("categories") and p["category"] not in case["categories"]:
            continue
        if case.get("type") and p["type"] != case["type"]:
            continue
        if match and not match.search(haystack):
            continue
        if skip and skip.search(haystack):
            continue
        if not (p["downloads"] or p["stars"]):
            continue
        out.append(p)
    return out


def builds_everywhere(p: dict) -> bool:
    return all(p["compat"][e] == "pass" for e in ("mkdocs", "ng", "properdocs"))


def lead(items: list[dict], prefix: str, g) -> str:
    """The answer first: what most people use, what to avoid, what is rising, where it builds."""
    pool = [p for p in items if not own(p, g) and p["downloads"]]
    if not pool:
        return ""
    by_use = sorted(pool, key=lambda p: -p["downloads"])
    top = by_use[0]
    maintained = [p for p in by_use if p["health"] != "unmaintained"]
    out = [f"**{link(top, prefix, g)}** is the most used, with {top['downloads']:,} downloads a month"]
    if top["health"] == "unmaintained":
        r = top["replacement"]
        note = ", but it has had no commits in over two years"
        if r and r["project"]:
            note += f"; {link(r['project'], prefix, g)} carries it on"
        out[0] += note + "."
        others = [p for p in maintained if p is not top]
        if others:
            out.append(f"The most used maintained one is {link(others[0], prefix, g)} "
                       f"({others[0]['downloads']:,} a month).")
    else:
        out[0] += "."
        others = [p for p in maintained if p is not top]
        if others:
            out.append(f"Next is {link(others[0], prefix, g)} ({others[0]['downloads']:,} a month).")
    risers = [p for p in pool if p["growth"] is not None and p["last30"] >= 1000 and p["growth"] >= 0.2
              and p["health"] != "unmaintained"]
    if risers:
        best = max(risers, key=lambda p: p["growth"])
        rise = g.growth_text(best, html_tags=False)
        named = top if best is top else (others[0] if others else None)
        if best is named:
            out.append(f"It is also the fastest growing: {rise} in three months." if best is top
                       else f"That one is also the fastest growing: {rise} in three months.")
        else:
            out.append(f"{link(best, prefix, g)} is growing fastest: {rise} in three months.")
    tested = [p for p in items if p["compat_entry"] and "pass" in p["compat"].values()]
    if tested:
        everywhere = sum(builds_everywhere(p) for p in tested)
        engines = "MkDocs 1.6.1, MkDocs NG and ProperDocs"
        if everywhere == len(tested):
            out.append(f"All {len(tested)} in the weekly build test build on {engines} alike." if len(tested) > 1
                       else f"The one in the weekly build test builds on {engines} alike.")
        else:
            out.append(f"Of the {len(tested)} in the weekly build test, {everywhere} build on {engines} alike.")
    plugins = [p for p in items if p["type"] == "plugin"]
    if plugins and any(p["compat"]["zensical"] != "none" for p in plugins):
        native = sum(p["compat"]["zensical"] in ("native", "partial") for p in plugins)
        out.append(f"Zensical, which runs no MkDocs plugins, has {native} of them built in." if native
                   else "Zensical, which runs no MkDocs plugins, has none of them built in.")
    return " ".join(out)


def board(items: list[dict], prefix: str, g) -> list[str]:
    rows = ["| # | Project | Downloads/month | 3 months | Stars | Latest release | Works on |",
            "| --- | --- | --- | --- | --- | --- | --- |"]
    for n, p in enumerate(items, 1):
        name = link(p, prefix, g)
        if p["replacement"]:
            r = p["replacement"]
            instead = link(r["project"], prefix, g) if r["project"] else f"`{r['builtin']}`"
            name += f' <span class="catalog-instead">→ {instead}</span>'
        desc = g.shorten(p["description"], 90)
        trend = " ".join(x for x in (g.sparkline(p["months"][-12:]), g.growth_text(p)) if x)
        release = f"{p['release_date']:%Y-%m-%d}" if p["release_date"] else ""
        if p["health"] in ("quiet", "unmaintained"):
            release = f'<span class="catalog-{p["health"]}">{release or "–"}</span>'
        rows.append(
            f"| {n} | {name}" + (f"<br><small>{g.cell(desc)}</small>" if desc else "")
            + f" | {g.short_number(p['downloads']) if p['downloads'] else ''} | {trend} "
            f"| {g.short_number(p['stars']) if p['stars'] else ''} | {release} | {g.compat_chips(p['compat'])} |"
        )
    return rows + ["{.striped .compact .wide .catalog-summary .catalog-board}"]


def pairs(items: list[dict], g) -> list[tuple[dict, dict]]:
    """The three most used maintained projects, two at a time, most used first."""
    lead_ = [p for p in sorted(items, key=lambda p: -p["downloads"])
             if p["health"] != "unmaintained" and p["downloads"] >= PAIR_MIN and p["pypi"] and not own(p, g)][:3]
    return [(lead_[i], lead_[j]) for i in range(len(lead_)) for j in range(i + 1, len(lead_))]


def compare_slug(a: dict, b: dict) -> str:
    return f"{a['slug']}-vs-{b['slug']}"


def case_title(case: dict, year: int) -> str:
    return f"Best MkDocs {case['what']} ({year})"


def use_case_page(case: dict, items: list[dict], year: int, data_date: str, g) -> str:
    maintained = [p for p in items if p["health"] != "unmaintained"]
    gone = [p for p in items if p["health"] == "unmaintained"]
    title = case_title(case, year)
    description = (f"The {len(items)} MkDocs {case['what']} compared: downloads, trends, maintenance and whether "
                   "each builds on MkDocs 1.6.1, MkDocs NG, ProperDocs and Zensical. Updated every week.")
    schema = {
        "@type": "ItemList", "name": title, "description": description, "numberOfItems": len(maintained),
        "itemListOrder": "https://schema.org/ItemListOrderDescending", "dateModified": data_date,
        "itemListElement": [
            {"@type": "ListItem", "position": n, "name": p["name"], "url": f"{g.SITE_URL}plugins/{p['slug']}/"}
            for n, p in enumerate(maintained, 1)
        ],
    }
    page = ["---", f"seo_title: {quoted(title)}", f"description: {quoted(description)}", "layout: wide",
            schema_line(schema), "---", "", f"# Best MkDocs {case['what']}", "", lead(items, "../plugins/", g), ""]
    page += [f"**How to choose.** {case['guide'].strip()}", ""]
    page += [f"## The {len(maintained)} maintained {case['what']}", "",
             "Ranked by usage and activity: downloads, stars, dependents and recent commits.", "",
             *board(maintained, "../plugins/", g), "", g.CHIP_LEGEND.format(base="../"), ""]
    duels = pairs(items, g)
    if duels:
        page += ["## Head to head", ""]
        page += [f"- [{g.cell(a['name'])} vs {g.cell(b['name'])}](../compare/{compare_slug(a, b)}.md)" for a, b in duels]
        page += [""]
    if gone:
        page += [f"## Unmaintained ({len(gone)})", "",
                 "No commits in over two years. They may still work; an arrow points to a maintained replacement.", "",
                 *board(gone, "../plugins/", g), ""]
    page += ["---", "",
             f"Data from {data_date}, refreshed every Thursday. *3 months* compares downloads in the last 30 days "
             "with the same 30 days three months earlier. Missing a project? "
             f"[Add it]({g.REPO}/edit/main/projects.yaml), or [change this list]({g.REPO}/edit/main/data/use-cases.yaml).",
             ""]
    return "\n".join(page)


def best_index(cases: list[tuple[dict, list[dict]]], year: int, g) -> str:
    rows = ["| Use case | Projects | Most used |", "| --- | --- | --- |"]
    for case, items in cases:
        pool = sorted([p for p in items if p["downloads"] and not own(p, g)], key=lambda p: -p["downloads"])
        top = link(pool[0], "plugins/", g) if pool else ""
        rows.append(f"| [Best MkDocs {case['what']}](best/{case['slug']}.md) | {len(items)} | {top} |")
    description = (f"The best MkDocs plugins and themes for {len(cases)} common needs, from PDF export to diagrams "
                   "and API docs, compared on usage, maintenance and engine support.")
    return "\n".join(["---", f"seo_title: {quoted(f'Best MkDocs plugins by use case ({year})')}",
                      f"description: {quoted(description)}", "---", "", "# Best plugins", "",
                      "Pick a need to see every project that covers it, ranked, with which ones are maintained, "
                      "rising, and building on each engine.", "", *rows, "{.striped}", ""])


def compare_chart(months: list[str], a: dict, b: dict, g, width: int = 640, height: int = 170) -> str:
    """Monthly downloads of two projects as two lines."""
    va, vb = a["months"], b["months"]
    if len(va) != len(months) or len(vb) != len(months) or len(months) < 2:
        return ""
    pad, bottom = 18, 22
    top = max(max(va), max(vb), 1)
    plot = height - pad - bottom
    step = width / (len(months) - 1)

    def line(values: list[int]) -> str:
        return " ".join(f"{i * step:.1f},{pad + plot - v / top * plot:.1f}" for i, v in enumerate(values))

    first, last = datetime.strptime(months[0], "%Y-%m"), datetime.strptime(months[-1], "%Y-%m")
    label = f"Monthly PyPI downloads of {a['name']} and {b['name']}, {first:%B %Y} to {last:%B %Y}"
    return (
        f'<figure class="catalog-trend catalog-duel"><svg viewBox="0 0 {width} {height}" role="img" aria-label="{label}">'
        f'<line class="grid" x1="0" x2="{width}" y1="{pad}" y2="{pad}"/>'
        f'<line class="grid" x1="0" x2="{width}" y1="{pad + plot}" y2="{pad + plot}"/>'
        f'<polyline class="line line--a" points="{line(va)}"/><polyline class="line line--b" points="{line(vb)}"/>'
        f'<text x="0" y="12">{g.short_number(top)} a month</text>'
        f'<text x="0" y="{height - 4}">{first:%b %Y}</text>'
        f'<text x="{width}" y="{height - 4}" text-anchor="end">{last:%b %Y}</text></svg>'
        f'<figcaption><span class="key key--a"></span>{g.cell(a["name"])} '
        f'<span class="key key--b"></span>{g.cell(b["name"])}</figcaption></figure>'
    )


def compare_facts(a: dict, b: dict, g) -> str:
    """The comparison in a few sentences (Markdown, links relative to compare/)."""
    p = "../plugins/"
    facts = []
    ratio = a["downloads"] / b["downloads"] if b["downloads"] else 0
    if ratio >= 1.5:
        facts.append(f"{link(a, p, g)} has {ratio:.1f} times the downloads of {link(b, p, g)} "
                     f"({g.short_number(a['downloads'])} against {g.short_number(b['downloads'])} a month).")
    else:
        facts.append(f"{link(a, p, g)} and {link(b, p, g)} are used about as much "
                     f"({g.short_number(a['downloads'])} and {g.short_number(b['downloads'])} downloads a month).")
    if a["growth"] is not None and b["growth"] is not None and abs(a["growth"] - b["growth"]) >= 0.1:
        fast, slow = (a, b) if a["growth"] > b["growth"] else (b, a)
        facts.append(f"{g.cell(fast['name'])} is growing faster: {g.growth_text(fast, html_tags=False)} in three months, "
                     f"against {g.growth_text(slow, html_tags=False)}.")
    differ = [e for e in g.ENGINES if a["compat"][e] != b["compat"][e]]
    if not differ:
        works = [g.ENGINES[e]["name"] for e in g.ENGINES if a["compat"][e] in ("pass", "native")]
        facts.append("Both build on " + and_list(works) + "." if works else "Neither is in the weekly build test.")
    else:
        facts.append("They differ on " + and_list([g.ENGINES[e]["name"] for e in differ]) + ".")
    for x in (a, b):
        if x["health"] in ("quiet", "unmaintained"):
            when, kind = g.activity(x)
            facts.append(f"{g.cell(x['name'])} has had no {kind}s since {when:%Y-%m-%d}.")
    return " ".join(facts)


COMPARE_ROWS = [("Downloads a month", "downloads"), ("Last 3 months", "growth"), ("Stars", "stars"),
                ("Contributors", "contributors"), ("Used by (projects)", "dependents"), ("Latest release", "release"),
                ("Last commit", "last_commit"), ("Maintenance", "health"), ("License", "license")]


def compare_page(a: dict, b: dict, case: dict, year: int, data_date: str, meta: dict, g) -> str:
    title = f"{a['name']} vs {b['name']}"
    description = (f"{a['name']} and {b['name']}, two MkDocs {case['what']}, compared: downloads, trends, "
                   "maintenance and engine support.")
    p = "../plugins/"

    def value(x: dict, key: str) -> str:
        if key == "downloads":
            return f"{x['downloads']:,}" if x["downloads"] else ""
        if key == "growth":
            return g.growth_text(x)
        if key == "release":
            when = f" ({x['release_date']:%Y-%m-%d})" if x["release_date"] else ""
            return f"{x['release']}{when}" if x["release"] else ""
        if key == "last_commit":
            return f"{x['last_commit']:%Y-%m-%d}" if x["last_commit"] else ""
        if key == "health":
            return health_words(x, g)
        if key == "install":
            return f"`pip install {x['pypi']}`" if x["pypi"] else ""
        if key in g.ENGINES:
            state = x["compat"][key]
            return f'<span class="catalog-state catalog-state--{g.STATE_CLASS[state]}">{g.STATE_TEXT[state]}</span>'
        n = x.get(key)
        return f"{n:,}" if isinstance(n, int) and n else (n or "")

    rows = [*COMPARE_ROWS, *[(info["name"], e) for e, info in g.ENGINES.items()], ("Install", "install")]
    table = [f"| | {link(a, p, g)} | {link(b, p, g)} |", "| --- | --- | --- |"]
    table += [f"| {label} | {g.cell(value(a, key))} | {g.cell(value(b, key))} |" for label, key in rows]
    table += ["{.striped .catalog-versus}"]
    schema = {"@type": "WebPage", "name": title, "description": description, "dateModified": data_date,
              "about": [{"@type": "SoftwareApplication", "name": x["name"], "applicationCategory": "DeveloperApplication",
                         "url": f"{g.SITE_URL}plugins/{x['slug']}/"} for x in (a, b)]}
    chart = compare_chart(meta["trends"].get("months", []), a, b, g)
    head = f"{title}: MkDocs {case['what']} compared ({year})"
    page = ["---", f"seo_title: {quoted(head)}",
            f"description: {quoted(description)}", schema_line(schema), "---", "", f"# {g.cell(title)}", "",
            compare_facts(a, b, g), "", *table, ""]
    if chart:
        page += ["## Downloads", "", chart, ""]
    page += ["## Other options", "",
             f"[Best MkDocs {case['what']}](../best/{case['slug']}.md) ranks every project for this need.", "",
             "---", "", f"Data from {data_date}, refreshed every Thursday.", ""]
    return "\n".join(page)


# Reports --------------------------------------------------------------------


def month_name(month: str) -> str:
    return f"{datetime.strptime(month, '%Y-%m'):%B %Y}"


def change(now: int, before: int) -> str:
    if not before:
        return "new"
    pct = round((now / before - 1) * 100)
    if abs(pct) < 5:
        return "≈ 0%"
    return f"▲ {pct}%" if pct > 0 else f"▼ {-pct}%"


def month_lists(pool: list[dict], i: int) -> dict[str, list[dict]]:
    """Most downloaded, rising and new projects in month i of the trend data."""
    top = sorted(pool, key=lambda p: -p["months"][i])[:10]
    risers = [p for p in pool if p["months"][i] >= RISER_MIN and p["months"][i - 1] >= RISER_MIN / 4
              and p["months"][i] >= 1.25 * p["months"][i - 1] and p["health"] != "unmaintained"]
    risers.sort(key=lambda p: -(p["months"][i] / p["months"][i - 1]))
    new = [p for p in pool if p["months"][i] >= NEWCOMER_MIN and not any(p["months"][:i])]
    new.sort(key=lambda p: -p["months"][i])
    return {"top": top, "risers": risers[:10], "new": new[:10]}


def report_pool(months: list[str], projects: list[dict], g) -> list[dict]:
    return [p for p in projects if len(p["months"]) == len(months) and not own(p, g)]


def report_tables(pool: list[dict], i: int, g) -> list[str]:
    """Most downloaded, rising and new projects in month i of the trend data."""
    out = []
    lists = month_lists(pool, i)
    top = lists["top"]
    out += ["## Most downloaded", "", "| # | Project | Category | Downloads | vs last month |", "| --- | --- | --- | --- | --- |"]
    out += [f"| {n} | {link(p, '../plugins/', g)} | {g.SHORT_CATEGORIES.get(p['category'], '')} "
            f"| {p['months'][i]:,} | {change(p['months'][i], p['months'][i - 1])} |" for n, p in enumerate(top, 1)]
    out += ["{.striped .catalog-board}", ""]
    risers = lists["risers"]
    if risers:
        out += ["## Rising", "", f"Downloads up at least 25% on the month before, with {RISER_MIN:,} or more this month.", "",
                "| Project | Category | Downloads | vs last month |", "| --- | --- | --- | --- |"]
        out += [f"| {link(p, '../plugins/', g)} | {g.SHORT_CATEGORIES.get(p['category'], '')} | {p['months'][i]:,} "
                f"| {change(p['months'][i], p['months'][i - 1])} |" for p in risers]
        out += ["{.striped .catalog-board}", ""]
    new = lists["new"]
    if new:
        out += ["## New on PyPI", "", "Projects whose first downloads came this month.", "",
                "| Project | Category | Downloads |", "| --- | --- | --- |"]
        out += [f"| {link(p, '../plugins/', g)}<br><small>{g.cell(g.shorten(p['description'], 80))}</small> "
                f"| {g.SHORT_CATEGORIES.get(p['category'], '')} | {p['months'][i]:,} |" for p in new]
        out += ["{.striped .catalog-board}", ""]
    return out


REPORT_NOTE = ("Downloads are PyPI downloads from [ClickPy](https://clickpy.clickhouse.com/), which count CI runs and "
               "mirrors too. MkDocs NG's own projects are left out of these lists.")


def monthly_report(months: list[str], i: int, projects: list[dict], g) -> str:
    month, before = months[i], months[i - 1]
    pool = report_pool(months, projects, g)
    total, total_before = sum(p["months"][i] for p in pool), sum(p["months"][i - 1] for p in pool)
    title = f"MkDocs plugins in {month_name(month)}"
    description = f"The most downloaded, rising and new MkDocs plugins and themes in {month_name(month)}."
    schema = {"@type": "Article", "headline": title, "description": description,
              "datePublished": f"{month}-01", "about": "MkDocs plugins"}
    lead_ = (f"The {len(pool)} projects in the catalog were downloaded {total:,} times in {month_name(month)}, "
             f"{change(total, total_before)} on {month_name(before)}.")
    used = []
    if i == len(months) - 1 and g.usage.load(g):  # usage is only known from now on
        used = g.usage.report_section(projects, g.usage.load(g), g)
    return "\n".join(["---", f"seo_title: {quoted(title)}", f"description: {quoted(description)}", schema_line(schema),
                      "---", "", f"# {title}", "", lead_, "", *report_tables(pool, i, g), *used, "---", "", REPORT_NOTE, ""])


def year_lists(months: list[str], year: str, projects: list[dict], g) -> dict | None:
    """The year's rising stars, newcomers and most downloaded, with downloads per slug."""
    end = months.index(f"{year}-12") if f"{year}-12" in months else len(months) - 1
    start = end - 11
    if start < 12:
        return None
    pool = report_pool(months, projects, g)
    cur = {p["slug"]: sum(p["months"][start:end + 1]) for p in pool}
    prev = {p["slug"]: sum(p["months"][start - 12:start]) for p in pool}
    stars = [p for p in pool if cur[p["slug"]] >= YEAR_RISER_MIN and prev[p["slug"]] >= 2000 and p["health"] != "unmaintained"]
    stars.sort(key=lambda p: -(cur[p["slug"]] / prev[p["slug"]]))
    new = [p for p in pool if prev[p["slug"]] == 0 and cur[p["slug"]] >= 1000]
    new.sort(key=lambda p: -cur[p["slug"]])
    top = sorted(pool, key=lambda p: -cur[p["slug"]])[:10]
    span = f"{month_name(months[start])} to {month_name(months[end])}"
    return {"stars": stars[:10], "new": new[:10], "top": top, "cur": cur, "prev": prev, "span": span}


def yearly_report(months: list[str], year: str, projects: list[dict], g, draft: bool) -> str:
    data = year_lists(months, year, projects, g)
    if not data:
        return ""
    stars, new, top, cur, prev, span = (data[k] for k in ("stars", "new", "top", "cur", "prev", "span"))
    title = f"MkDocs Rising Stars {year}"
    description = f"The MkDocs plugins and themes that grew most in {year}, the year's newcomers and the most downloaded."
    schema = {"@type": "Article", "headline": title, "description": description, "datePublished": f"{int(year) + 1}-01-01"}
    p = "../plugins/"
    out = ["---", f"seo_title: {quoted(title)}", f"description: {quoted(description)}", schema_line(schema), "---", "",
           f"# {title}", ""]
    if draft:
        out += ["> [!NOTE]", f"> Draft from the data so far ({span}). The page is published in January.", ""]
    out += [f"Downloads from {span}, compared with the twelve months before.", "",
            "## Rising stars", "", f"The biggest growth among projects with at least {YEAR_RISER_MIN:,} downloads in the year.", "",
            "| # | Project | Category | Downloads | vs year before |", "| --- | --- | --- | --- | --- |"]
    out += [f"| {n} | {link(x, p, g)}<br><small>{g.cell(g.shorten(x['description'], 80))}</small> "
            f"| {g.SHORT_CATEGORIES.get(x['category'], '')} | {cur[x['slug']]:,} | {change(cur[x['slug']], prev[x['slug']])} |"
            for n, x in enumerate(stars, 1)]
    out += ["{.striped .catalog-board}", ""]
    if new:
        out += ["## Newcomers", "", f"First released in {year}, most downloaded first.", "",
                "| # | Project | Category | Downloads |", "| --- | --- | --- | --- |"]
        out += [f"| {n} | {link(x, p, g)}<br><small>{g.cell(g.shorten(x['description'], 80))}</small> "
                f"| {g.SHORT_CATEGORIES.get(x['category'], '')} | {cur[x['slug']]:,} |" for n, x in enumerate(new, 1)]
        out += ["{.striped .catalog-board}", ""]
    out += ["## Most downloaded", "", "| # | Project | Category | Downloads | vs year before |", "| --- | --- | --- | --- | --- |"]
    out += [f"| {n} | {link(x, p, g)} | {g.SHORT_CATEGORIES.get(x['category'], '')} | {cur[x['slug']]:,} "
            f"| {change(cur[x['slug']], prev[x['slug']])} |" for n, x in enumerate(top, 1)]
    out += ["{.striped .catalog-board}", ""]
    if g.usage.load(g):
        out += g.usage.report_section(projects, g.usage.load(g), g)
    out += ["---", "", REPORT_NOTE, ""]
    return "\n".join(out)


def reports_index(monthly: list[str], yearly: list[str]) -> str:
    lines = ["---", 'seo_title: "MkDocs plugin reports"',
             'description: "Monthly and yearly reports on the MkDocs plugin ecosystem: what is used most, what is rising, what is new."',
             "---", "", "# Reports", "",
             "What moved in the MkDocs ecosystem, written from the catalog's data every week.", ""]
    if yearly:
        lines += ["## Yearly", "", *[f"- [MkDocs Rising Stars {y}](reports/{y}.md)" for y in yearly], ""]
    lines += ["## Monthly", "", *[f"- [{month_name(m)}](reports/{m}.md)" for m in monthly], ""]
    return "\n".join(lines)


# catalog.json -----------------------------------------------------------------


def catalog_json(projects: list[dict], categories: dict, data_date: str, g) -> str:
    items = []
    for n, p in enumerate(projects, 1):
        r = p["replacement"]
        items.append({
            "name": p["name"], "rank": n, "category": p["category"], "category_title": categories[p["category"]],
            "category_rank": p["category_rank"], "type": p["type"], "description": p["description"],
            "url": f"{g.SITE_URL}plugins/{p['slug']}/", "pypi": p["pypi"] or None, "repository": p["source"] or None,
            "homepage": p["homepage"] or None, "license": p["license"] or None,
            "downloads_last_month": p["downloads"] or None, "downloads_change_3_months": (
                round(p["growth"], 3) if p["growth"] is not None else None),
            "stars": p["stars"] or None, "contributors": p["contributors"] or None, "dependents": p["dependents"] or None,
            "latest_release": p["release"] or None,
            "latest_release_date": f"{p['release_date']:%Y-%m-%d}" if p["release_date"] else None,
            "last_commit": f"{p['last_commit']:%Y-%m-%d}" if p["last_commit"] else None,
            "maintenance": p["health"], "works_on": dict(p["compat"]),
            "plugins": p["plugins"] or None, "theme": p["theme"] or None, "markdown_extensions": p["extensions"] or None,
            "replaced_by": (r["project"]["name"] if r and r["project"] else (r["builtin"] if r else None)),
            "badge": f"{g.SITE_URL}badge/{p['slug']}.svg",
            "used_by_repos": p["usage"]["repos"] if p.get("usage") else None,
            "notable_users": [r for r, _ in p["usage"]["notable"]] if p.get("usage") else None,
            "usage_badge": f"{g.SITE_URL}badge/{p['slug']}-usage.svg" if p.get("usage") else None,
            **g.healthscore.json_fields(p, g),
        })
    return json.dumps({
        "name": "MkDocs Catalog", "url": g.SITE_URL, "updated": data_date, "license": "CC-BY-SA-4.0",
        "works_on_states": g.STATE_TEXT, "engines": {e: info["name"] for e, info in g.ENGINES.items()},
        "projects": items,
    }, ensure_ascii=False, indent=1) + "\n"


# Everything -------------------------------------------------------------------


def compare_index(duels: list[tuple[dict, dict, dict]], g) -> str:
    lines = ["---", 'seo_title: "Compare MkDocs plugins"',
             'description: "The most used MkDocs plugins and themes of each need, compared two at a time: downloads, '
             'trends, maintenance and engine support."', "---", "", "# Compare", "",
             "The most used projects of each need, two at a time.", ""]
    last = None
    for case, a, b in duels:
        if case is not last:
            lines += ["", f"## {case['what'][0].upper() + case['what'][1:]}", ""]
            last = case
        lines.append(f"- [{g.cell(a['name'])} vs {g.cell(b['name'])}](compare/{compare_slug(a, b)}.md)")
    return "\n".join(lines) + "\n"


def write_all(projects: list[dict], categories: dict, data_date: str, meta: dict, g) -> dict[str, list[tuple[str, str]]]:
    """Write the pages above. Returns, per project slug, its comparison pages as (title, path).

    Each page is written twice: Markdown here, and the store HTML readers see from
    boards.py (see storefront.py and hooks.py).
    """
    import boards
    import storefront

    def both(path: str, markdown: str, store: str) -> None:
        g.write(f"{path}.md", g.with_store(markdown, f"{path}.html"))
        storefront.write(f"{path}.html", store)

    year = int(data_date[:4])
    cases = []
    for case in g.read_data("use-cases.yaml") or []:
        items = select(projects, case, g)
        if items:
            cases.append((case, items))
            both(f"best/{case['slug']}", use_case_page(case, items, year, data_date, g),
                 boards.use_case_page(case, items, year, data_date, meta, g))
    if cases:
        both("best", best_index(cases, year, g), boards.best_index(cases, year, g))

    compares: dict[str, list[tuple[str, str]]] = {}
    duels, done = [], set()
    for case, items in cases:
        for a, b in pairs(items, g):
            slug = compare_slug(a, b)
            if slug not in done:
                done.add(slug)
                duels.append((case, a, b))
    for case, a, b in duels:
        slug = compare_slug(a, b)
        others = [(x, y) for c, x, y in duels if c is case and (x, y) != (a, b)]
        both(f"compare/{slug}", compare_page(a, b, case, year, data_date, meta, g),
             boards.compare_page(a, b, case, year, data_date, meta, g, others))
        compares.setdefault(a["slug"], []).append((f"{a['name']} vs {b['name']}", f"compare/{slug}.md"))
        compares.setdefault(b["slug"], []).append((f"{a['name']} vs {b['name']}", f"compare/{slug}.md"))
    if duels:
        both("compare", compare_index(duels, g), boards.compare_index(duels, g))

    months = meta["trends"].get("months", [])
    monthly, yearly = [], []
    first = max(1, len(months) - REPORT_MONTHS)
    for i in range(first, len(months)):
        both(f"reports/{months[i]}", monthly_report(months, i, projects, g),
             boards.monthly_report(months, i, projects, g, first))
        monthly.insert(0, months[i])
    for year_ in sorted({m[:4] for m in months}, reverse=True):
        complete = f"{year_}-12" in months
        draft = os.environ.get("CATALOG_DRAFT_YEAR") == year_
        if complete or draft:
            page = yearly_report(months, year_, projects, g, draft=not complete)
            if page:
                both(f"reports/{year_}", page, boards.yearly_report(months, year_, projects, g, draft=not complete))
                if complete:
                    yearly.append(year_)
    if monthly:
        both("reports", reports_index(monthly, yearly), boards.reports_index(monthly, yearly, months, projects, g))

    (g.DOCS / "catalog.json").write_text(catalog_json(projects, categories, data_date, g), encoding="utf-8")
    return compares

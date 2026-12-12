"""Write the weekly digest: the notes of each weekly GitHub release.

``generate.py --digest PATH`` calls :func:`write` with the same data as the
website, and compares it with the week before (the second newest
``history/*_projects.csv``): new projects, projects that moved into the top 5
of their category, and the fastest risers. Every link goes to the website.
The MkDocs NG team's own projects are never named in the lists.
"""

from __future__ import annotations

import csv
from pathlib import Path

import guides

SITE = "https://catalog.mkdocs-ng.org/"
REPO = "https://github.com/mkdocs-ng/catalog"
TOP = 5
MAX_NEW = 15
MAX_RISING = 5


def previous_ranks(path: Path | None, category_of, g) -> tuple[dict[str, int], set[str]]:
    """Each project's place in its category in an older CSV, and the names it lists."""
    if not path:
        return {}, set()
    with path.open(encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r.get("show", "True") == "True"]
    rows.sort(key=lambda r: (-g.as_number(r.get("projectrank", "")), -g.as_number(r.get("star_count", "")),
                             r["name"].lower()))
    ranks, counts = {}, {}
    for r in rows:
        category = category_of(r)
        counts[category] = counts.get(category, 0) + 1
        ranks[r["name"]] = counts[category]
    return ranks, {r["name"] for r in rows}


def link(p: dict, g) -> str:
    return f"[{g.cell(p['name'])}]({SITE}plugins/{p['slug']}/)"


def render(projects: list[dict], categories: dict, g, data_date: str, previous: Path | None, category_of) -> str:
    own = lambda p: guides.own(p, g)  # noqa: E731
    short = {k: v.split(" (")[0] for k, v in categories.items()}
    old_ranks, old_names = previous_ranks(previous, category_of, g)
    new = [p for p in projects if p["new"] or (old_names and p["name"] not in old_names)]
    new.sort(key=lambda p: (-p["rank"], p["name"].lower()))  # the strongest first, as only MAX_NEW are named
    climbed = [p for p in projects if not own(p) and p["category_rank"] <= TOP and p["name"] in old_ranks
               and old_ranks[p["name"]] > TOP]
    # The home page's bar (RISING_HOME_MIN), so a jump from a few hundred downloads doesn't lead.
    up = [p for p in g.rising(projects, g.RISING_HOME_MIN) if not own(p)][:MAX_RISING]
    removed = sorted(old_names - {p["name"] for p in projects}, key=str.lower) if old_names else []

    out = [
        f"**{len(projects)} projects** in {sum(1 for k in categories if any(p['category'] == k for p in projects))} "
        f"categories, data from {data_date}. Browse them at **[catalog.mkdocs-ng.org]({SITE})**.",
        "",
    ]
    if new:
        out += [f"## New this week ({len(new)})", ""]
        for p in new[:MAX_NEW]:
            desc = g.cell(g.shorten(p["description"], 90))
            out.append(f"- {link(p, g)} · {short.get(p['category'], 'Others')}" + (f": {desc}" if desc else ""))
        if len(new) > MAX_NEW:
            out.append(f"- and {len(new) - MAX_NEW} more on the [website]({SITE}all/)")
        out.append("")
    if climbed:
        out += [f"## Into the top {TOP} of their category", ""]
        for p in climbed:
            out.append(f"- {link(p, g)}: #{p['category_rank']} in {short.get(p['category'], 'Others')}, "
                       f"up from #{old_ranks[p['name']]}")
        out.append("")
    if up:
        out += ["## Rising", "", "PyPI downloads in the last 30 days compared with three months earlier.", ""]
        for p in up:
            out.append(f"- {link(p, g)} · {short.get(p['category'], 'Others')}: {g.growth_text(p, html_tags=False)}")
        out += ["", f"[All rising projects →]({SITE}rising/)", ""]
    if not (new or climbed or up):
        out += ["No new projects or big moves this week.", ""]
    if removed:
        names = ", ".join(removed[:10]) + (f" and {len(removed) - 10} more" if len(removed) > 10 else "")
        out += [f"Left the catalog (removed or renamed): {names}.", ""]
    out += [
        "---",
        "",
        f"The data for every project is in [history/{data_date}_projects.csv]({REPO}/blob/main/history/"
        f"{data_date}_projects.csv) and [catalog.json]({SITE}catalog.json). "
        f"Monthly reports: [catalog.mkdocs-ng.org/reports]({SITE}reports/).",
        "",
    ]
    return "\n".join(out)


def write(path: Path, projects: list[dict], categories: dict, g, data_date: str, category_of) -> None:
    files = sorted((g.ROOT / "history").glob("*_projects.csv"))
    previous = files[-2] if len(files) > 1 else None
    path.write_text(render(projects, categories, g, data_date, previous, category_of), encoding="utf-8")

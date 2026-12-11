"""Pages and sections built from data/usage.json: which projects public MkDocs sites use.

``.github/scripts/scan_usage.py`` reads every public ``mkdocs.yml`` that GitHub
code search finds and counts, per catalog project, the repositories whose
config turns it on. This module turns that into:

- a "Used by" section on each project page (count, notable users, the projects
  most often used next to it);
- ``most-used.md``: the usage leaderboard and the most common plugin pairs;
- ``badge/<name>-usage.svg`` and ``.json``: a "used by N repos" README badge;
- a few lines for the home page, category pages, reports and catalog.json.

MkDocs NG's own projects are not in the data at all (the scan leaves them out).
generate.py passes itself in as ``g`` for its helpers.
"""

from __future__ import annotations

import html
import json

MIN_REPOS = 3  # fewer than this and a project shows no usage numbers
LEADERBOARD = 100
PAIRS = 25
GAIN_DAYS = 25  # compare with the scan at least this many days earlier for "growing"


def load(g) -> dict:
    data = g.read_data("usage.json") or {}
    return data if data.get("projects") else {}


def entry(p: dict, usage: dict, g) -> dict | None:
    if not usage or not p["pypi"]:
        return None
    e = usage["projects"].get(g.normalize(p["pypi"]))
    return e if e and e["repos"] >= MIN_REPOS else None


def repos_text(n: int, g) -> str:
    return f"{g.short_number(n) if n >= 10000 else f'{n:,}'} repos"


def stars_text(n: int, g) -> str:
    return f"★ {g.short_number(n) if n >= 1000 else n}"


def user_chip(repo: str, stars: int | None, g) -> str:
    owner = repo.split("/")[0]
    star = f" <small>{stars_text(stars, g)}</small>" if stars is not None else ""
    return (f'<a class="catalog-user" href="https://github.com/{repo}">'
            f'<img src="https://github.com/{owner}.png?size=40" alt="" width="18" height="18" loading="lazy">'
            f"{html.escape(repo)}{star}</a>")


def user_chips(e: dict, limit: int, g, stars: bool = False) -> str:
    return '<span class="catalog-users">' + "".join(
        user_chip(repo, n if stars else None, g) for repo, n in e["notable"][:limit]) + "</span>"


def share_bar(n: int, top: int, total: int, g) -> str:
    """The repository count with a bar scaled to the table's leader."""
    width = max(2, round(n / top * 100)) if top else 0
    return (f'<span class="catalog-share" title="{n / total * 100:.1f}% of {total:,} MkDocs sites">'
            f'<i style="width:{width}%"></i></span>{repos_text(n, g)}')


def old_counts(usage: dict) -> tuple[str, dict[str, int]] | None:
    """The newest earlier scan at least GAIN_DAYS old, for growth numbers."""
    history = usage.get("history") or {}
    newest = usage.get("updated", "")
    older = [d for d in sorted(history) if d < newest and _days(d, newest) >= GAIN_DAYS]
    if not older:
        return None
    return older[-1], history[older[-1]]["projects"]


def _days(a: str, b: str) -> int:
    from datetime import date

    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def gains(projects: list[dict], usage: dict, g) -> list[tuple[dict, int, int]]:
    """(project, repos now, repos gained) for the projects whose use grew most since an older scan."""
    old = old_counts(usage)
    if not old:
        return []
    _, before = old
    out = []
    for p in projects:
        e = p.get("usage")
        if e and g.normalize(p["pypi"]) in before:
            gained = e["repos"] - before[g.normalize(p["pypi"])]
            if gained > 0:
                out.append((p, e["repos"], gained))
    return sorted(out, key=lambda x: -x[2])


def section(p: dict, usage: dict, by_pypi: dict, g) -> list[str]:
    """The "Used by" section of a project page."""
    e = p.get("usage")
    if not e:
        return []
    share = e["repos"] / usage["repos"] * 100
    share_text = f"{share:.1f}%" if share >= 0.1 else "under 0.1%"
    out = [
        "## Used by",
        "",
        f"**{e['repos']:,}** public GitHub repositories turn on {g.text(p['name'])} in their `mkdocs.yml`, "
        f"{share_text} of the {usage['repos']:,} MkDocs sites found.",
        "",
    ]
    if e["notable"]:
        out += ["Among them:", "", f'<p class="catalog-notable">{user_chips(e, len(e["notable"]), g, stars=True)}</p>', ""]
    companions = []
    for other, n in e["with"]:
        q = by_pypi.get(other)
        if q:
            companions.append(f"[{g.cell(q['name'])}]({q['slug']}.md) ({round(n / e['repos'] * 100)}%)")
    if companions:
        out += [f"Often used with: {', '.join(companions)}.", ""]
    out += [f"<small>From a scan of public `mkdocs.yml` files on {usage['updated']}. "
            "[How it's counted](../most-used.md#how-its-counted).</small>", ""]
    return out


def badge_message(p: dict, g) -> str:
    return f"used by {repos_text(p['usage']['repos'], g)}"


def write_badges(projects: list[dict], g) -> int:
    n = 0
    for p in projects:
        if not p.get("usage"):
            continue
        message = repos_text(p["usage"]["repos"], g)
        g.write(f"badge/{p['slug']}-usage.svg", g.badge_svg("used by", message))
        g.write(f"badge/{p['slug']}-usage.json",
                json.dumps({"schemaVersion": 1, "label": "used by", "message": message, "color": "0061fe"}) + "\n")
        n += 1
    return n


def badge_lines(p: dict, g) -> list[str]:
    """The usage badge's part of a project page's Badge section."""
    if not p.get("usage"):
        return []
    image = f"{g.SITE_URL}badge/{p['slug']}-usage.svg"
    page = f"{g.SITE_URL}plugins/{p['slug']}/"
    alt = f"Used by {repos_text(p['usage']['repos'], g)}"
    return [
        "Or show how many MkDocs sites use it:",
        "",
        f'<p class="catalog-badge"><img src="../../badge/{p["slug"]}-usage.svg" alt="{alt}"></p>',
        "",
        "```markdown",
        f"[![{alt}]({image})]({page}#used-by)",
        "```",
        "",
    ]


def leaderboard_rows(items: list[dict], prefix: str, g, limit: int, users: int = 3, total: int = 0) -> list[str]:
    rows = ["| # | Project | Category | Used by | Notable users |", "| --- | --- | --- | --- | --- |"]
    top = items[0]["usage"]["repos"] if items else 0
    for n, p in enumerate(items[:limit], 1):
        e = p["usage"]
        rows.append(
            f"| {n} | [{g.cell(p['name'])}]({prefix}{p['slug']}.md) | {g.SHORT_CATEGORIES.get(p['category'], '')} "
            f"| {share_bar(e['repos'], top, total, g)} | {user_chips(e, users, g)} |"
        )
    return rows + ["{.striped .compact .catalog-board .catalog-used}"]


def ranked(projects: list[dict]) -> list[dict]:
    return sorted((p for p in projects if p.get("usage")), key=lambda p: (-p["usage"]["repos"], p["name"].lower()))


def page(projects: list[dict], usage: dict, by_pypi: dict, g) -> str:
    items = ranked(projects)
    plugins_only = {g.normalize(p["pypi"]) for p in projects if p.get("usage") and p["type"] == "plugin"}
    pairs = [(by_pypi[a], by_pypi[b], n) for a, b, n in usage.get("pairs", [])
             if a in plugins_only and b in plugins_only and a in by_pypi and b in by_pypi][:PAIRS]
    themes = [p for p in items if p["type"] == "theme"]
    up = gains(projects, usage, g)
    schema = {
        "@type": "ItemList", "name": "Most used MkDocs plugins, themes and extensions", "dateModified": usage["updated"],
        "numberOfItems": min(len(items), LEADERBOARD), "itemListOrder": "https://schema.org/ItemListOrderDescending",
        "itemListElement": [{"@type": "ListItem", "position": n, "name": p["name"], "url": f"{g.SITE_URL}plugins/{p['slug']}/"}
                            for n, p in enumerate(items[:LEADERBOARD], 1)],
    }
    out = [
        "---",
        'seo_title: "Most used MkDocs plugins and themes on GitHub"',
        f"description: The MkDocs plugins, themes and Markdown extensions that {usage['repos']:,} public MkDocs sites "
        "on GitHub actually turn on, who uses them, and which plugins go together.",
        "layout: wide",
        g.guides.schema_line(schema),
        "---",
        "",
        "# Most used",
        "",
        f"What {usage['repos']:,} public MkDocs sites on GitHub turn on in their `mkdocs.yml`: "
        "the count of repositories that use each project, and some of the best known among them. "
        f"Scanned {usage['updated']}, every week.",
        "",
        *leaderboard_rows(items, "plugins/", g, LEADERBOARD, total=usage["repos"]),
        "",
    ]
    if up:
        old_date, _ = old_counts(usage)
        out += ["## Growing", "", f"The most new repositories since the scan of {old_date}.", "",
                "| Project | Category | Used by | New repos |", "| --- | --- | --- | --- |"]
        out += [f"| [{g.cell(p['name'])}](plugins/{p['slug']}.md) | {g.SHORT_CATEGORIES.get(p['category'], '')} "
                f"| {repos_text(n, g)} | +{gained:,} |" for p, n, gained in up[:15]]
        out += ["{.striped .compact .catalog-board}", ""]
    if pairs:
        out += ["## Used together", "", "The plugins that most often appear in the same `mkdocs.yml`.", "",
                "| # | Plugins | Repos |", "| --- | --- | --- |"]
        out += [f"| {n} | [{g.cell(a['name'])}](plugins/{a['slug']}.md) + [{g.cell(b['name'])}](plugins/{b['slug']}.md) "
                f"| {k:,} |" for n, (a, b, k) in enumerate(pairs, 1)]
        out += ["{.striped .compact .catalog-board}", ""]
    if themes:
        out += ["## Themes", "", "| # | Theme | Used by | Notable users |", "| --- | --- | --- | --- |"]
        out += [f"| {n} | [{g.cell(p['name'])}](plugins/{p['slug']}.md) "
                f"| {share_bar(p['usage']['repos'], themes[0]['usage']['repos'], usage['repos'], g)} "
                f"| {user_chips(p['usage'], 3, g)} |" for n, p in enumerate(themes[:15], 1)]
        out += ["{.striped .compact .catalog-board .catalog-used}", ""]
    complete = "" if usage.get("complete", True) else " This week's search stopped early, so the numbers are a little low."
    out += [
        "## How it's counted",
        "",
        "Every week the catalog asks GitHub code search for all `mkdocs.yml` files on the default branch of public "
        "repositories (forks are left out), reads each one, and matches its theme, `plugins` and "
        "`markdown_extensions` to the projects in the catalog. A repository counts once however many `mkdocs.yml` "
        "files it has, and a project's own repository doesn't count. Notable users are the most starred of them. "
        "Private sites, sites outside GitHub and configs that are generated at build time aren't seen, so these "
        f"numbers are a floor, not a total.{complete} The data is in "
        f"[`data/usage.json`]({g.REPO}/blob/main/data/usage.json).",
        "",
        "Every project page has a **used by** badge for READMEs, next to the rank badge.",
        "",
    ]
    return "\n".join(out)


def category_line(items: list[dict], g) -> str:
    used = ranked(items)[:3]
    if not used:
        return ""
    return " Most used on GitHub: " + ", ".join(
        f"[{g.cell(p['name'])}](../plugins/{p['slug']}.md) ({repos_text(p['usage']['repos'], g)})" for p in used
    ) + "."


def report_section(projects: list[dict], usage: dict, g, prefix: str = "../plugins/") -> list[str]:
    """Most used and fastest adopted, for the newest monthly report and the yearly one."""
    own = g.guides.own
    items = [p for p in ranked(projects) if not own(p, g)]
    if not items:
        return []
    out = ["## Most used on GitHub", "",
           f"Repositories that turn the project on in their `mkdocs.yml`, from the scan of {usage['updated']} "
           f"([all of them](../most-used.md)).", "", *leaderboard_rows(items, prefix, g, 10, users=2, total=usage["repos"]), ""]
    up = [x for x in gains(projects, usage, g) if not own(x[0], g)]
    if up:
        old_date, _ = old_counts(usage)
        out += [f"Most new users since {old_date}: " + ", ".join(
            f"[{g.cell(p['name'])}]({prefix}{p['slug']}.md) (+{gained:,})" for p, _, gained in up[:5]) + ".", ""]
    return out


def home_section(projects: list[dict], usage: dict, g) -> dict | None:
    items = ranked(projects)
    if not items:
        return None
    return {
        "type": "markdown",
        "class": "catalog-wide catalog-top",
        "title": "Most used",
        "text": f"What {usage['repos']:,} public MkDocs sites on GitHub turn on in their mkdocs.yml.",
        "markdown": "\n".join(leaderboard_rows(items, "plugins/", g, 10, total=usage["repos"])),
        "actions": [{"text": "Most used projects", "link": "most-used.md", "icon": "users", "primary": True}],
    }

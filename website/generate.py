"""Generate the catalog website's Markdown pages.

Reads the newest ``history/*_projects.csv`` (written by .github/scripts/collect.py every week) and
``projects.yaml`` (for categories and labels), and writes into ``website/docs/``,
next to the files from ``website/static/``:

- ``plugins/<name>.md``: one page per project, with install and config snippets;
- ``categories/<key>.md``: one summary table per category;
- ``all.md``: every project in one table, with filters (``static/js/catalog.js``);
- ``compatibility.md``: which projects build on MkDocs 1.6.1, MkDocs NG,
  ProperDocs and Zensical;
- ``rising.md``: the projects whose downloads grow fastest;
- ``badge/<name>.svg`` and ``.json``: rank badges for READMEs, and
  ``badge/<name>-usage.svg`` and ``.json``: "used by N repos" badges;
- ``most-used.md``: what public MkDocs sites on GitHub turn on (``usage.py``);
- ``health.md`` and ``badge/<name>-health.svg``: the health scores (``healthscore.py``);
- ``ng-tested.md`` and the home page.

It also reads ``data/``: ``trends.json`` (download history, from
``.github/scripts/fetch_trends.py``), ``compat.json`` (the weekly build test,
from ``.github/scripts/compat_test.py``), ``zensical.json`` (from
``.github/scripts/fetch_zensical.py``), ``usage.json`` (from
``.github/scripts/scan_usage.py``), ``health.json`` (from
``.github/scripts/fetch_health.py``) and ``replacements.yaml``. Any of them
may be missing; the pages then leave that part out.

The pages readers see (home, All projects, categories and project pages) are
card grids and app-style pages from ``storefront.py``; the Markdown written here
stays plain text and tables for ``llms.txt`` and text readers (see hooks.py).

Run it before ``mkdocs build``:

    python website/generate.py && mkdocs build -f website/mkdocs.yml

``python website/generate.py --readme`` writes only the repository's README.md
(see ``readme.py``), and ``--digest PATH`` only the weekly release notes (see
``digest.py``); the weekly update runs both.
"""

from __future__ import annotations

import ast
import csv
import html
import json
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

import yaml

import digest
import guides
import healthscore
import readme
import boards
import storefront
import usage
from markdown.extensions.toc import slugify, unique

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
SITE_URL = "https://catalog.mkdocs-ng.org/"
DOCS = Path(__file__).resolve().parent / "docs"
STATIC = Path(__file__).resolve().parent / "static"
REPO = "https://github.com/mkdocs-ng/catalog"
COMPAT_URL = "https://github.com/mkdocs-ng/mkdocs/actions/workflows/compat.yml"
CASES_URL = "https://github.com/mkdocs-ng/mkdocs/blob/main/compat/cases.yaml"
NG_ISSUE_URL = "https://github.com/mkdocs-ng/mkdocs/issues/new?template=bug_report.yml&title="
INACTIVE_DAYS = 365
UNMAINTAINED_DAYS = 730
# A project needs this many downloads in the last 30 days to be "rising", so a
# jump from 50 to 200 doesn't top the list.
RISING_MIN = 2000
RISING_HOME_MIN = 10000
MAX_EXTENSIONS = 8
MAX_ALTERNATIVES = 5
SHORT_DESCRIPTION = 110

ICONS = {
    "theming": "palette",
    "api-docs": "code",
    "blogging": "pen-line",
    "charts": "chart-column",
    "media": "image",
    "notebooks": "notebook-pen",
    "code-exec-templating": "braces",
    "versions-repos": "layers",
    "seo-social": "megaphone",
    "git-info": "git-branch",
    "html-css": "paintbrush",
    "ai-llm": "sparkles",
    "integrations": "plug",
    "i18n-l10n": "languages",
    "links-refs": "link",
    "markdown": "puzzle",
    "nav-pages": "compass",
    "quality": "circle-check",
    "search-toc": "search",
    "site-conversion": "file-output",
    "site-management": "hammer",
    "snippets-include": "files",
}

# A project's main type, from its labels. A theme that also ships plugins is a theme.
TYPES = {"theme": "Theme", "plugin": "Plugin", "markdown": "Markdown extension", "project": "Other"}

# Category names short enough for a badge.
SHORT_CATEGORIES = {
    "theming": "Theming",
    "api-docs": "API docs",
    "blogging": "Blogging",
    "charts": "Diagrams",
    "media": "Images & media",
    "notebooks": "Notebooks",
    "code-exec-templating": "Templating",
    "versions-repos": "Versioning",
    "seo-social": "SEO",
    "git-info": "Git info",
    "html-css": "HTML & CSS",
    "ai-llm": "AI & LLMs",
    "integrations": "Integrations",
    "i18n-l10n": "i18n",
    "links-refs": "Links & refs",
    "markdown": "Markdown",
    "nav-pages": "Navigation",
    "quality": "Quality checks",
    "search-toc": "Search & TOC",
    "site-conversion": "PDF & export",
    "site-management": "Build tooling",
    "snippets-include": "Includes",
    "other": "Others",
}

# The engines a project is checked on, baseline first. `short` labels the
# compact chips in tables.
ENGINES = {
    "mkdocs": {"name": "MkDocs 1.6.1", "short": "1.6", "url": "https://pypi.org/project/mkdocs/1.6.1/"},
    "ng": {"name": "MkDocs NG", "short": "NG", "url": "https://mkdocs-ng.org/"},
    "properdocs": {"name": "ProperDocs", "short": "PD", "url": "https://properdocs.org/"},
    "zensical": {"name": "Zensical", "short": "Zen", "url": "https://zensical.org/"},
}
# Compatibility states: pass and native work, fail and unsupported don't,
# none means the catalog has no answer.
STATE_TEXT = {
    "pass": "Builds",
    "fail": "Build fails",
    "conflict": "Can't be installed together",
    "native": "Built-in replacement",
    "partial": "Some of its plugins have built-in replacements",
    "planned": "Not supported yet; planned",
    "unsupported": "Not supported",
    "none": "Not tested",
}
STATE_CLASS = {
    "pass": "ok", "native": "ok", "partial": "part", "planned": "no",
    "fail": "no", "conflict": "no", "unsupported": "no", "none": "na",
}


def as_list(value) -> list[str]:
    """CSV cells hold a plain name or a Python list literal; YAML holds a string or a list."""
    if not value:
        return []
    if isinstance(value, list):
        return [str(v) for v in value]
    if value.startswith("["):
        return [str(v) for v in ast.literal_eval(value)]
    return [value]


def as_number(value: str) -> int:
    return int(float(value)) if value else 0


def as_date(value: str) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value[:19]).replace(tzinfo=timezone.utc)


def short_number(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}".removesuffix(".0") + "M"
    if n >= 10_000:
        return f"{n / 1000:.0f}k"
    if n >= 1000:
        return f"{n / 1000:.1f}".removesuffix(".0") + "k"
    return str(n)


def plain_title(title: str) -> str:
    """Drop the emoji the README uses in front of category titles."""
    first, _, rest = title.partition(" ")
    return rest if rest and not first.isascii() else title


def text(value: str) -> str:
    """Keep descriptions from injecting HTML into the page."""
    return html.escape(" ".join(value.split()), quote=False)


# "mkdocs" or "markdown" as a word of its own, not part of a package, path or option
# name such as mkdocs-material, mkdocs.yml or `markdown_extensions`.
_PROPER = re.compile(r"(?<![\w./`-])(mkdocs|markdown)(?![\w/`-]|\.\w)", re.I)
_PROPER_NAME = {"mkdocs": "MkDocs", "markdown": "Markdown"}


def tidy(value: str) -> str:
    """A description as the cards show it: one sentence style for upstream text.

    Repository descriptions spell MkDocs five ways, start in lower case, end with or
    without a full stop, or were cut with "..". The words stay the author's.
    """
    value = " ".join(value.split())
    if not value:
        return value
    value = _PROPER.sub(lambda m: _PROPER_NAME[m.group(1).lower()], value)
    value = re.sub(r"\.{2,}$", "…", value)
    if value[0].islower() and not value.startswith(("e.g", "i.e")):
        value = value[0].upper() + value[1:]
    if value[-1].isalnum() or value[-1] in ")`":
        value += "."
    return value


def cell(value: str) -> str:
    """Text that sits in a Markdown table cell."""
    return value.replace("|", "\\|")


def shorten(value: str, limit: int = SHORT_DESCRIPTION) -> str:
    if len(value) <= limit:
        return value
    return value[: limit - 1].rsplit(" ", 1)[0].rstrip(",.;:") + "…"


def main_type(labels: list[str]) -> str:
    for label in TYPES:
        if label in labels:
            return label
    return "project"


def yaml_lines() -> dict[str, int]:
    """The line of each ``- name:`` in projects.yaml, for "edit this entry" links."""
    lines = {}
    for number, line in enumerate((ROOT / "projects.yaml").read_text(encoding="utf-8").splitlines(), 1):
        match = re.match(r"- name:\s*(.+?)\s*$", line)
        if match:
            lines.setdefault(yaml.safe_load(match.group(1)), number)
    return lines


def current_categories(config: dict):
    """Look up a history row's category in projects.yaml.

    projects.yaml is the source of truth: a project moved to another category
    shows there at once, not only after the next weekly data update. Rows are
    matched by name, then PyPI package, then GitHub repository (several
    entries can share one package, like the Publisher for MkDocs plugins).
    """
    by_key: dict[str, str] = {}
    for p in config["projects"]:
        for key in (p.get("name"), p.get("pypi_id"), p.get("github_id")):
            if key:
                by_key.setdefault(str(key).lower(), p.get("category", ""))

    def category_of(row: dict) -> str:
        for key in (row.get("name"), row.get("pypi_id"), row.get("github_id")):
            if key and key.lower() in by_key:
                return by_key[key.lower()]
        return row.get("category", "")

    return category_of


def yaml_descriptions(config: dict):
    """Descriptions written in projects.yaml, looked up like categories.

    The weekly collection takes a project's description from projects.yaml when it
    has one, else from GitHub; this shows a newly written one at once, not only after the next
    weekly data update.
    """
    by_key: dict[str, str] = {}
    for p in config["projects"]:
        if p.get("description"):
            for key in (p.get("name"), p.get("pypi_id"), p.get("github_id")):
                if key:
                    by_key.setdefault(str(key).lower(), str(p["description"]))

    def description_of(row: dict) -> str:
        for key in (row.get("name"), row.get("pypi_id"), row.get("github_id")):
            if key and key.lower() in by_key:
                return by_key[key.lower()]
        return row.get("description", "")

    return description_of


def load():
    config = yaml.safe_load((ROOT / "projects.yaml").read_text(encoding="utf-8"))
    labels = {p["name"]: as_list(p.get("labels")) for p in config["projects"]}
    claims = {p["name"]: (as_list(p.get("maintainers")), str(p.get("notes") or "").strip())
              for p in config["projects"] if p.get("maintainers")}
    categories = {c["category"]: plain_title(c["title"]) for c in config["categories"]}
    lines = yaml_lines()
    category_of = current_categories(config)
    description_of = yaml_descriptions(config)

    csv_path = sorted((ROOT / "history").glob("*_projects.csv"))[-1]
    data_date = csv_path.name.split("_")[0]
    with csv_path.open(encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r.get("show", "True") == "True"]

    # A project renamed in projects.yaml keeps its old name in the history CSV
    # until the next weekly update: find it by package or repository instead.
    names = {p["name"] for p in config["projects"]}
    renamed = {}
    for p in config["projects"]:
        for key in (p.get("pypi_id"), p.get("github_id")):
            if key:
                renamed.setdefault(str(key).lower(), p["name"])
    for row in rows:
        if row["name"] not in names:
            for key in (row.get("pypi_id"), row.get("github_id")):
                if key and key.lower() in renamed:
                    row["name"] = renamed[key.lower()]
                    break

    projects = []
    for row in rows:
        project_labels = labels.get(row["name"]) or as_list(row.get("labels", ""))
        projects.append(
            {
                "name": row["name"],
                "description": text(tidy(description_of(row))),
                "category": category if (category := category_of(row)) in categories else "other",
                "type": main_type(project_labels),
                "pypi": row.get("pypi_id", ""),
                "github": row.get("github_url", ""),
                **source_info(row),
                "homepage": row.get("homepage", ""),
                "license": row.get("license", ""),
                "theme": row.get("mkdocs_theme", ""),
                "plugins": as_list(row.get("mkdocs_plugin", "")),
                "extensions": as_list(row.get("markdown_extension", "")),
                "stars": as_number(row.get("star_count", "")),
                "downloads": as_number(row.get("monthly_downloads", "")),
                "dependents": as_number(row.get("dependent_project_count", "")),
                "contributors": as_number(row.get("contributor_count", "")),
                # For the health score (healthscore.py).
                "recent_commits": as_number(row.get("recent_commit_count", "")),
                "open_issues": as_number(row.get("open_issue_count", "")),
                "closed_issues": as_number(row.get("closed_issue_count", "")),
                "archived": {"True": True, "False": False}.get(row.get("archived", "")),
                "rank": as_number(row.get("projectrank", "")),
                "release": row.get("latest_stable_release_number", ""),
                "release_date": as_date(row.get("latest_stable_release_published_at", "")),
                "last_commit": as_date(row.get("last_commit_pushed_at", "")),
                "avatar": row.get("avatar_url", ""),
                "new": row.get("new_addition", "") == "True",
                "tested": "ng-tested" in project_labels,
                "line": lines.get(row["name"]),
                "maintainers": claims.get(row["name"], ([], ""))[0],
                "notes": claims.get(row["name"], ([], ""))[1],
            }
        )
    if any(p["category"] == "other" for p in projects):
        categories["other"] = "Others"
    projects.sort(key=lambda p: (-p["rank"], -p["stars"], p["name"].lower()))

    used: set[str] = set()
    for p in projects:
        p["slug"] = unique(slugify(p["pypi"] or p["name"], "-") or "project", used)
        used.add(p["slug"])
        # The category as the cards and chips name it, for lists that have the room.
        p["category_name"] = categories[p["category"]].split(" (")[0]
    return categories, projects, data_date, category_of


FORGES = {"github.com": "GitHub", "gitlab.com": "GitLab", "codeberg.org": "Codeberg"}


def source_info(row: dict) -> dict:
    """Where the code lives, on any forge: its URL, the forge's name and the owner's name."""
    url = row.get("github_url") or row.get("gitlab_url") or row.get("source_url") or ""
    host = urlsplit(url).netloc.lower().removeprefix("www.")
    path = urlsplit(url).path.strip("/").split("/")
    forge = FORGES.get(host) or ("GitLab" if "gitlab" in host or row.get("gitlab_url") else host)
    return {"source": url, "forge": forge if url else "", "owner": path[0] if url and path[0] else ""}


def normalize(name: str) -> str:
    """PEP 503 name: how ClickPy and the compatibility test key projects."""
    return re.sub(r"[-_.]+", "-", name).lower()


def read_data(name: str):
    path = DATA / name
    if not path.exists():
        return {}
    if path.suffix == ".json":
        return json.loads(path.read_text(encoding="utf-8"))
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def compat_states(p: dict, compat: dict, zensical: dict) -> dict[str, str]:
    """Each engine's state for a project; see STATE_TEXT."""
    states = dict.fromkeys(ENGINES, "none")
    key = normalize(p["pypi"]) if p["pypi"] else ""
    entry = compat.get("projects", {}).get(key)
    if entry:
        results = {e: r.get("status") for e, r in entry["results"].items()}
        # A project that fails everywhere needs more setup than the test gives
        # it (an API key, options, system libraries): that's no verdict.
        if "pass" in results.values():
            for engine, status in results.items():
                states[engine] = {"pass": "pass", "fail": "fail", "error": "conflict"}.get(status, "none")
    if p["tested"]:
        # The hand-written case in mkdocs-ng/mkdocs passes on MkDocs NG.
        states["ng"] = "pass"
    z = zensical.get("projects", {}).get(key)
    if z:
        states["zensical"] = z["status"]
    elif zensical and p["type"] == "plugin":
        # Zensical ignores the configuration of plugins it doesn't list.
        states["zensical"] = "unsupported"
    return states


def activity(p: dict) -> tuple[datetime | None, str]:
    """The last commit, or the last release for a project without a public repository."""
    if p["last_commit"]:
        return p["last_commit"], "commit"
    if p["release_date"] and not p["source"]:
        return p["release_date"], "release"
    return None, ""


def quiet_note(p: dict) -> str:
    """"No commits since …" (or releases) for the quiet and unmaintained notes."""
    when, kind = activity(p)
    return f"No {kind}s since {when:%Y-%m-%d}" if when else ""


def health(p: dict, now: datetime) -> str:
    when, _ = activity(p)
    if not when:
        return "unknown"
    days = (now - when).days
    if days <= INACTIVE_DAYS:
        return "active"
    return "quiet" if days <= UNMAINTAINED_DAYS else "unmaintained"


def growth_text(p: dict, html_tags: bool = True) -> str:
    """Download change over three months, as "▲ 34%"."""
    g = p.get("growth")
    if g is None:
        return ""
    pct = round(g * 100)
    if abs(pct) < 5:
        label, cls = "≈ 0%", "flat"
    elif pct > 0:
        label, cls = f"▲ {pct}%", "up"
    else:
        label, cls = f"▼ {-pct}%", "down"
    if not html_tags:
        return label
    return f'<span class="catalog-growth catalog-growth--{cls}">{label}</span>'


def sparkline(values: list[int], width: int = 64, height: int = 18) -> str:
    """A small inline chart of monthly downloads."""
    if len(values) < 2 or max(values) == 0:
        return ""
    top = max(values)
    step = width / (len(values) - 1)
    points = " ".join(f"{i * step:.1f},{height - 1 - (v / top) * (height - 2):.1f}" for i, v in enumerate(values))
    return (
        f'<svg class="catalog-spark" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        f'aria-hidden="true"><polyline points="{points}"/></svg>'
    )


def trend_chart(months: list[str], values: list[int]) -> str:
    """Monthly downloads as an area chart, for project pages."""
    if len(values) < 2 or max(values) == 0:
        return ""
    width, height, top_pad, bottom = 640, 150, 18, 22
    top = max(values)
    plot = height - top_pad - bottom
    step = width / (len(values) - 1)
    xy = [(i * step, top_pad + plot - (v / top) * plot) for i, v in enumerate(values)]
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in xy)
    area = f"0,{top_pad + plot} {line} {width},{top_pad + plot}"
    first, last = datetime.strptime(months[0], "%Y-%m"), datetime.strptime(months[-1], "%Y-%m")
    label = f"Monthly PyPI downloads from {first:%B %Y} to {last:%B %Y}, peaking at {top:,}"
    return (
        f'<figure class="catalog-trend"><svg viewBox="0 0 {width} {height}" role="img" aria-label="{label}">'
        f'<line class="grid" x1="0" x2="{width}" y1="{top_pad}" y2="{top_pad}"/>'
        f'<line class="grid" x1="0" x2="{width}" y1="{top_pad + plot}" y2="{top_pad + plot}"/>'
        f'<polygon class="area" points="{area}"/><polyline class="line" points="{line}"/>'
        f'<circle class="dot" cx="{xy[-1][0]:.1f}" cy="{xy[-1][1]:.1f}" r="3.5"/>'
        f'<text x="0" y="12">{short_number(top)} a month</text>'
        f'<text x="0" y="{height - 4}">{first:%b %Y}</text>'
        f'<text x="{width}" y="{height - 4}" text-anchor="end">{last:%b %Y}</text>'
        "</svg></figure>"
    )


def compat_chips(states: dict[str, str]) -> str:
    """Four compact chips (MkDocs 1.6.1, NG, ProperDocs, Zensical) for tables."""
    chips = "".join(
        f'<span class="catalog-chip catalog-chip--{STATE_CLASS[states[e]]}" '
        f'title="{ENGINES[e]["name"]}: {STATE_TEXT[states[e]]}">{ENGINES[e]["short"]}</span>'
        for e in ENGINES
    )
    return f'<span class="catalog-chips">{chips}</span>'


def compat_sort_value(states: dict[str, str]) -> int:
    return sum(STATE_CLASS[s] == "ok" for s in states.values())


# Verdana advances at 11px, as shields.io measures badges. Characters not listed
# count as 7px; textLength in the SVG keeps the drawing exact anyway.
_WIDTHS = {
    **dict.fromkeys("ijl|.,:;'!", 3.1), **dict.fromkeys("frt()[]", 4.4), " ": 3.9, "-": 5.0,
    **dict.fromkeys("abcdeghknopqsuvxyz", 6.6), "m": 10.7, "w": 9.0,
    **dict.fromkeys("0123456789", 7.0), "#": 9.0, "&": 7.9, "·": 4.0,
    **dict.fromkeys("ABCDEFGHKNOPRSUVXYZ", 7.8), "I": 4.6, "J": 5.0, "L": 6.1, "M": 9.3, "Q": 8.7, "T": 6.8, "W": 10.9,
}


def _text_width(value: str) -> float:
    return sum(_WIDTHS.get(ch, 7.0) for ch in value)


def badge_svg(label: str, message: str, color: str = "#0061fe") -> str:
    """A flat shields-style badge."""
    lw, mw = round(_text_width(label)) + 12, round(_text_width(message)) + 12
    width = lw + mw
    label_e, message_e = html.escape(label), html.escape(message)

    def run(x: float, value: str, text_width: int) -> str:
        return (
            f'<text x="{x * 10:.0f}" y="150" fill="#010101" fill-opacity=".3" transform="scale(.1)" '
            f'textLength="{text_width * 10}">{value}</text>'
            f'<text x="{x * 10:.0f}" y="140" transform="scale(.1)" fill="#fff" textLength="{text_width * 10}">{value}</text>'
        )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="20" role="img" '
        f'aria-label="{label_e}: {message_e}"><title>{label_e}: {message_e}</title>'
        '<linearGradient id="s" x2="0" y2="100%"><stop offset="0" stop-color="#bbb" stop-opacity=".1"/>'
        '<stop offset="1" stop-opacity=".1"/></linearGradient>'
        f'<clipPath id="r"><rect width="{width}" height="20" rx="3" fill="#fff"/></clipPath>'
        f'<g clip-path="url(#r)"><rect width="{lw}" height="20" fill="#555"/>'
        f'<rect x="{lw}" width="{mw}" height="20" fill="{color}"/>'
        f'<rect width="{width}" height="20" fill="url(#s)"/></g>'
        '<g fill="#fff" text-anchor="middle" font-family="Verdana,Geneva,DejaVu Sans,sans-serif" '
        'text-rendering="geometricPrecision" font-size="110">'
        f"{run(lw / 2, label_e, lw - 12)}{run(lw + mw / 2, message_e, mw - 12)}</g></svg>\n"
    )


def badge_message(p: dict) -> str:
    return f"#{p['category_rank']} in {SHORT_CATEGORIES.get(p['category'], 'MkDocs')}"


def old_ranks(data_date: str, category_of) -> dict[str, int]:
    """Each project's place in its current category about four weeks before data_date."""
    target = datetime.fromisoformat(data_date) - timedelta(days=27)
    older = [p for p in sorted((ROOT / "history").glob("*_projects.csv"))
             if datetime.fromisoformat(p.name.split("_")[0]) <= target]
    if not older:
        return {}
    with older[-1].open(encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r.get("show", "True") == "True"]
    rows.sort(key=lambda r: (-as_number(r.get("projectrank", "")), -as_number(r.get("star_count", "")), r["name"].lower()))
    ranks, counts = {}, {}
    for r in rows:
        category = category_of(r)
        counts[category] = counts.get(category, 0) + 1
        ranks[r["name"]] = counts[category]
    return ranks


def rank_change(p: dict) -> str:
    """"▲ 2" when a project moved up its category in four weeks."""
    old = p.get("old_rank")
    if old is None or old == p["category_rank"]:
        return ""
    diff = old - p["category_rank"]
    cls = "up" if diff > 0 else "down"
    arrow = "▲" if diff > 0 else "▼"
    return f' <span class="catalog-move catalog-move--{cls}" title="{abs(diff)} places {"up" if diff > 0 else "down"} in four weeks">{arrow}{abs(diff)}</span>'


def enrich(projects: list[dict], data_date: str, now: datetime, category_of) -> dict:
    """Add trends, compatibility, health, ranks and replacements to each project."""
    trends = read_data("trends.json")
    compat = read_data("compat.json")
    zensical = read_data("zensical.json")
    replacements = read_data("replacements.yaml")
    used = usage.load(sys.modules[__name__])
    olds = old_ranks(data_date, category_of)
    by_pypi = {normalize(p["pypi"]): p for p in projects if p["pypi"]}

    counts: dict[str, int] = {}
    for p in projects:  # already in rank order
        counts[p["category"]] = counts.get(p["category"], 0) + 1
        p["category_rank"] = counts[p["category"]]
        p["old_rank"] = olds.get(p["name"])
        key = normalize(p["pypi"]) if p["pypi"] else ""
        t = trends.get("projects", {}).get(key, {})
        p["months"] = t.get("months", [])
        p["last30"] = t.get("last30", 0)
        p["ago90"] = t.get("ago90", 0)
        p["growth"] = (p["last30"] / p["ago90"] - 1) if p["ago90"] >= 100 else None
        p["compat"] = compat_states(p, compat, zensical)
        p["compat_entry"] = compat.get("projects", {}).get(key)
        p["zensical"] = zensical.get("projects", {}).get(key)
        p["health"] = health(p, now)
        p["usage"] = usage.entry(p, used, sys.modules[__name__])
        r = replacements.get(key) or replacements.get(p["pypi"])
        p["replacement"] = None
        if r:
            target = by_pypi.get(normalize(r.get("use", ""))) if r.get("use") else None
            p["replacement"] = {"project": target, "builtin": r.get("builtin", ""), "note": r.get("note", "")}
    scores = healthscore.enrich(projects, compat, sys.modules[__name__], now)
    return {"trends": trends, "compat": compat, "zensical": zensical, "usage": used, "by_pypi": by_pypi,
            "health": scores}


def is_active(p: dict, now: datetime) -> bool:
    when, _ = activity(p)
    return bool(when) and (now - when).days <= INACTIVE_DAYS


def config_snippet(p: dict) -> list[str]:
    """The ``mkdocs.yml`` lines that turn the project on."""
    if p["theme"]:
        lines = ["theme:", f"  name: {p['theme']}"]
        if p["plugins"]:
            lines += ["", "# The theme also ships plugins. Add the ones you need:", "plugins:", "  - search"]
            lines += [f"  # - {name}" for name in p["plugins"]]
        return lines
    lines = []
    if p["plugins"]:
        lines += ["plugins:", "  - search  # keep the built-in search"]
        if len(p["plugins"]) == 1:
            lines.append(f"  - {p['plugins'][0]}")
        else:
            lines.append("  # This package ships several plugins. Add the ones you need:")
            lines += [f"  - {name}" for name in p["plugins"]]
    if p["extensions"]:
        if lines:
            lines.append("")
        lines.append("markdown_extensions:")
        lines += [f"  - {name}" for name in p["extensions"][:MAX_EXTENSIONS]]
        more = len(p["extensions"]) - MAX_EXTENSIONS
        if more > 0:
            lines.append(f"  # and {more} more, see the project's documentation")
    return lines


HEALTH_BADGES = {
    "quiet": "**Quiet**{.badge .warning}",
    "unmaintained": "**Unmaintained**{.badge .caution}",
}


def replacement_line(p: dict, prefix: str = "") -> str:
    r = p["replacement"]
    if not r:
        return ""
    if r["project"]:
        target = f"[{r['project']['name']}]({prefix}{r['project']['slug']}.md)"
    else:
        target = f"the built-in `{r['builtin']}` setting"
    return f"Consider {target} instead. {r['note']}".strip()


def compat_section(p: dict, meta: dict) -> list[str]:
    """The "Works on" table of a project page."""
    compat, zensical = meta["compat"], meta["zensical"]
    versions = compat.get("engines", {})
    entry = p["compat_entry"]
    rows = []
    for engine, info in ENGINES.items():
        state = p["compat"][engine]
        name = f"[{info['name']}]({info['url']})"
        if engine in versions and versions[engine] and engine != "mkdocs":
            name += f" {versions[engine]}"
        icon = {"ok": ":lucide-circle-check:", "no": ":lucide-circle-x:", "part": ":lucide-circle-dot:"}.get(
            STATE_CLASS[state], ":lucide-circle-dashed:"
        )
        detail = STATE_TEXT[state]
        if engine == "zensical" and p["zensical"] and p["zensical"].get("since") and state in ("native", "partial"):
            detail += f" (since {p['zensical']['since']})"
        rows.append(f'| {name} | <span class="catalog-state catalog-state--{STATE_CLASS[state]}">{icon} {detail}</span> |')
    lines = ["## Works on", "", "| Engine | Result |", "| --- | --- |", *rows, "{.catalog-works}", ""]

    notes = []
    if entry:
        when = compat.get("updated", "")
        run = f" ([test run]({compat['run']}))" if compat.get("run") else ""
        how = f"`{entry['config']}`" if entry.get("config") else "its default setup"
        if "pass" in {r.get("status") for r in entry["results"].values()}:
            notes.append(f"Built with {how} on {when}{run}, in a fresh environment per engine.")
        else:
            notes.append(
                f"The weekly test couldn't build it with {how} on any engine{run}. "
                "It probably needs more configuration than the test gives it, so there is no result."
            )
    elif p["tested"]:
        notes.append(f"Built every week in the MkDocs NG [plugin compatibility test]({COMPAT_URL}).")
    else:
        notes.append("Not in the weekly build test, which covers the most downloaded projects.")
    if zensical and p["type"] == "plugin":
        notes.append(f"Zensical runs no MkDocs plugins; it rewrites some of them. Source: [Zensical's plugin list]({zensical['source']}).")
    notes.append("[How the test works](../compatibility.md)")
    return lines + [" ".join(notes), ""]


def badge_section(p: dict) -> list[str]:
    image = f"{SITE_URL}badge/{p['slug']}.svg"
    page = f"{SITE_URL}plugins/{p['slug']}/"
    alt = f"MkDocs Catalog {badge_message(p)}"
    return [
        "## Badge",
        "",
        f"Show where {text(p['name'])} ranks in the catalog. The badge updates every week.",
        "",
        f'<p class="catalog-badge"><img src="../../badge/{p["slug"]}.svg" alt="{html.escape(alt)}"></p>',
        "",
        "Markdown:",
        "",
        "```markdown",
        f"[![{alt}]({image})]({page})",
        "```",
        "",
        "reStructuredText:",
        "",
        "```rst",
        f".. image:: {image}",
        f"   :target: {page}",
        f"   :alt: {alt}",
        "```",
        "",
        *usage.badge_lines(p, sys.modules[__name__]),
        *healthscore.badge_lines(p, sys.modules[__name__]),
    ]


def project_page(p: dict, categories: dict, alternatives: list[dict], now: datetime, data_date: str, meta: dict,
                 compares: list[tuple[str, str]] = ()) -> str:
    category = categories[p["category"]]
    badges = [f"**{TYPES[p['type']]}**{{.badge .accent}}"]
    if p["health"] in HEALTH_BADGES:
        badges.append(HEALTH_BADGES[p["health"]])
    if p["new"]:
        badges.append("**New**{.badge .new}")
    if p["maintainers"]:
        badges.append("**Claimed by maintainers**{.badge .success}")
    badges.append(f"**#{p['category_rank']}** in [{category}](../categories/{p['category']}.md){rank_change(p)}")

    description = p["description"] or f"An MkDocs {TYPES[p['type']].lower()}."
    kind = TYPES[p["type"]].lower() if p["type"] != "project" else "project"
    schema = {
        "@type": "SoftwareApplication", "name": p["name"], "description": html.unescape(shorten(description, 300)),
        "applicationCategory": "DeveloperApplication", "applicationSubCategory": f"MkDocs {kind}",
        "operatingSystem": "Any", "url": f"{SITE_URL}plugins/{p['slug']}/",
        "sameAs": [u for u in (p["source"], f"https://pypi.org/project/{p['pypi']}/" if p["pypi"] else "") if u],
        "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD"},
    }
    if p["release"]:
        schema["softwareVersion"] = p["release"]
    if p["license"]:
        schema["license"] = p["license"]
    if p["release_date"]:
        schema["dateModified"] = f"{p['release_date']:%Y-%m-%d}"
    page = [
        "---",
        "seo_title: " + json.dumps(f"{p['name']}: MkDocs {kind}, downloads and compatibility", ensure_ascii=False),
        "description: " + yaml.safe_dump(html.unescape(shorten(description, 160)), default_style='"', width=1000).strip(),
        guides.schema_line(schema),
        "---",
        "",
        f"# {text(p['name'])}",
        "",
        description,
        "",
        " ".join(badges),
        "",
    ]

    if p["replacement"]:
        page += ["> [!TIP]", "> " + replacement_line(p), ""]
    elif p["health"] == "unmaintained":
        page += [
            "> [!WARNING]",
            f"> {quiet_note(p)}, more than two years ago. Check that it still fits your setup.",
            "",
        ]
    elif p["health"] == "quiet":
        page += [
            "> [!NOTE]",
            f"> {quiet_note(p)}. Some projects are simply finished"
            + ("; check its issues before you depend on it." if p["source"] else ", so it may still work well."),
            "",
        ]

    if p["maintainers"] and p["notes"]:
        people = guides.and_list([f"[@{m}](https://github.com/{m})" for m in p["maintainers"]])
        page += ["## From the maintainers", "", p["notes"], "", f"<small>Written by {people}.</small>", ""]

    snippet = config_snippet(p)
    if p["pypi"] or snippet:
        page += ["## Install", ""]
        if p["pypi"]:
            page += ["```sh", f"pip install {p['pypi']}", "```", ""]
        if snippet:
            page += ["Then turn it on in `mkdocs.yml`:", "", "```yaml", *snippet, "```", ""]

    page += compat_section(p, meta)

    chart = trend_chart(meta["trends"].get("months", []), p["months"]) if p["months"] else ""
    if chart:
        change = growth_text(p)
        summary = f"**{p['last30']:,}** downloads in the last 30 days"
        if change:
            summary += f", {change} compared with three months before"
        page += ["## Downloads", "", chart, "", summary + ".", ""]

    page += usage.section(p, meta["usage"], meta["by_pypi"], sys.modules[__name__])
    page += healthscore.section(p, meta)

    facts = []
    if p["stars"]:
        facts.append((f"{p['forge'] or 'GitHub'} stars", f"{p['stars']:,}"))
    if p["downloads"]:
        facts.append(("Downloads", f"{p['downloads']:,} a month"))
    if p["dependents"]:
        facts.append(("Dependents", f"{p['dependents']:,} projects"))
    if p["contributors"]:
        facts.append(("Contributors", f"{p['contributors']:,}"))
    if p["release"]:
        when = f" ({p['release_date']:%Y-%m-%d})" if p["release_date"] else ""
        facts.append(("Latest release", f"{p['release']}{when}"))
    if p["last_commit"]:
        facts.append(("Last commit", f"{p['last_commit']:%Y-%m-%d}"))
    if p["license"]:
        facts.append(("License", p["license"]))
    links = []
    if p["github"]:
        links.append(f"[:brand-github: GitHub]({p['github']})")
    elif p["source"]:
        links.append(f"[:lucide-git-branch: {p['forge']}]({p['source']})")
    if p["pypi"]:
        links.append(f"[:brand-pypi: PyPI](https://pypi.org/project/{p['pypi']}/)")
    if p["homepage"] and p["homepage"].rstrip("/") != p["source"].rstrip("/"):
        links.append(f"[:lucide-globe: Homepage]({p['homepage']})")
    if links:
        facts.append(("Links", " · ".join(links)))
    if facts:
        page += ["## Project data", "", "| | |", "| --- | --- |"]
        page += [f"| {label} | {cell(value)} |" for label, value in facts]
        page += ["{.catalog-facts}", "", f"Data from {data_date}, refreshed every Thursday.", ""]

    if alternatives:
        page += [
            "## Alternatives",
            "",
            f"The highest ranked projects in {category}:",
            "",
            "| # | Project | Downloads/month | 3 months | Works on |",
            "| --- | --- | --- | --- | --- |",
        ]
        page += [
            f"| {a['category_rank']} | [{cell(a['name'])}]({a['slug']}.md)<br><small>{cell(shorten(a['description'], 80))}</small> "
            f"| {short_number(a['downloads']) if a['downloads'] else ''} | {growth_text(a)} | {compat_chips(a['compat'])} |"
            for a in alternatives
        ]
        page += ["{.compact .catalog-board}", ""]
    if compares:
        page += ["Head to head: " + " · ".join(f"[{cell(t)}](../{path})" for t, path in compares), ""]

    page += badge_section(p)

    edit = f"{REPO}/blob/main/projects.yaml" + (f"#L{p['line']}" if p["line"] else "")
    issue = NG_ISSUE_URL + quote(f"Plugin compatibility: {p['name']}")
    claim = f"{REPO}/issues/new?" + urlencode(
        {"template": "06_claim-project.yml", "title": f"Claim: {p['name']}", "project": p["pypi"] or p["name"]},
        quote_via=quote,
    )
    if p["maintainers"]:
        people = guides.and_list([f"[@{m}](https://github.com/{m})" for m in p["maintainers"]])
        owner_line = f"Claimed by {people}. Maintainers can [update the note]({claim})."
    else:
        owner_line = f"Maintain this project? [Claim this page]({claim}) to add a note for readers."
    page += [
        "---",
        "",
        f"Something wrong or missing? [Edit this entry]({edit}) in `projects.yaml` "
        f"or [open an issue]({REPO}/issues/new/choose). A problem on MkDocs NG? [Report it]({issue}).",
        "",
        owner_line,
        "",
    ]
    return "\n".join(page)


def summary_table(items: list[dict], link_prefix: str, now: datetime) -> list[str]:
    """A category's projects as a ranked table. Each row keeps the anchor the old project sections had."""
    used: set[str] = set()
    rows = [
        "| # | Project | Downloads/month | 3 months | Stars | Last commit | Works on |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for p in items:
        anchor = unique(slugify(p["name"], "-"), used)
        used.add(anchor)
        last = f"{p['last_commit']:%Y-%m-%d}" if p["last_commit"] else ""
        if p["health"] in ("quiet", "unmaintained"):
            last = f'<span class="catalog-{p["health"]}" title="{"No commits in over two years" if p["health"] == "unmaintained" else "No commits in over a year"}">{last}</span>'
        name = f'<span id="{anchor}"></span>[{cell(p["name"])}]({link_prefix}{p["slug"]}.md)'
        if p["replacement"]:
            target = p["replacement"]["project"]
            instead = f"[{cell(target['name'])}]({link_prefix}{target['slug']}.md)" if target else f"`{p['replacement']['builtin']}`"
            name += f' <span class="catalog-instead">→ {instead}</span>'
        desc = shorten(p["description"], 90)
        trend = " ".join(x for x in (sparkline(p["months"][-12:]), growth_text(p)) if x)
        rows.append(
            f"| {p['category_rank']}{rank_change(p)} | {name}" + (f"<br><small>{cell(desc)}</small>" if desc else "")
            + f" | {short_number(p['downloads']) if p['downloads'] else ''} | {trend} "
            f"| {short_number(p['stars']) if p['stars'] else ''} | {last} | {compat_chips(p['compat'])} |"
        )
    return rows + ["{.striped .compact .wide .catalog-summary .catalog-board}"]


CHIP_LEGEND = (
    '<p class="catalog-legend">Works on: <b>1.6</b> MkDocs 1.6.1 · <b>NG</b> MkDocs NG · <b>PD</b> ProperDocs · '
    "<b>Zen</b> Zensical. "
    '<span class="catalog-chip catalog-chip--ok">ok</span> builds or has a built-in replacement, '
    '<span class="catalog-chip catalog-chip--no">no</span> fails or not supported, '
    '<span class="catalog-chip catalog-chip--na">?</span> not tested. '
    'See <a href="{base}compatibility/">how the test works</a>.</p>'
)


def with_store(markdown: str, store: str, title: str = "") -> str:
    """Front matter that makes the page show its HTML from storefront.py (see hooks.py)."""
    extra = f"template: catalog.html\nstore: {store}\n"
    if "\nlayout:" not in markdown.split("\n---", 1)[0]:
        extra += "layout: wide\n"
    if title:
        extra += "title: " + json.dumps(title, ensure_ascii=False) + "\n"
    return markdown.replace("---\n", "---\n" + extra, 1)


def write(name: str, content: str) -> None:
    path = DOCS / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def compat_summary(projects: list[dict]) -> dict:
    """The weekly test's projects and how many build on each engine."""
    # A PyPI package listed twice (as a theme and a plugin, say) counts once.
    tested, seen = [], set()
    for p in projects:
        if p["compat_entry"] and normalize(p["pypi"]) not in seen:
            seen.add(normalize(p["pypi"]))
            tested.append(p)
    tested.sort(key=lambda p: -p["downloads"])
    verdict = [p for p in tested if any(STATE_CLASS[p["compat"][e]] != "na" for e in ("mkdocs", "ng", "properdocs"))]
    counts = {e: sum(p["compat"][e] == "pass" for p in verdict) for e in ("mkdocs", "ng", "properdocs")}
    fails = {e: sum(STATE_CLASS[p["compat"][e]] == "no" for p in verdict) for e in ("mkdocs", "ng", "properdocs")}
    native = sorted((p for p in projects if p["compat"]["zensical"] in ("native", "partial")), key=lambda p: -p["downloads"])
    plugins_tested = [p for p in verdict if p["type"] == "plugin"]
    z_ok = sum(STATE_CLASS[p["compat"]["zensical"]] == "ok" for p in plugins_tested)
    return {"tested": tested, "verdict": verdict, "counts": counts, "fails": fails, "native": native,
            "plugins_tested": plugins_tested, "z_ok": z_ok}


def compat_page(projects: list[dict], categories: dict, meta: dict) -> str:
    """Which projects build on which engine: the weekly test plus Zensical's own list."""
    compat, zensical = meta["compat"], meta["zensical"]
    versions = compat.get("engines", {})
    s = compat_summary(projects)
    tested, verdict, counts, native = s["tested"], s["verdict"], s["counts"], s["native"]
    plugins_tested, z_ok = s["plugins_tested"], s["z_ok"]

    def version(e: str) -> str:
        return f" {versions[e]}" if versions.get(e) and e != "mkdocs" else ""

    summary = [
        "| Engine | Works | Doesn't | How it's checked |",
        "| --- | --- | --- | --- |",
    ]
    for e in ("mkdocs", "ng", "properdocs"):
        fails = sum(STATE_CLASS[p["compat"][e]] == "no" for p in verdict)
        summary.append(
            f"| [{ENGINES[e]['name']}]({ENGINES[e]['url']}){version(e)} | {counts[e]} of {len(verdict)} | {fails} | Built every week |"
        )
    if zensical:
        summary.append(
            f"| [Zensical]({ENGINES['zensical']['url']}) | {z_ok} of {len(plugins_tested)} plugins | "
            f"{len(plugins_tested) - z_ok} | [Zensical's plugin list]({zensical['source']}) |"
        )
    summary.append("{.striped}")

    rows = [
        "| Project | Category | Downloads/month | MkDocs 1.6.1 | MkDocs NG | ProperDocs | Zensical |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for p in tested:
        cells = []
        for e in ENGINES:
            s = p["compat"][e]
            cells.append(f'<span class="catalog-state catalog-state--{STATE_CLASS[s]}">{STATE_TEXT[s]}</span>')
        rows.append(
            f"| [{cell(p['name'])}](plugins/{p['slug']}.md) | {categories[p['category']]} "
            f"| {'' if guides.own(p, sys.modules[__name__]) else short_number(p['downloads'])} | " + " | ".join(cells) + " |"
        )
    rows.append("{.striped .compact .wide .catalog-matrix}")

    lines = [
        "---",
        "description: Which popular MkDocs plugins, themes and Markdown extensions build on MkDocs 1.6.1, "
        "MkDocs NG, ProperDocs and Zensical. Tested every week.",
        "layout: wide",
        "---",
        "",
        "# Compatibility",
        "",
        f"Every week the catalog builds a small site with each of the {len(tested)} most downloaded projects "
        f"on three MkDocs engines. {len(verdict)} of them build on at least one engine, and of those, "
        f"{counts['mkdocs']} build on MkDocs 1.6.1, {counts['ng']} on MkDocs NG and {counts['properdocs']} on ProperDocs. "
        "Zensical doesn't run MkDocs plugins; the table shows the ones it has rewritten.",
        "",
        *summary,
        "",
        f"Last test: {compat.get('updated', 'not run yet')}"
        + (f" ([run]({compat['run']}))" if compat.get("run") else "")
        + (f". Zensical's list checked {zensical.get('checked')}." if zensical else "."),
        "",
        "## How the test works",
        "",
        "- One fresh virtual environment per project and engine, with the newest releases from PyPI.",
        "- A two-page site that turns the project on with the smallest setup: `theme: name`, the plugin's name "
        "under `plugins:`, or the Markdown extension. Popular projects that need more use the hand-written cases of the "
        f"[MkDocs NG compatibility test]({CASES_URL}).",
        "- The site is in a git repository with one commit, for plugins that read git history.",
        "- MkDocs NG is installed before the project, the way users switch; ProperDocs gets "
        "`properdocs-theme-mkdocs` for its default theme.",
        "- A project that fails on every engine probably needs options, an API key or system libraries the test "
        "doesn't have. It counts as *not tested*, not as broken.",
        "- Zensical's column comes from [its own documentation]"
        f"({zensical.get('source', ENGINES['zensical']['url'])}): Zensical rewrites some plugins natively and ignores "
        "the configuration of all others.",
        "",
        f"The test is [compat_test.py]({REPO}/blob/main/.github/scripts/compat_test.py). "
        f"Wrong result? [Open an issue]({REPO}/issues/new/choose).",
        "",
        "## Results",
        "",
        *rows,
        "",
    ]
    if native:
        lines += [
            "## Rewritten in Zensical",
            "",
            "Zensical ships its own version of these, so they keep working without the original package:",
            "",
            ", ".join(f"[{cell(p['name'])}](plugins/{p['slug']}.md)" for p in native) + ".",
            "",
        ]
    return "\n".join(lines)


def rising_rows(items: list[dict], prefix: str) -> list[str]:
    rows = ["| # | Project | Category | Downloads/month | 3 months | |", "| --- | --- | --- | --- | --- | --- |"]
    rows += [
        f"| {n} | [{cell(p['name'])}]({prefix}{p['slug']}.md)<br><small>{cell(shorten(p['description'], 80))}</small> "
        f"| {SHORT_CATEGORIES.get(p['category'], '')} | {short_number(p['last30'])} | {growth_text(p)} | {sparkline(p['months'][-12:], 80, 20)} |"
        for n, p in enumerate(items, 1)
    ]
    return rows + ["{.striped .compact .catalog-board .catalog-rising}"]


def rising(projects: list[dict], minimum: int) -> list[dict]:
    """Projects by download growth. Packages from one repository (a plugin family
    released together) grow together, so only the first of them counts."""
    items = [p for p in projects if p["growth"] is not None and p["last30"] >= minimum and p["growth"] > 0.05]
    out, repos = [], set()
    for p in sorted(items, key=lambda p: -p["growth"]):
        repo = p["github"].rstrip("/").lower()
        if repo and repo in repos:
            continue
        repos.add(repo)
        out.append(p)
    return out


def write_badges(projects: list[dict]) -> None:
    for p in projects:
        message = badge_message(p)
        write(f"badge/{p['slug']}.svg", badge_svg("MkDocs Catalog", message))
        write(
            f"badge/{p['slug']}.json",
            json.dumps({"schemaVersion": 1, "label": "MkDocs Catalog", "message": message, "color": "0061fe"}) + "\n",
        )


def main() -> None:
    categories, projects, data_date, category_of = load()
    now = datetime.now(timezone.utc)
    meta = enrich(projects, data_date, now, category_of)
    meta["now"], meta["categories"] = now, categories  # for the store pages (boards.py)
    if "--digest" in sys.argv[1:]:
        # The notes of the weekly release, from the same data.
        path = Path(sys.argv[sys.argv.index("--digest") + 1])
        digest.write(path, projects, categories, sys.modules[__name__], data_date, category_of)
        print(f"Wrote the weekly digest to {path}.")
        return
    if "--readme" in sys.argv[1:]:
        # The weekly update rewrites the repository's README from the same data.
        readme.write(ROOT / "README.md", projects, categories, sys.modules[__name__], meta, data_date)
        print(f"Wrote README.md with {len(projects)} projects from {data_date}.")
        return
    if DOCS.exists():
        shutil.rmtree(DOCS)
    shutil.copytree(STATIC, DOCS)  # logo, favicon, CSS, JS
    storefront.reset()
    g = sys.modules[__name__]

    by_category = {key: [p for p in projects if p["category"] == key] for key in categories}
    legend = CHIP_LEGEND.format(base="../")

    compares = guides.write_all(projects, categories, data_date, meta, sys.modules[__name__])
    for p in projects:
        alternatives = [a for a in by_category[p["category"]] if a is not p][:MAX_ALTERNATIVES]
        write(f"plugins/{p['slug']}.md", with_store(
            project_page(p, categories, alternatives, now, data_date, meta, compares.get(p["slug"], [])),
            f"plugins/{p['slug']}.html", p["name"]))
        storefront.write(f"plugins/{p['slug']}.html", storefront.project_page(
            p, categories, alternatives, g, meta, data_date, now, compares.get(p["slug"], [])))
    write_badges(projects)
    usage_badges = usage.write_badges(projects, sys.modules[__name__])
    usage_badges += healthscore.write_badges(projects, g)
    if meta["health"]["scored"]:
        write("health.md", with_store(healthscore.page(projects, meta, g), "health.html"))
        storefront.write("health.html", boards.health_page(projects, meta, g))
    if meta["usage"]:
        write("most-used.md", with_store(usage.page(projects, meta["usage"], meta["by_pypi"], g), "most-used.html"))
        storefront.write("most-used.html", boards.most_used_page(projects, meta["usage"], meta["by_pypi"], g))

    for key, title in categories.items():
        items = by_category[key]
        if not items:
            continue
        up = rising(items, RISING_MIN)[:3]
        intro = f"{len(items)} projects, ranked by usage and activity. Arrows show how a project moved in the last four weeks."
        if up:
            intro += " Rising fastest: " + ", ".join(
                f"[{cell(p['name'])}](../plugins/{p['slug']}.md) ({growth_text(p, html_tags=False)})" for p in up
            ) + "."
        intro += usage.category_line(items, sys.modules[__name__])
        schema = {
            "@type": "ItemList", "name": f"MkDocs {title}", "numberOfItems": len(items), "dateModified": data_date,
            "itemListOrder": "https://schema.org/ItemListOrderDescending",
            "itemListElement": [{"@type": "ListItem", "position": n, "name": p["name"], "url": f"{SITE_URL}plugins/{p['slug']}/"}
                                for n, p in enumerate(items, 1)],
        }
        page = [
            "---",
            "seo_title: " + json.dumps(f"MkDocs {title}: {len(items)} projects ranked", ensure_ascii=False),
            f"description: The {len(items)} MkDocs {title.lower()} projects, ranked by usage, with download trends "
            "and compatibility with MkDocs NG, ProperDocs and Zensical.",
            "layout: wide",
            guides.schema_line(schema),
            "---",
            "",
            f"# {title}",
            "",
            intro,
            "",
            *summary_table(items, "../plugins/", now),
            "",
            legend,
            "",
            f"Data from {data_date}. *3 months* compares downloads in the last 30 days with the same 30 days three months "
            "earlier. Grey dates are over a year old. [Filter all projects](../all.md) by type, engine or activity.",
            "",
        ]
        write(f"categories/{key}.md", with_store("\n".join(page), f"categories/{key}.html", title))
        storefront.write(f"categories/{key}.html", storefront.category_page(key, items, categories, g, data_date, now, up))

    # The page readers see is storefront.all_page; this Markdown is what text readers and llms.txt get.
    all_rows = [
        f"| [{cell(p['name'])}](plugins/{p['slug']}.md) | {TYPES[p['type']]} | {cell(categories[p['category']])} "
        f"| {short_number(p['downloads']) if p['downloads'] and not guides.own(p, g) else ''} "
        f"| {', '.join(ENGINES[k]['short'] for k, s in p['compat'].items() if STATE_CLASS[s] == 'ok')} "
        f"| {cell(shorten(p['description'], 90))} |"
        for p in projects
    ]
    write(
        "all.md",
        with_store(
            "\n".join(
                [
                    "---",
                    f"description: All {len(projects)} MkDocs plugins, themes and Markdown extensions, with search and filters.",
                    "layout: wide",
                    "---",
                    "",
                    "# All projects",
                    "",
                    f"{len(projects)} plugins, themes and Markdown extensions, most used and most active first. "
                    f"Data from {data_date}. *Works on*: 1.6 MkDocs 1.6.1, NG MkDocs NG, PD ProperDocs, Zen Zensical.",
                    "",
                    "| Project | Type | Category | Downloads/month | Works on | Description |",
                    "| --- | --- | --- | --- | --- | --- |",
                    *all_rows,
                    "",
                ]
            ),
            "all.html",
            "All projects",
        ),
    )
    storefront.write("all.html", storefront.all_page(projects, categories, g, data_date, now))

    write("compatibility.md", with_store(compat_page(projects, categories, meta), "compatibility.html"))
    storefront.write("compatibility.html", boards.compat_page(projects, meta, compat_summary(projects), g))

    # MkDocs NG's own projects aren't ranked by downloads (see guides.OWN).
    up = [p for p in rising(projects, RISING_MIN) if not guides.own(p, g)][:30]
    trends_date = meta["trends"].get("updated", "")
    write(
        "rising.md",
        with_store("\n".join(
            [
                "---",
                "description: The MkDocs plugins, themes and Markdown extensions whose downloads grow fastest, updated every week.",
                "---",
                "",
                "# Rising",
                "",
                "The projects whose PyPI downloads grew most: the last 30 days compared with the same 30 days three "
                f"months earlier. Only projects with at least {RISING_MIN:,} downloads in the last 30 days count, so "
                f"small numbers don't swing the list. Data up to {trends_date}, from "
                "[ClickPy](https://clickpy.clickhouse.com/).",
                "",
                *rising_rows(up, "plugins/"),
                "",
            ]
        ), "rising.html"),
    )
    storefront.write("rising.html", boards.rising_page(up, meta, g, trends_date, RISING_MIN))

    tested = [p for p in projects if p["compat"]["ng"] == "pass"]
    rows = [
        f"| [{cell(p['name'])}](plugins/{p['slug']}.md) | {categories[p['category']]} "
        f"| {'' if guides.own(p, g) else short_number(p['downloads'])} |"
        for p in sorted(tested, key=lambda p: -p["downloads"])
    ]
    write(
        "ng-tested.md",
        "\n".join(
            [
                "---",
                "description: Plugins and themes that build on MkDocs NG in the weekly compatibility test.",
                "---",
                "",
                "# Tested on MkDocs NG",
                "",
                f"These {len(tested)} projects build on MkDocs NG in the weekly test. "
                "[Compatibility](compatibility.md) has the same results for MkDocs 1.6.1, ProperDocs and Zensical.",
                "",
                "| Project | Category | Downloads/month |",
                "| --- | --- | --- |",
                *rows,
                "{.striped}",
                "",
                "> [!NOTE]",
                "> A project that is not on this list is not broken: MkDocs NG keeps the MkDocs 1.x plugin API, "
                "so most plugins work unchanged. The test covers the most downloaded projects.",
                "",
            ]
        ),
    )

    cards = [f"- [{title}](categories/{key}.md): {len(by_category[key])} projects"
             for key, title in categories.items() if by_category[key]]

    # Projects by type and state, like the overview table of a package repository.
    stats = ["| | Projects | Tested every week | Active in the last year | Unmaintained | New this week |",
             "| --- | --- | --- | --- | --- | --- |"]
    for key, label in [*TYPES.items(), ("", "**All**")]:
        items = [p for p in projects if not key or p["type"] == key]
        if not items:
            continue
        plural = label if key in ("", "project") else label + "s"
        stats.append(
            f"| {plural} | {len(items)} | {sum(bool(p['compat_entry']) or p['tested'] for p in items)} "
            f"| {sum(p['health'] == 'active' for p in items)} | {sum(p['health'] == 'unmaintained' for p in items)} "
            f"| {sum(p['new'] for p in items)} |"
        )

    ranked = sorted(projects, key=lambda p: -p["downloads"])
    top_rows = [
        f"| {n} | [{cell(p['name'])}](plugins/{p['slug']}.md) | {SHORT_CATEGORIES.get(p['category'], '')} | "
        f"{short_number(p['downloads'])} | {growth_text(p, html_tags=False)} | "
        f"{', '.join(ENGINES[k]['short'] for k, s in p['compat'].items() if STATE_CLASS[s] == 'ok')} |"
        for n, p in enumerate([p for p in ranked if not guides.own(p, g)][:15], 1)
    ]
    hot = rising(projects, RISING_HOME_MIN)
    total = len(projects)
    weekly = len({normalize(p["pypi"]) for p in projects if p["pypi"] and (p["compat_entry"] or p["tested"])})
    description = (f"{total} plugins, themes and Markdown extensions for MkDocs, ranked by usage, with download "
                   "trends and weekly compatibility tests on MkDocs NG, ProperDocs and Zensical.")
    # Readers see storefront.home; this Markdown is for search engines, llms.txt and "Copy as Markdown".
    body = [
        "---",
        "template: catalog.html",
        "store: index.html",
        "title: MkDocs Catalog",
        "layout: wide",
        f"description: {description}",
        "---",
        "",
        "# Find the right MkDocs plugin",
        "",
        f"{total} plugins, themes and Markdown extensions, ranked by usage and activity, and built every week on "
        f"MkDocs 1.6.1, MkDocs NG, ProperDocs and Zensical. Data from {data_date}. "
        "See [every project](all.md), what's [rising](rising.md) and [compatibility](compatibility.md).",
        "",
        "## Most downloaded",
        "",
        "| # | Project | Category | Downloads/month | 3 months | Works on |",
        "| --- | --- | --- | --- | --- | --- |",
        *top_rows,
        "",
        *([f"## Most used on GitHub", "", f"What {meta['usage']['repos']:,} public MkDocs sites turn on in their "
           "mkdocs.yml. [All of them](most-used.md).", "",
           *usage.leaderboard_rows([p for p in usage.ranked(projects) if not guides.own(p, g)], "plugins/", g, 10,
                                   users=2, total=meta["usage"]["repos"]), ""] if meta["usage"] else []),
        "## Rising",
        "",
        "Downloads in the last 30 days compared with three months earlier.",
        "",
        "| # | Project | Category | 3 months |",
        "| --- | --- | --- | --- |",
        *[f"| {n} | [{cell(p['name'])}](plugins/{p['slug']}.md) | {SHORT_CATEGORIES.get(p['category'], '')} "
          f"| {growth_text(p, html_tags=False)} |" for n, p in enumerate([p for p in hot if not guides.own(p, g)][:10], 1)],
        "",
        "## Categories",
        "",
        *cards,
        "",
        "## The catalog at a glance",
        "",
        *stats,
        "",
        f"Active means a commit in the last {INACTIVE_DAYS} days, unmaintained none in two years. The {weekly} most "
        "used projects are built every week on MkDocs 1.6.1, MkDocs NG and ProperDocs; Zensical's support comes "
        "from its own docs.",
        "",
    ]
    write("index.md", "\n".join(body))
    storefront.write("index.html", storefront.home(projects, categories, g, data_date, now, hot, weekly,
                                                   usage.home_html(projects, meta["usage"], g)))
    print(
        f"Wrote {len(projects)} project pages, {len(projects) + usage_badges} badges and {len(cards) + 5} other pages "
        f"({weekly} tested every week) from {data_date}."
    )


if __name__ == "__main__":
    main()

"""The health score: how well a project is looked after, from 0 to 100.

The rank says how much a project is used (stars, downloads, dependents). The
health score looks only at what its maintainers decide: whether it is still
worked on, whether it installs and builds on today's Python and MkDocs, how the
package is published. Every check that loses points says what was found and
what would fix it, so a maintainer can read the page as a to-do list.

The facts come from the weekly collection (commits, releases, issues), the
weekly build test (``data/compat.json``) and PyPI (``data/health.json``, from
``.github/scripts/fetch_health.py``). The checks and their points are all in
:func:`checks`; :data:`GROUPS` adds up to 100.

A check that can't be judged for a project (it isn't in the build test, it has
no issues yet, it isn't on GitHub) is left out, and the score is the share of
the points that do apply. A project with fewer than :data:`MIN_POINTS` points
to judge gets no score.

This module also writes what shows the score: a panel and a Markdown section
for each project page, ``health.md`` (how it works, what the catalog most often
misses, the full list), ``badge/<name>-health.svg`` and the ``health`` fields of
``catalog.json``. generate.py passes itself in as ``g`` for its helpers.
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from statistics import median
from urllib.parse import quote

from packaging.specifiers import InvalidSpecifier, SpecifierSet

GROUPS = [
    ("maintenance", "Maintenance", "Is someone still looking after it?"),
    ("compatibility", "Compatibility", "Does it install and build on today's Python and MkDocs?"),
    ("packaging", "Packaging", "Does its PyPI page tell users and tools what they need?"),
    ("security", "Security", "Can users trust the release they install?"),
]
GROUP_NAMES = {key: name for key, name, _ in GROUPS}
MIN_POINTS = 45
GRADES = [(85, "good", "Healthy"), (65, "fair", "Fair"), (0, "low", "Needs care")]
BADGE_COLORS = {"good": "#2e9e5b", "fair": "#b7791f", "low": "#6b7280"}
BUILD_ENGINES = ("mkdocs", "ng", "properdocs")  # the engines the weekly test builds on
MIN_ISSUES = 5  # fewer and the share of open issues says nothing
README_MIN = 300  # characters of long description
UNRELEASED_COMMITS = 5  # commits in 90 days that deserve a release when the last one is over a year old
PYTHON_SHARE = 0.05  # the newest Python that this share of the catalog names is "current"
MKDOCS_FALLBACK = "1.6.1"

LINKS = {
    "requires-python": "https://packaging.python.org/en/latest/guides/writing-pyproject-toml/#python-requires",
    "classifiers": "https://packaging.python.org/en/latest/guides/writing-pyproject-toml/#classifiers",
    "license": "https://packaging.python.org/en/latest/guides/writing-pyproject-toml/#license",
    "readme": "https://packaging.python.org/en/latest/guides/making-a-pypi-friendly-readme/",
    "urls": "https://packaging.python.org/en/latest/specifications/well-known-project-urls/",
    "wheel": "https://packaging.python.org/en/latest/discussions/package-formats/",
    "trusted": "https://docs.pypi.org/trusted-publishers/",
    "archive": "https://docs.github.com/en/repositories/archiving-a-github-repository/archiving-repositories",
}
REPO = "https://github.com/mkdocs-ng/catalog"
# One line per check for the Health page's list of what projects miss most.
TIPS = {
    "activity": "No commit in the last year.",
    "release": "No release in the last 18 months.",
    "issues": "Fewer than 75% of the issues are closed.",
    "archived": "The repository is archived.",
    "builds": "A site with it doesn't build on every engine in the weekly test.",
    "python-range": "Set `requires-python`, and keep the current Python inside it.",
    "python-tested": "List the Python versions your CI runs in the classifiers, up to the current one.",
    "mkdocs-range": "Widen the `mkdocs` requirement to include the current MkDocs.",
    "license": "Name the license in `pyproject.toml`.",
    "readme": "Set `readme` in `pyproject.toml` so the PyPI page shows it.",
    "source-link": "Add a `Repository` entry to `[project.urls]`.",
    "changelog-link": "Add a `Changelog` entry to `[project.urls]`; the releases page will do.",
    "wheel": "Upload a wheel next to the source archive.",
    "framework": "Add the `Framework :: MkDocs` classifier.",
    "vulnerabilities": "Publish a release that fixes the open advisory.",
    "provenance": "Publish from CI with PyPI Trusted Publishing.",
}


@dataclass
class Check:
    key: str
    group: str
    name: str  # what is checked, as a short noun phrase
    points: int
    earned: float | None  # None: can't be judged for this project, so it doesn't count
    found: str  # what the data says, one sentence; `code` allowed
    fix: str = ""  # what would earn the missing points
    link: str = ""  # where the fix is explained

    @property
    def status(self) -> str:
        if self.earned is None:
            return "na"
        if self.earned >= self.points:
            return "pass"
        return "part" if self.earned > 0 else "fail"

    @property
    def missing(self) -> int:
        return 0 if self.earned is None else round(self.points - self.earned)


# Facts ----------------------------------------------------------------------------


def load(g) -> dict:
    data = g.read_data("health.json") or {}
    return data if data.get("projects") else {}


def context(projects: list[dict], facts: dict, compat: dict) -> dict:
    """What "current" means this week, from the data itself, so nothing here goes stale."""
    listed = [e["python"] for e in facts.get("projects", {}).values() if e.get("python")]
    counts: dict[int, int] = {}
    for versions in listed:
        for v in versions:
            counts[int(v.split(".")[1])] = counts.get(int(v.split(".")[1]), 0) + 1
    enough = [minor for minor, n in counts.items() if n >= PYTHON_SHARE * len(listed)]
    return {
        "python": max(enough) if enough else 0,
        "mkdocs": (compat.get("engines") or {}).get("mkdocs") or MKDOCS_FALLBACK,
    }


def _admits(spec: str, version: str) -> bool | None:
    """Whether a version range lets ``version`` in; None for a range that can't be read."""
    try:
        return SpecifierSet(spec).contains(version, prereleases=True)
    except InvalidSpecifier:
        return None


def _ago(days: int) -> str:
    if days < 60:
        return f"{days} days ago"
    if days < 730:
        return f"{round(days / 30.4)} months ago"
    return f"{days // 365} years ago"


def checks(p: dict, f: dict | None, ctx: dict, g, now: datetime) -> list[Check]:
    """Every check for one project. ``f`` is its entry in health.json, if it has a package."""
    out: list[Check] = []
    states = [p["compat"][k] for k in BUILD_ENGINES if p["compat"].get(k, "none") != "none"]
    builds = bool(states) and all(s == "pass" for s in states)

    # Maintenance: 35 -------------------------------------------------------------
    when, kind = g.activity(p)
    if when:
        days = (now - when).days
        found = f"Last {kind} {when:%Y-%m-%d}, {_ago(days)}."
        if days <= g.INACTIVE_DAYS:
            out.append(Check("activity", "maintenance", "Recent activity", 13, 13, found))
        elif builds:
            # A finished plugin isn't a neglected one: if it still builds, it keeps half.
            out.append(Check("activity", "maintenance", "Recent activity", 13, 7,
                             found + " It still builds on today's MkDocs, so it keeps half the points.",
                             f"A {kind} in the last year shows users that someone is still here."))
        else:
            earned = 7 if days <= g.UNMAINTAINED_DAYS else 0
            out.append(Check("activity", "maintenance", "Recent activity", 13, earned, found,
                             f"A {kind} in the last year shows users that someone is still here."))
    else:
        out.append(Check("activity", "maintenance", "Recent activity", 13, None, "No public repository to look at."))

    released = max(filter(None, [p["release_date"], _date(f.get("released")) if f else None]), default=None)
    if released:
        days = (now - released).days
        found = f"Latest release {released:%Y-%m-%d}, {_ago(days)}."
        recent = p.get("recent_commits") or 0
        if days > 365 and recent >= UNRELEASED_COMMITS:
            out.append(Check("release", "maintenance", "Recent release", 9, 5,
                             f"{found} There are {recent} commits from the last 90 days that users can't install yet.",
                             "Publish a release so the recent work reaches users."))
        elif days <= 548:
            out.append(Check("release", "maintenance", "Recent release", 9, 9, found))
        else:
            out.append(Check("release", "maintenance", "Recent release", 9, 5 if days <= 1095 else 0, found,
                             "A release in the last 18 months, even a small one, shows the package is still published."))
    else:
        out.append(Check("release", "maintenance", "Recent release", 9, None, "No release found."))

    opened, closed = p.get("open_issues") or 0, p.get("closed_issues") or 0
    if opened + closed >= MIN_ISSUES:
        share = closed / (opened + closed)
        found = f"{closed:,} of {opened + closed:,} issues are closed ({round(share * 100)}%)."
        earned = 9 if share >= 0.75 else 5 if share >= 0.5 else 0
        out.append(Check("issues", "maintenance", "Issues get closed", 9, earned, found,
                         "" if earned == 9 else f"{opened:,} issues are open. Close the ones that are answered, "
                         "done or out of scope: at 75% closed this is full."))
    else:
        out.append(Check("issues", "maintenance", "Issues get closed", 9, None,
                         "Too few issues to judge." if p["forge"] == "GitHub" else "Issue counts are only known for GitHub."))

    if p.get("archived") is None:
        out.append(Check("archived", "maintenance", "Repository is open", 4, None, "Not known yet."))
    elif p["archived"]:
        out.append(Check("archived", "maintenance", "Repository is open", 4, 0,
                         "The repository is archived: nobody can open an issue or a pull request.",
                         "Unarchive it, or tell the catalog what replaces it so readers are pointed there.",
                         f"{REPO}/issues/new/choose"))
    else:
        out.append(Check("archived", "maintenance", "Repository is open", 4, 4, "The repository isn't archived."))

    # Compatibility: 30 -----------------------------------------------------------
    if states:
        good = sum(s == "pass" for s in states)
        names = [g.ENGINES[k]["name"] for k in BUILD_ENGINES if p["compat"].get(k) == "pass"]
        bad = [g.ENGINES[k]["name"] for k in BUILD_ENGINES if p["compat"].get(k) not in ("pass", "none")]
        if good == len(states):
            out.append(Check("builds", "compatibility", "Builds in the weekly test", 14, 14,
                             f"A site with it builds on {_and(names)}."))
        else:
            out.append(Check("builds", "compatibility", "Builds in the weekly test", 14, round(14 * good / len(states)),
                             f"A site with it doesn't build on {_and(bad)}.",
                             "The log of the failed build is on the Compatibility page.", "../../compatibility/"))
    else:
        out.append(Check("builds", "compatibility", "Builds in the weekly test", 14, None,
                         "Not in the weekly build test, which covers the most used projects."))

    current = f"3.{ctx['python']}"
    if f:
        spec = f.get("requires_python") or ""
        ok = _admits(spec, f"{current}.0") if spec else None
        if ok:
            out.append(Check("python-range", "compatibility", "Installs on current Python", 6, 6,
                             f"`requires-python` is `{spec}`, which includes Python {current}."))
        elif spec and ok is False:
            out.append(Check("python-range", "compatibility", "Installs on current Python", 6, 0,
                             f"`requires-python` is `{spec}`, so pip refuses to install it on Python {current}.",
                             f"Test on Python {current} and widen the range.", LINKS["requires-python"]))
        else:
            out.append(Check("python-range", "compatibility", "Installs on current Python", 6, 0,
                             "The package doesn't set `requires-python`, so pip installs it on any Python, "
                             "including ones it can't run on.",
                             "Set `requires-python` to the oldest Python you support.", LINKS["requires-python"]))

        listed = [int(v.split(".")[1]) for v in f.get("python") or []]
        newest = max(listed, default=None)
        name = "Says which Python it's tested on"
        if newest is None:
            out.append(Check("python-tested", "compatibility", name, 4, 0,
                             "No Python version classifiers, so users can't tell which versions it's tested on.",
                             f"List the versions your CI runs, up to Python {current}.", LINKS["classifiers"]))
        elif newest >= ctx["python"] - 1:
            out.append(Check("python-tested", "compatibility", name, 4, 4, f"Its classifiers go up to Python 3.{newest}."))
        else:
            out.append(Check("python-tested", "compatibility", name, 4, 2 if newest == ctx["python"] - 2 else 0,
                             f"Its classifiers stop at Python 3.{newest}; Python {current} is current.",
                             f"Add Python {current if newest + 1 == ctx['python'] else f'3.{newest + 1} to {current}'} "
                             "to your CI and to the classifiers.",
                             LINKS["classifiers"]))

        need = f.get("mkdocs")
        if need is None:
            out.append(Check("mkdocs-range", "compatibility", "Installs with current MkDocs", 6, None,
                             "The package doesn't require MkDocs itself."))
        elif _admits(need, ctx["mkdocs"]) is False:
            out.append(Check("mkdocs-range", "compatibility", "Installs with current MkDocs", 6, 0,
                             f"It requires `mkdocs{need}`, which leaves out MkDocs {ctx['mkdocs']}.",
                             f"Widen the range to include MkDocs {ctx['mkdocs']}."))
        else:
            out.append(Check("mkdocs-range", "compatibility", "Installs with current MkDocs", 6, 6,
                             f"It requires `mkdocs{need}`, which includes MkDocs {ctx['mkdocs']}." if need
                             else f"It requires `mkdocs` in any version, so MkDocs {ctx['mkdocs']} is fine."))

    # Packaging: 20 ---------------------------------------------------------------
    if f:
        if f.get("license"):
            out.append(Check("license", "packaging", "Names its license", 5, 5,
                             "The package metadata names a license" + (f" ({p['license']})." if p["license"] else ".")))
        elif p["license"]:
            out.append(Check("license", "packaging", "Names its license", 5, 3,
                             f"The repository has a {p['license']} license, but the package metadata doesn't say so. "
                             "License scanners read the metadata.",
                             f"Add `license = \"{p['license']}\"` to `pyproject.toml`.", LINKS["license"]))
        else:
            out.append(Check("license", "packaging", "Names its license", 5, 0,
                             "No license found in the repository or the package, so nobody knows if they may use it.",
                             "Add a LICENSE file and name it in `pyproject.toml`.", LINKS["license"]))

        length = f.get("readme") or 0
        if length >= README_MIN:
            out.append(Check("readme", "packaging", "PyPI page has a description", 4, 4,
                             "Its PyPI page shows a README."))
        else:
            out.append(Check("readme", "packaging", "PyPI page has a description", 4, 0,
                             "Its PyPI page is empty." if not length else "Its PyPI page has only a line or two.",
                             "Set `readme = \"README.md\"` in `pyproject.toml` so PyPI shows it.", LINKS["readme"]))

        have = set(f.get("links") or [])
        out.append(Check("source-link", "packaging", "Links to its source", 3, 3, "Its PyPI page links to the repository.")
                   if "source" in have else
                   Check("source-link", "packaging", "Links to its source", 3, 0,
                         "Its PyPI page doesn't link to a repository.",
                         "Add a `Repository` entry to `[project.urls]`.", LINKS["urls"]))
        out.append(Check("changelog-link", "packaging", "Links to its changelog", 2, 2, "Its PyPI page links to a changelog.")
                   if "changelog" in have else
                   Check("changelog-link", "packaging", "Links to its changelog", 2, 0,
                         "Its PyPI page has no changelog link, so users can't see what an upgrade changes.",
                         "Add a `Changelog` entry to `[project.urls]`; the GitHub releases page will do.", LINKS["urls"]))
        out.append(Check("wheel", "packaging", "Ships a wheel", 3, 3, "The latest release has a wheel.")
                   if f.get("wheel") else
                   Check("wheel", "packaging", "Ships a wheel", 3, 0,
                         "The latest release is only a source archive, so pip has to run its build on every install.",
                         "Upload a wheel next to the sdist (`python -m build` makes both).", LINKS["wheel"]))
        if p["type"] in ("plugin", "theme"):
            out.append(Check("framework", "packaging", "Has the MkDocs classifier", 3, 3,
                             "It has the `Framework :: MkDocs` classifier.")
                       if f.get("framework") else
                       Check("framework", "packaging", "Has the MkDocs classifier", 3, 0,
                             "It doesn't have the `Framework :: MkDocs` classifier that PyPI's filter and this "
                             "catalog's discovery use.",
                             "Add `Framework :: MkDocs` to the classifiers.", LINKS["classifiers"]))

        # Security: 15 ------------------------------------------------------------
        vulns = f.get("vulns") or []
        out.append(Check("vulnerabilities", "security", "No known vulnerabilities", 9, 0,
                         f"The latest release has {len(vulns)} known "
                         f"{'vulnerability' if len(vulns) == 1 else 'vulnerabilities'}: {', '.join(vulns[:3])}.",
                         "Publish a fixed release.", f"https://osv.dev/list?ecosystem=PyPI&q={quote(p['pypi'])}")
                   if vulns else
                   Check("vulnerabilities", "security", "No known vulnerabilities", 9, 9,
                         "No advisory is open against the latest release."))
        out.append(Check("provenance", "security", "Release can be traced to its source", 6, 6,
                         "The latest release carries a provenance attestation: PyPI can show which repository "
                         "and workflow built it.")
                   if f.get("attested") else
                   Check("provenance", "security", "Release can be traced to its source", 6, 0,
                         "The latest release has no provenance attestation, so nothing proves it was built from "
                         "the repository.",
                         "Publish from CI with PyPI Trusted Publishing; it adds the attestation and needs no API token.",
                         LINKS["trusted"]))
    return out


def _date(value: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(value).replace(tzinfo=timezone.utc) if value else None
    except ValueError:
        return None


def _and(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def grade(score: int) -> tuple[str, str]:
    return next((key, label) for least, key, label in GRADES if score >= least)


def enrich(projects: list[dict], compat: dict, g, now: datetime) -> dict:
    """Add ``p["hs"]`` to every project; None where too little can be judged."""
    facts = load(g)
    ctx = context(projects, facts, compat)
    for p in projects:
        f = facts.get("projects", {}).get(g.normalize(p["pypi"])) if p["pypi"] and facts else None
        p["hs"] = None
        if not facts:
            continue
        all_checks = checks(p, f, ctx, g, now)
        counted = [c for c in all_checks if c.earned is not None]
        possible = sum(c.points for c in counted)
        if possible < MIN_POINTS:
            continue
        score = round(100 * sum(c.earned for c in counted) / possible)
        groups = {}
        for key, _, _ in GROUPS:
            mine = [c for c in counted if c.group == key]
            groups[key] = (round(sum(c.earned for c in mine)), sum(c.points for c in mine))
        key, label = grade(score)
        p["hs"] = {
            "score": score, "grade": key, "label": label, "checks": all_checks, "groups": groups,
            "todo": sorted((c for c in counted if c.missing), key=lambda c: -c.missing),
            "passed": [c for c in counted if not c.missing],
            "skipped": [c for c in all_checks if c.earned is None],
        }
    scored = sorted(p["hs"]["score"] for p in projects if p["hs"])
    for p in projects:
        if p["hs"]:
            p["hs"]["above"] = round(100 * sum(s < p["hs"]["score"] for s in scored) / len(scored))
    return {"facts": facts, "context": ctx, "scored": len(scored), "median": round(median(scored)) if scored else 0,
            "updated": facts.get("updated", "")}


# Project page -----------------------------------------------------------------------


def _inline(text: str, prefix: str = "") -> str:
    """A check's sentence as HTML: `code` becomes <code>."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", html.escape(text, quote=False))


def ring(score: int, grade_key: str, size: int = 92) -> str:
    """The score as a ring that fills clockwise from the top."""
    r = 42
    length = 2 * 3.14159 * r
    return (
        f'<span class="cg-hs-ring cg-hs--{grade_key}" style="--s:{size}px" role="img" aria-label="Health score {score} of 100">'
        f'<svg viewBox="0 0 100 100" aria-hidden="true"><circle cx="50" cy="50" r="{r}"/>'
        f'<circle class="cg-hs-arc" cx="50" cy="50" r="{r}" stroke-dasharray="{length * score / 100:.1f} {length:.1f}" '
        f'transform="rotate(-90 50 50)"/></svg><b>{score}</b></span>'
    )


def _how(c: Check, prefix: str) -> str:
    if not c.link:
        return ""
    href = prefix + c.link[6:] if c.link.startswith("../../") else c.link
    return f' <a href="{html.escape(href)}">How</a>'


def _standing(hs: dict, meta: dict) -> str:
    if hs["above"] >= 50:
        return f"Higher than {hs['above']}% of the {meta['scored']} projects scored."
    return f"The catalog's median is {meta['median']}."


def stat(p: dict, icon) -> str:
    """The score among the numbers under a project's name."""
    hs = p.get("hs")
    if not hs:
        return ""
    return (f'<span class="cg-hs-stat cg-hs--{hs["grade"]}">{icon("pulse")}<a href="#health"><b>{hs["score"]}</b></a> health</span>')


def panel(p: dict, meta: dict, icon) -> str:
    """The Health panel of a project page: score, four groups, what to improve, what passed."""
    hs = p.get("hs")
    if not hs:
        return ""
    bars = []
    for key, name, _ in GROUPS:
        earned, possible = hs["groups"][key]
        if not possible:
            bars.append(f'<div class="cg-hs-g cg-hs-g--na"><span>{name}</span><span class="cg-hs-bar"></span><b>–</b></div>')
            continue
        bars.append(
            f'<div class="cg-hs-g"><span>{name}</span><span class="cg-hs-bar"><i style="width:{100 * earned / possible:.0f}%"></i></span>'
            f"<b>{earned}<small>/{possible}</small></b></div>"
        )
    out = [
        '<section class="cg-panel cg-health" id="health"><h2>Health score</h2>',
        f'<div class="cg-hs">{ring(hs["score"], hs["grade"])}<div class="cg-hs-sum"><p class="cg-hs-label">'
        f'<b>{hs["label"]}</b> {_standing(hs, meta["health"])}</p><div class="cg-hs-groups">{"".join(bars)}</div></div></div>',
    ]
    if hs["todo"]:
        items = "".join(
            f'<li><span class="cg-hs-pts" title="Points this would add, out of the {c.points} this check is worth">+{c.missing}</span>'
            f'<span class="cg-hs-item"><b>{html.escape(c.name)}</b><span>{_inline(c.found)}'
            f'{" " + _inline(c.fix) if c.fix else ""}{_how(c, "../../")}</span></span></li>'
            for c in hs["todo"]
        )
        out.append(f'<h3>What would raise it</h3><ul class="cg-hs-list">{items}</ul>')
    else:
        out.append('<p class="cg-hs-all">Every check that applies passes.</p>')
    if hs["passed"]:
        items = "".join(
            f'<li>{icon("check")}<span class="cg-hs-item"><b>{html.escape(c.name)}</b><span>{_inline(c.found)}</span></span></li>'
            for c in hs["passed"]
        )
        n = len(hs["passed"])
        out.append(f'<details class="cg-hs-more"><summary>{n} {"check passes" if n == 1 else "checks pass"}'
                   f'{icon("chevron")}</summary><ul class="cg-hs-list cg-hs-list--ok">{items}</ul></details>')
    if hs["skipped"]:
        items = "".join(
            f'<li>{icon("dash")}<span class="cg-hs-item"><b>{html.escape(c.name)}</b><span>{_inline(c.found)}</span></span></li>'
            for c in hs["skipped"]
        )
        n = len(hs["skipped"])
        out.append(f'<details class="cg-hs-more"><summary>{n} not counted{icon("chevron")}</summary>'
                   f'<ul class="cg-hs-list cg-hs-list--na">{items}</ul></details>')
    wrong = (f"{REPO}/issues/new?title=" + quote(f"Health score: {p['name']}")
             + "&body=" + quote(f"Project: {p['name']}\nCheck that looks wrong:\nWhat is true instead:\n"))
    out.append(
        '<p class="cg-small">The rank says how much a project is used; the health score says how well it is looked '
        f'after. <a href="../../health/">How it\'s scored</a> · <a href="{html.escape(wrong)}">Report a wrong result</a></p></section>'
    )
    return "".join(out)


def section(p: dict, meta: dict) -> list[str]:
    """The same as :func:`panel`, as the Markdown that text readers and llms.txt get."""
    hs = p.get("hs")
    if not hs:
        return []
    groups = ", ".join(f"{GROUP_NAMES[k]} {e}/{m}" for k, (e, m) in hs["groups"].items() if m)
    out = [
        "## Health score",
        "",
        f"**{hs['score']} of 100** ({hs['label']}). {_standing(hs, meta['health'])} {groups}.",
        "",
        "| Check | Points | What we found |",
        "| --- | --- | --- |",
    ]
    for c in [*hs["todo"], *hs["passed"]]:
        text = c.found + (f" {c.fix}" if c.fix else "")
        how = f" [How]({c.link.replace('../../', '../')})" if c.link and c.missing else ""
        out.append(f"| {c.name} | {round(c.earned)}/{c.points} | {text.replace('|', chr(92) + '|')}{how} |")
    out += ["{.compact}", ""]
    if hs["skipped"]:
        out += ["Not counted: " + "; ".join(f"{c.name.lower()} ({c.found.rstrip('.').lower()})" for c in hs["skipped"]) + ".", ""]
    out += ["The rank says how much a project is used; the health score says how well it is looked after. "
            "[How it's scored](../health.md).", ""]
    return out


# Badges and catalog.json ------------------------------------------------------------


def badge_alt(p: dict) -> str:
    return f"MkDocs Catalog health {p['hs']['score']}/100"


def write_badges(projects: list[dict], g) -> int:
    n = 0
    for p in projects:
        hs = p.get("hs")
        if not hs:
            continue
        message, color = f"{hs['score']}/100", BADGE_COLORS[hs["grade"]]
        g.write(f"badge/{p['slug']}-health.svg", g.badge_svg("health", message, color))
        g.write(f"badge/{p['slug']}-health.json",
                json.dumps({"schemaVersion": 1, "label": "health", "message": message, "color": color.lstrip("#")}) + "\n")
        n += 1
    return n


def badge_html(p: dict, g, icon) -> str:
    """The health badge under the others in a project page's README badge panel."""
    if not p.get("hs"):
        return ""
    image = f"{g.SITE_URL}badge/{p['slug']}-health.svg"
    alt = badge_alt(p)
    md = f"[![{alt}]({image})]({g.SITE_URL}plugins/{p['slug']}/#health)"
    return (
        '<p class="cg-small">Or show its health score:</p>'
        f'<p><img class="cg-badge" src="../../badge/{p["slug"]}-health.svg" alt="{html.escape(alt)}" height="20"></p>'
        f'<div class="cg-cmd cg-cmd--wrap"><code>{html.escape(md)}</code><button type="button" class="cg-copy" '
        f'data-copy="{html.escape(md)}" aria-label="Copy the health badge Markdown">{icon("copy")}'
        f'{icon("check", "cg-copied")}</button></div>'
    )


def badge_lines(p: dict, g) -> list[str]:
    if not p.get("hs"):
        return []
    image = f"{g.SITE_URL}badge/{p['slug']}-health.svg"
    alt = badge_alt(p)
    return [
        "Or show its health score:",
        "",
        f'<p class="catalog-badge"><img src="../../badge/{p["slug"]}-health.svg" alt="{alt}"></p>',
        "",
        "```markdown",
        f"[![{alt}]({image})]({g.SITE_URL}plugins/{p['slug']}/#health)",
        "```",
        "",
    ]


def json_fields(p: dict, g) -> dict:
    hs = p.get("hs")
    if not hs:
        return {"health_score": None}
    return {
        "health_score": hs["score"],
        "health_grade": hs["label"],
        "health_groups": {k: {"earned": e, "of": m} for k, (e, m) in hs["groups"].items() if m},
        "health_to_improve": [
            {"check": c.key, "name": c.name, "missing_points": c.missing, "found": c.found,
             **({"fix": c.fix} if c.fix else {})}
            for c in hs["todo"]
        ],
        "health_badge": f"{g.SITE_URL}badge/{p['slug']}-health.svg",
    }


# The Health page ----------------------------------------------------------------------


def reference(ctx: dict) -> list[tuple[str, str, int, list[tuple[str, int, str]]]]:
    """Every check with its points and what earns them, group by group, for the page."""
    py = f"3.{ctx['python']}"
    rows = {
        "maintenance": [
            ("Recent activity", 13, "A commit in the last year (a release, for a project without a public repository). "
             "Half for one in the last two years, and half for an older project that still builds in the weekly test."),
            ("Recent release", 9, "A release in the last 18 months; half for one in the last three years. Half when "
             f"the last release is over a year old and {UNRELEASED_COMMITS} or more commits have landed in the last 90 days."),
            ("Issues get closed", 9, f"75% of all issues are closed; half from 50%. Needs {MIN_ISSUES} issues, on GitHub."),
            ("Repository is open", 4, "The repository isn't archived."),
        ],
        "compatibility": [
            ("Builds in the weekly test", 14, "A site with the project builds on MkDocs 1.6.1, MkDocs NG and ProperDocs; "
             "a share of the points if it builds on some. The test covers the most used projects."),
            ("Installs on current Python", 6, f"`requires-python` is set and includes Python {py}."),
            ("Says which Python it's tested on", 4, f"Its classifiers name Python 3.{ctx['python'] - 1} or {py}; "
             f"half for 3.{ctx['python'] - 2}."),
            ("Installs with current MkDocs", 6, f"Its `mkdocs` requirement includes MkDocs {ctx['mkdocs']}."),
        ],
        "packaging": [
            ("Names its license", 5, "The package metadata names a license; 3 if only the repository has one."),
            ("PyPI page has a description", 4, "The PyPI page shows a README."),
            ("Links to its source", 3, "The project URLs on PyPI include the repository."),
            ("Links to its changelog", 2, "The project URLs on PyPI include a changelog or release notes."),
            ("Ships a wheel", 3, "The latest release has a wheel, not only a source archive."),
            ("Has the MkDocs classifier", 3, "Plugins and themes have the `Framework :: MkDocs` classifier."),
        ],
        "security": [
            ("No known vulnerabilities", 9, "No advisory on [OSV](https://osv.dev/) is open against the latest release."),
            ("Release can be traced to its source", 6, "The latest release carries a provenance attestation, which "
             "[Trusted Publishing](https://docs.pypi.org/trusted-publishers/) adds."),
        ],
    }
    return [(key, name, sum(pts for _, pts, _ in rows[key]), rows[key]) for key, name, _ in GROUPS]


def common_gaps(projects: list[dict]) -> list[tuple[Check, int, int]]:
    """The checks most projects lose points on: (an example of the check, how many miss it, how many it applies to)."""
    seen: dict[str, list[Check]] = {}
    for p in projects:
        if p.get("hs"):
            for c in p["hs"]["checks"]:
                if c.earned is not None:
                    seen.setdefault(c.key, []).append(c)
    gaps = [(cs[0], sum(bool(c.missing) for c in cs), len(cs)) for cs in seen.values()]
    return sorted((gap for gap in gaps if gap[1]), key=lambda gap: -gap[1] / gap[2])


def distribution(projects: list[dict]) -> list[tuple[str, str, int]]:
    scored = [p["hs"] for p in projects if p.get("hs")]
    return [(key, label, sum(hs["grade"] == key for hs in scored)) for _, key, label in GRADES]


def ranked(projects: list[dict]) -> list[dict]:
    """Scored projects in the catalog's own order (most used first)."""
    return [p for p in projects if p.get("hs")]


def page(projects: list[dict], meta: dict, g) -> str:
    """health.md: how the score works, what the catalog misses most, every project's score."""
    h = meta["health"]
    ctx = h["context"]
    scored = ranked(projects)
    bands = distribution(projects)
    out = [
        "---",
        'seo_title: "MkDocs plugin health scores: how they are worked out"',
        "description: " + json.dumps(
            f"A 0 to 100 health score for {len(scored)} MkDocs plugins, themes and Markdown extensions: "
            "maintenance, compatibility, packaging and security, with what each project could fix."),
        "layout: wide",
        "---",
        "",
        "# Health scores",
        "",
        f"Every project with a PyPI package gets a score from 0 to 100 for how well it is looked after. The rank says "
        "how much a project is used; the health score looks only at what its maintainers decide. Each project page "
        "lists the checks that lost points and what would earn them back.",
        "",
        f"{len(scored)} projects are scored, the median is {h['median']}. "
        + ", ".join(f"{n} are {label.lower()}" if i == 0 else f"{n} {label.lower()}" for i, (_, label, n) in enumerate(bands))
        + f" ({GRADES[0][0]} and up, {GRADES[1][0]} to {GRADES[0][0] - 1}, below {GRADES[1][0]}). "
        f"Packaging data from {h['updated']}, activity from the weekly collection.",
        "",
        "## How it's scored",
        "",
        f"{sum(len(rows) for _, _, _, rows in reference(ctx))} checks in four groups add up to 100 points. A check that can't be judged for a project, such as the "
        "build test for a project outside the most used ones, is left out, and the score is the share of the points "
        f"that do apply. A project with fewer than {MIN_POINTS} points to judge gets no score.",
        "",
    ]
    for key, name, total, rows in reference(ctx):
        question = next(q for k, _, q in GROUPS if k == key)
        out += [f"### {name}: {total} points", "", question, "", "| Check | Points | Full points when |", "| --- | --- | --- |"]
        out += [f"| {check} | {points} | {rule} |" for check, points, rule in rows]
        out += ["{.compact}", ""]
    out += [
        f"\"Current\" is read from the catalog itself: Python {'3.' + str(ctx['python'])} is the newest version that at "
        f"least {round(PYTHON_SHARE * 100)}% of the projects with classifiers name, and MkDocs {ctx['mkdocs']} is the "
        "version the weekly test builds on.",
        "",
        "## What the catalog misses most",
        "",
        "The checks that most projects lose points on. Each is a small change to `pyproject.toml` or the release workflow.",
        "",
        "| Check and fix | Projects that miss it | Share |",
        "| --- | --- | --- |",
    ]
    out += [f"| {c.name}: {TIPS[c.key]} | {n} of {of} | {round(100 * n / of)}% |" for c, n, of in common_gaps(projects)[:8]]
    out += [
        "{.compact}",
        "",
        "## For maintainers",
        "",
        "- Your project's page has the full list under **Health score**: what was found, and what would raise it.",
        "- The data is public and refreshed every Thursday, so a fix shows up within a week of your next release.",
        f"- A result that looks wrong is a bug here: [open an issue]({REPO}/issues/new/choose) and it gets fixed.",
        "- The score has a README badge next to the rank badge, at the end of each project page.",
        f"- The same numbers are in [catalog.json](catalog.json), under `health_score` and `health_to_improve`.",
        "",
        "## All scores",
        "",
        "Most used first.",
        "",
        "| Project | Category | Health | Maintenance | Compatibility | Packaging | Security |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for p in scored:
        groups = " | ".join(f"{e}/{m}" if m else "" for e, m in (p["hs"]["groups"][k] for k, _, _ in GROUPS))
        out.append(f"| [{g.cell(p['name'])}](plugins/{p['slug']}.md) | {g.SHORT_CATEGORIES.get(p['category'], '')} "
                   f"| {p['hs']['score']} | {groups} |")
    out += ["{.compact}", ""]
    return "\n".join(out)

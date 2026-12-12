#!/usr/bin/env python3
"""Find MkDocs plugins and themes on PyPI that the catalog doesn't list yet.

Every package on PyPI whose name contains "mkdocs" is a candidate, and so is
every package released in the last two years that depends on MkDocs (or
ProperDocs, MkDocs NG) or carries the "Framework :: MkDocs" classifier, found
through ClickPy's copy of the PyPI metadata. A candidate
counts as a plugin or theme when the wheel of its latest release declares a
`mkdocs.plugins` or `mkdocs.themes` entry point. Only `entry_points.txt` is
read from the wheel, through HTTP range requests, so a full scan takes a few
minutes and needs no token.

A package is skipped when it is already in projects.yaml, is listed in
discovery/ignore.yaml, or points to a repository the catalog already lists
(forks, re-uploads and renamed repositories). The rule is the same wherever
the code lives:

- Its source can be a public, unarchived repository on GitHub or GitLab.com,
  or any other source page (Codeberg, a self-hosted GitLab or Forgejo) linked
  from PyPI; collect.py reads the forge's data from that page.
- It needs a release in the last two years (--max-age-days), unless people
  still use it a lot: a package with a source and at least --min-downloads-old
  PyPI downloads in the last 30 days gets in however old it is (the website
  shows how long ago its code last changed).
- A package that links no source at all needs a release in the last two years
  and at least --min-downloads downloads in the last 30 days (from ClickPy), so
  empty placeholder packages stay out.

The rest become
projects.yaml entries with a best-guess category: printed by default, written
to a file with --output, or appended to projects.yaml with --add (the weekly
update does this). Set GITHUB_TOKEN for the repository checks.

Usage: discover.py [--add] [--max-added 50] [--output FILE] [--max-age-days 730]
                   [--min-downloads 500] [--min-downloads-old 1000] [--review FILE]
"""

from __future__ import annotations

import argparse
import concurrent.futures
import configparser
import io
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
USER_AGENT = "mkdocs-ng-catalog-discovery (+https://github.com/mkdocs-ng/catalog)"
GITHUB_REPO = re.compile(r"github\.com/([\w.-]+)/([\w.-]+)", re.IGNORECASE)
GITLAB_REPO = re.compile(r"gitlab\.com/((?:[\w.-]+/)+?[\w.-]+?)(?:\.git)?(?:/-/|/?$|[?#])", re.IGNORECASE)
GITLAB_PAGES = re.compile(r"https?://([\w-]+)\.gitlab\.io/([\w.-]+)", re.IGNORECASE)
# Hosts that are not a project's source, so a link there says nothing.
NOT_SOURCE_HOSTS = ("github.com", "pypi.org", "readthedocs", "mkdocs.org", "python.org", "github.io", "gitlab.io")
CLICKPY = "https://sql-clickhouse.clickhouse.com/?user=demo"
SHARED_REVIEW_MIN = 10_000  # downloads a month for a skipped same-repository package to be worth a look
NOT_REPO_OWNERS = {"sponsors", "orgs", "topics", "features", "marketplace"}
# project_urls keys that point to the source, best first.
SOURCE_KEYS = ("source", "source code", "repository", "code", "github", "homepage", "home", "documentation")

# First match wins. Keys are catalog categories, values are regexes matched
# against the package name and summary. Specific words come first; the broad
# ones in WEAK_RULES come last, and a match there is listed for review in the
# weekly release notes.
CATEGORY_RULES = [
    ("ai-llm", r"\bllms?\b|llms\.txt|\bai\b|chatbot|\bgpt\b|openai|\bmcp\b|\brag\b|ask ai|gemini|claude"),
    ("i18n-l10n", r"\bi18n\b|\bl10n\b|translat(?:e|es|ion|ions)\b|multilingual|multi-language|locali[sz]ation"),
    ("versions-repos", r"\bmike\b|versioned|versioning|multi-?version|monorepo|multi-?repo"
                       r"|(?:multiple|several) (?:repos|repositories|sites|docs)"),
    ("nav-pages", r"graph view|interactive graph|network graph|page ?tree"),  # before sitemap and Obsidian
    ("seo-social", r"\bseo\b|open ?graph|\bog[: -]?image|social (?:card|image|shar|media)|twitter card|meta description|sitemap|json-ld"),
    # Markdown syntax that other rules' words (images, links, Obsidian) would otherwise claim.
    ("markdown", r"admonition|callouts?\b|content tabs|\bquiz|pymdown|superfences|custom emojis?"),
    ("blogging", r"\bblog|\brss\b|\bfeeds?\b|newsletter"),
    ("site-conversion", r"\bpdf\b|epub|latex|\bdocx\b|word documents?|confluence|pandoc|\bprint|man ?page"),
    ("api-docs", r"\bapi\b|openapi|swagger|redoc|asyncapi|docstring|autodoc|mkdocstrings|doc generator|graphql|protobuf"
                 r"|\bschema\b|argparse|\bclick\b|typer|\bcli\b|doxygen|typedoc"),
    ("notebooks", r"jupyter|notebook|ipynb|marimo|pyodide|pyscript|runnable|execut|\bexec\b|\brepl\b|playground"),
    ("media", r"lightbox|pan (?:&|and) zoom|panzoom"),  # before diagrams: these also zoom Mermaid images
    ("charts", r"diagram|mermaid|plantuml|\bpuml\b|drawio|draw\.io|excalidraw|kroki|graphviz|\bd2\b|dbml|\berd\b|bpmn|svgbob"
               r"|wavedrom|blockdiag|aafigure|chart|\bplots?\b|vega|matplotlib|mind ?map|markmap"),
    ("html-css", r"minif"),  # before media: minifiers also shrink SVG and PNG files
    ("links-refs", r"cross-?ref|relative paths?|absolute paths?|wiki ?links?|backlinks?|autolinks?|link (?:previews?|cards?)"
                   r"|wikipedia|intersphinx|objects\.inv"),
    ("media", r"\bimages?\b|\bimg\b|gallery|\bfigures?\b|caption|thumbnail|video|youtube|audio|asciinema|\bplayer\b|\bsvg\b|\bzoom"),
    ("snippets-include", r"\bsnippets?\b|external markdown|remote (?:git )?repositor"),  # before git: snippets *from* git
    ("git-info", r"\bgit\b|revision|committer|contributor|author|changelog|release notes|last updated"),
    ("code-exec-templating", r"jinja|macro|template|variable|placeholder|\bhooks?\b|extra ?data"),
    ("quality", r"spell|lint|validat|proofread|languagetool|broken link|link ?check|pytest|\btest"),
    ("links-refs", r"\blinks?\b|redirect|\burls?\b|bibtex|citation|bibliograph|glossary|abbreviation|footnote|wiki|autolink"),
    ("search-toc", r"\bsearch|\btoc\b|table of contents"),
    # File selection, not inclusion: before snippets' "include".
    ("site-management", r"\bexclud|file ?filter|encrypt|build cache|per-branch|pre-build|before (?:each |the )?build"),
    ("snippets-include", r"include|snippet|embed|\bimport|external|reuse|partial"),
    ("integrations", r"obsidian|notion|jira|slack|github|gitlab|sphinx|backstage|techdocs|readthedocs|hugo|docusaurus|zensical|analytics"),
]
WEAK_RULES = [
    ("nav-pages", r"\bnav|navigation|pages?\b|sidebar|section|breadcrumb|\btags?\b|categor|ordering|index"),
    ("html-css", r"\bhtml\b|\bcss\b|minif|style|font|icon|\bemoji|dark mode|light/dark|toggle|meta"),
    ("site-management", r"build|deploy|cache|serve|draft|exclude|filter|\benv\b|config|\blog"),
    ("markdown", r"markdown|admonition|callout|tabs?\b|superfences|pymdown|extension|syntax|highlight|math|katex|mathjax"),
]


def get(url: str, byte_range: str | None = None, attempts: int = 3) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    if byte_range:
        request.add_header("Range", byte_range)
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.read()
        except urllib.error.HTTPError as e:
            if e.code == 404 or attempt == attempts - 1:
                raise
        except OSError:
            if attempt == attempts - 1:
                raise
        time.sleep(2**attempt)
    raise AssertionError("unreachable")


class RemoteFile(io.RawIOBase):
    """A read-only file over HTTP range requests, enough for zipfile."""

    def __init__(self, url: str, size: int):
        self.url, self.size, self.pos = url, size, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = 0) -> int:
        self.pos = (offset, self.pos + offset, self.size + offset)[whence]
        return self.pos

    def readinto(self, buffer) -> int:
        if self.pos >= self.size or not len(buffer):
            return 0
        end = min(self.pos + len(buffer), self.size) - 1
        data = get(self.url, f"bytes={self.pos}-{end}")
        buffer[: len(data)] = data
        self.pos += len(data)
        return len(data)


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def wheel_entry_points(url: str, size: int) -> dict[str, list[str]]:
    with zipfile.ZipFile(io.BufferedReader(RemoteFile(url, size), buffer_size=64 * 1024)) as wheel:
        names = [n for n in wheel.namelist() if n.endswith(".dist-info/entry_points.txt")]
        if not names:
            return {}
        parser = configparser.ConfigParser(delimiters=("=",), interpolation=None)
        parser.optionxform = str
        parser.read_string(wheel.read(names[0]).decode("utf-8", "replace"))
        return {section: list(parser[section]) for section in parser.sections()}


def github_repo(info: dict) -> str | None:
    for url in source_links(info):
        match = GITHUB_REPO.search(url)
        if match and match.group(1).lower() not in NOT_REPO_OWNERS:
            repo = match.group(2).removesuffix(".git").rstrip(".")
            return f"{match.group(1)}/{repo}"
    return None


def source_links(info: dict) -> list[str]:
    urls = {k.lower(): v for k, v in (info.get("project_urls") or {}).items() if v}
    return [urls[k] for k in SOURCE_KEYS if k in urls] + list(urls.values()) + [info.get("home_page") or ""]


def gitlab_repo(info: dict) -> str | None:
    """A GitLab.com project path from the package's links, if it has one."""
    for url in source_links(info):
        if match := GITLAB_REPO.search(url):
            return match.group(1).rstrip("/")
        if match := GITLAB_PAGES.match(url):
            return f"{match.group(1)}/{match.group(2)}"
    return None


def source_page(info: dict) -> str | None:
    """Any other link that looks like the project's source or home page."""
    for url in source_links(info):
        if url.startswith("http") and not any(host in url.lower() for host in NOT_SOURCE_HOSTS):
            return url
    return None


def canonical_gitlab(repo: str) -> str | None:
    """The GitLab.com project's current path, or None if it is gone, private or archived."""
    url = "https://gitlab.com/api/v4/projects/" + urllib.parse.quote(repo, safe="")
    try:
        data = json.loads(get(url))
    except Exception as e:  # noqa: BLE001 - tried again next week
        print(f"  could not check gitlab.com/{repo}: {e}", file=sys.stderr)
        return None
    if data.get("archived") or data.get("visibility", "public") != "public":
        return None
    return data["path_with_namespace"]


def monthly_downloads(names: list[str]) -> dict[str, int] | None:
    """PyPI downloads in the last 30 days per package, from ClickPy; None if it can't be reached."""
    if not names:
        return {}
    listed = ", ".join("'" + normalize(n).replace("'", "") + "'" for n in names)
    sql = (
        "SELECT project, sum(count) FROM pypi.pypi_downloads_per_day "
        f"WHERE date >= today() - 30 AND project IN ({listed}) GROUP BY project FORMAT TSV"
    )
    request = urllib.request.Request(CLICKPY, data=sql.encode(), headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            rows = response.read().decode().splitlines()
    except OSError as e:
        print(f"  could not get downloads from ClickPy: {e}", file=sys.stderr)
        return None
    return {project: int(count) for project, count in (row.split("\t") for row in rows if row)}


def mkdocs_dependents(max_age_days: int) -> set[str]:
    """Packages without "mkdocs" in the name that depend on MkDocs or say they are for it."""
    requirement = r"^(mkdocs|properdocs|mkdocs-ng)\\s*([<>=!~( ;\\[]|$)"
    sql = (
        "SELECT DISTINCT name FROM pypi.projects "
        "WHERE positionCaseInsensitive(name, 'mkdocs') = 0 "
        f"AND upload_time > now() - INTERVAL {int(max_age_days)} DAY "
        "AND (has(classifiers, 'Framework :: MkDocs') OR arrayExists(r -> match(lower(r), "
        f"'{requirement}') AND NOT match(lower(r), 'extra *=='), requires_dist)) FORMAT TSV"
    )
    request = urllib.request.Request(CLICKPY, data=sql.encode(), headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return {line for line in response.read().decode().splitlines() if line}
    except OSError as e:
        print(f"  could not get MkDocs dependents from ClickPy: {e}", file=sys.stderr)
        return set()


def guess_category(name: str, summary: str, is_theme: bool) -> tuple[str | None, bool]:
    """The best-guess category, and whether that guess is sure enough."""
    if is_theme:
        return "theming", True
    text = f"{name.replace('-', ' ')} {summary}".lower()
    for rules, sure in ((CATEGORY_RULES, True), (WEAK_RULES, False)):
        for category, pattern in rules:
            if re.search(pattern, text):
                return category, sure
    return None, False


# GitHub repository descriptions seen by canonical_repo. The catalog shows a
# project's GitHub description; a new project whose repository has none gets its PyPI
# summary written into projects.yaml instead, so its card isn't blank.
REPO_DESCRIPTIONS: dict[str, str] = {}


def canonical_repo(repo: str) -> str | None:
    """The repository's current owner/name, or None if GitHub doesn't have it.

    A project whose repository is gone gets no data, and a renamed repository
    may turn out to be one the catalog already lists. Set GITHUB_TOKEN for a
    higher rate limit; a failed check also returns None, so the package is
    simply tried again next week.
    """
    request = urllib.request.Request(f"https://api.github.com/repos/{repo}", headers={"User-Agent": USER_AGENT})
    if token := os.environ.get("GITHUB_TOKEN"):
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # follows renames
            data = json.loads(response.read())
    except OSError as e:
        print(f"  could not check {repo}: {e}", file=sys.stderr)
        return None
    if data.get("private") or data.get("archived"):
        return None
    REPO_DESCRIPTIONS[data["full_name"].lower()] = (data.get("description") or "").strip()
    return data["full_name"]


def inspect(name: str) -> dict:
    """PyPI metadata and entry points of the latest release, or an error."""
    try:
        data = json.loads(get(f"https://pypi.org/pypi/{name}/json"))
    except Exception as e:  # noqa: BLE001 - reported, not fatal
        return {"name": name, "error": f"metadata: {e}"}
    info, files = data["info"], data.get("urls") or []
    result = {
        "name": info["name"],
        "summary": (info.get("summary") or "").strip(),
        "released": min((f["upload_time_iso_8601"] for f in files), default=None),
        "github_id": github_repo(info),
        "gitlab_id": gitlab_repo(info),
        "homepage": source_page(info),
        "yanked": all(f.get("yanked") for f in files) if files else False,
    }
    wheels = [f for f in files if f["packagetype"] == "bdist_wheel"]
    if not wheels:
        result["error"] = "no wheel"
        return result
    try:
        result["entry_points"] = wheel_entry_points(wheels[0]["url"], wheels[0]["size"])
    except Exception as e:  # noqa: BLE001
        result["error"] = f"wheel: {e}"
    return result


def catalog_ids(config: dict) -> tuple[set[str], set[str]]:
    pypi, repos = set(), set()
    for project in config["projects"]:
        if project.get("pypi_id"):
            pypi.add(normalize(project["pypi_id"]))
        for key in ("github_id", "gitlab_id"):
            if project.get(key):
                repos.add(project[key].lower())
    return pypi, repos


def to_project(package: dict, category: str | None) -> dict:
    entry_points = package["entry_points"]
    project = {"name": package["name"]}
    plugins = entry_points.get("mkdocs.plugins", [])
    themes = entry_points.get("mkdocs.themes", [])
    if themes:
        project["mkdocs_theme"] = themes[0] if len(themes) == 1 else themes
    if plugins:
        project["mkdocs_plugin"] = plugins[0] if len(plugins) == 1 else plugins
    github = package.get("github_id")
    if package.get("summary") and not (github and REPO_DESCRIPTIONS.get(github.lower())):
        project["description"] = package["summary"]
    for key in ("github_id", "gitlab_id", "homepage"):
        if package.get(key):
            project[key] = package[key]
    project["pypi_id"] = package["name"].replace("_", "-")
    labels = (["theme"] if themes else []) + (["plugin"] if plugins else [])
    project["labels"] = labels
    if category:
        project["category"] = category
    return project


class EntryPoints:
    """Plugin and theme names already taken, with check_projects.py's rules.

    When two projects provide the same name, MkDocs loads only one of them, so
    the later project must say `shadowed: [mkdocs_plugin]` (or `mkdocs_theme`).
    """

    def __init__(self):
        self.taken = {"mkdocs_plugin": set(), "mkdocs_theme": set()}

    def claim(self, project: dict) -> list[str]:
        shadowed = []
        for kind, taken in self.taken.items():
            items = project.get(kind) or []
            items = [items] if isinstance(items, str) else items
            clash = False
            for item in items:
                if item in taken or (kind == "mkdocs_plugin" and item.split("/")[-1] in taken):
                    clash = True
                else:
                    taken.add(item)
            if clash:
                shadowed.append(kind)
        return shadowed


def project_yaml(project: dict) -> str:
    """One projects.yaml entry, with lists in flow style like the rest of the file."""
    lines = []
    for key, value in project.items():
        if isinstance(value, list):
            value = "[" + ", ".join(yaml.safe_dump(v, default_style=None).strip().removesuffix("...").strip() for v in value) + "]"
        else:
            value = yaml.safe_dump(value, allow_unicode=True, width=1000).strip().removesuffix("...").strip()
        lines.append(("- " if not lines else "  ") + f"{key}: {value}")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--max-age-days", type=int, default=730, help="skip packages without a newer release")
    parser.add_argument("--output", type=Path, help="write the candidates to this file")
    parser.add_argument("--add", action="store_true", help="append the candidates to projects.yaml")
    parser.add_argument("--max-added", type=int, default=50, help="with --add, refuse to add more than this")
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--min-downloads", type=int, default=500,
                        help="downloads in 30 days a package needs when it links no source")
    parser.add_argument("--min-downloads-old", type=int, default=1000,
                        help="downloads in 30 days a package with a source needs when its last release is older")
    parser.add_argument("--review", type=Path, help="with --add, write the unsure categories to this Markdown file")
    args = parser.parse_args()

    config = yaml.safe_load((ROOT / "projects.yaml").read_text())
    known_pypi, known_repos = catalog_ids(config)
    categories = {c["category"] for c in config["categories"]}
    taken = EntryPoints()
    for project in config["projects"]:
        taken.claim(project)
    ignore_file = ROOT / "discovery" / "ignore.yaml"
    ignored = {normalize(n) for n in (yaml.safe_load(ignore_file.read_text()) or [])} if ignore_file.exists() else set()

    index = json.loads(
        urllib.request.urlopen(
            urllib.request.Request(
                "https://pypi.org/simple/",
                headers={"Accept": "application/vnd.pypi.simple.v1+json", "User-Agent": USER_AGENT},
            ),
            timeout=120,
        ).read()
    )
    named = {p["name"] for p in index["projects"] if "mkdocs" in p["name"].lower()}
    dependents = mkdocs_dependents(args.max_age_days)
    names = sorted(named | dependents, key=str.lower)
    todo = [n for n in names if normalize(n) not in known_pypi and normalize(n) not in ignored]
    print(f"{len(named)} PyPI packages named *mkdocs*, {len(dependents)} others that depend on MkDocs; "
          f"{len(todo)} not in the catalog or ignore list", file=sys.stderr)

    with concurrent.futures.ThreadPoolExecutor(args.workers) as pool:
        packages = list(pool.map(inspect, todo))

    cutoff = (datetime.now(timezone.utc) - timedelta(days=args.max_age_days)).isoformat()
    skipped: dict[str, list[str]] = {}

    def still_used(package: dict) -> bool:
        """An old package with a source that people still download a lot."""
        has_source = package["github_id"] or package["gitlab_id"] or package["homepage"]
        return bool(has_source) and downloads is not None and \
            downloads.get(normalize(package["name"]), 0) >= args.min_downloads_old
    # Downloads decide for packages without a source and for old ones.
    usable = [p for p in packages
              if not p.get("error") and (p.get("entry_points") or {}).keys() & {"mkdocs.plugins", "mkdocs.themes"}]
    weighed = [p["name"] for p in usable
               if not (p["github_id"] or p["gitlab_id"] or p["homepage"]) or (p["released"] or "") < cutoff]
    downloads = monthly_downloads(weighed)

    candidates, seen_repos = [], set()
    for package in sorted(packages, key=lambda p: p.get("released") or "", reverse=True):
        entry_points = package.get("entry_points") or {}
        is_theme = "mkdocs.themes" in entry_points
        repo = None
        if package.get("error"):
            reason = package["error"].split(":")[0]
        elif not is_theme and "mkdocs.plugins" not in entry_points:
            reason = "no mkdocs entry point"
        elif package["yanked"]:
            reason = "yanked"
        elif (package["released"] or "") < cutoff and not still_used(package):
            reason = f"no release in {args.max_age_days} days and under {args.min_downloads_old} downloads a month"
        elif package["github_id"] and not (repo := canonical_repo(package["github_id"])):
            reason = "GitHub repository not found or not checked"
        elif not package["github_id"] and package["gitlab_id"] and not (repo := canonical_gitlab(package["gitlab_id"])):
            reason = "GitLab repository not found or not checked"
        elif repo and repo.lower() in known_repos:
            reason = "repository already listed"
        elif repo and repo.lower() in seen_repos:
            reason = "same repository as another candidate"
        elif not (repo or package["homepage"]) and downloads is None:
            reason = "no source link, downloads not checked"
        elif not (repo or package["homepage"]) and downloads.get(normalize(package["name"]), 0) < args.min_downloads:
            reason = f"no source link and under {args.min_downloads} downloads a month"
        else:
            if package["github_id"]:
                package["github_id"], package["gitlab_id"], package["homepage"] = repo, None, None
            elif package["gitlab_id"]:
                package["gitlab_id"], package["homepage"] = repo, None
            if repo:
                seen_repos.add(repo.lower())
            category, sure = guess_category(package["name"], package["summary"], is_theme)
            category = category if category in categories else None
            package["unsure"] = not (category and sure)
            project = to_project(package, category)
            shadowed = taken.claim(project)
            if shadowed:
                project = {**project, "shadowed": shadowed}
                project["labels"] = project.pop("labels")  # keep labels and category last
                if "category" in project:
                    project["category"] = project.pop("category")
            candidates.append((package, project))
            continue
        skipped.setdefault(reason, []).append(package["name"])

    # A package whose repository the catalog already lists is usually a fork or
    # a re-upload, but it can also be the old name of a renamed project that
    # sites still use (mkdocs-awesome-pages-plugin, now awesome-nav). The popular
    # ones go to the release notes for a person to decide.
    review: list[str] = []
    shared = skipped.get("repository already listed", [])
    shared_downloads = monthly_downloads(shared) or {}
    popular = sorted((n for n in shared if shared_downloads.get(normalize(n), 0) >= SHARED_REVIEW_MIN),
                     key=lambda n: -shared_downloads[normalize(n)])
    if popular:
        review += ["", "## Same repository as a listed project", "",
                   "Skipped because the catalog already lists their repository, but popular enough to check: "
                   "an old name of a renamed project may deserve its own entry, with a pointer to the new one "
                   "in `data/replacements.yaml`.", ""]
        review += [f"- [{n}](https://pypi.org/project/{n}/): {shared_downloads[normalize(n)]:,} downloads in "
                   "the last 30 days" for n in popular]

    entries = []
    for package, project in candidates:
        note = f"# {package['released'][:10]}: {package['summary']}".rstrip()
        entries.append(f"{note}\n{project_yaml(project)}")
    text = "\n".join(entries)

    for reason, items in sorted(skipped.items(), key=lambda kv: -len(kv[1])):
        print(f"  skipped {len(items):4} {reason}", file=sys.stderr)
    print(f"{len(candidates)} new plugins and themes", file=sys.stderr)
    for package, project in candidates:
        print(f"  + {package['name']} ({project.get('category', 'others')})", file=sys.stderr)

    if args.output:
        args.output.write_text(text)
    if args.add and candidates:
        if len(candidates) > args.max_added:
            print(f"Refusing to add {len(candidates)} projects at once (--max-added {args.max_added})", file=sys.stderr)
            return 1
        projects_file = ROOT / "projects.yaml"
        current = projects_file.read_text().rstrip("\n")
        # Comments become part of projects.yaml, so keep only the entries.
        added = "\n".join(project_yaml(project).rstrip("\n") for _, project in candidates)
        projects_file.write_text(f"{current}\n{added}\n")
        yaml.safe_load(projects_file.read_text())  # still valid YAML
        unsure = [(package, project) for package, project in candidates if package["unsure"]]
        if unsure:
            titles = {c["category"]: c["title"] for c in config["categories"]}
            review += ["", "## Check these categories", "",
                       "Added this week with a guessed category. Fix any that are wrong in `projects.yaml`.", ""]
            for package, project in unsure:
                where = titles.get(project.get("category"), "Others")
                review.append(f"- [{project['name']}](https://pypi.org/project/{package['name']}/): {where}")
    if args.review and review:
        args.review.write_text("\n".join(review) + "\n")
    if not args.output and not args.add:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())

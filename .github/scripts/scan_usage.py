#!/usr/bin/env python3
"""Count which catalog projects public MkDocs sites use, into data/usage.json.

GitHub code search finds every public ``mkdocs.yml`` (and ``mkdocs.yaml``) on
the default branch of a repository that is not a fork. This script reads each
one and notes its theme, plugins and Markdown extensions, maps those names to
catalog projects (through the ``mkdocs_theme``, ``mkdocs_plugin`` and
``markdown_extension`` fields of the newest ``history/*_projects.csv``) and
writes, per project:

- ``repos``: how many repositories use it (a repository counts once, however
  many ``mkdocs.yml`` files it has; the project's own repository doesn't count);
- ``notable``: the most starred of those repositories;
- ``with``: the projects most often used next to it;

``unknown`` lists the plugin names sites use that no catalog project provides,
which points discovery at what the catalog is missing;

and, for the whole scan, the most common pairs of plugins and a short weekly
history of the counts, so the website can show how use grows.

Code search returns at most 1,000 results per query, so the search is split by
file size until every slice fits; it allows 10 requests a minute, so a full
scan takes two to three hours. Files are fetched from raw.githubusercontent.com
and remembered by their blob SHA in a cache file (--cache), so the next week only
fetches the files that changed. The search state is saved to --state as it
goes, so an interrupted scan can carry on where it stopped, and the size slices
of a finished search go to --plan, so the next search skips most of the
splitting.

MkDocs NG's own projects (OWN) are left out: the catalog doesn't rank them.

Needs a token that can use code search (a personal access token; the
workflow token can't search other repositories) in GITHUB_TOKEN. Stars come
from the GraphQL API, or from repository search, 100 repositories at a time,
when GraphQL isn't available.

Usage: scan_usage.py [--out data/usage.json] [--cache FILE] [--state FILE] [--plan FILE]
                     [--budget-minutes 330] [--check FILE]
"""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
API = "https://api.github.com"
USER_AGENT = "mkdocs-ng-catalog-usage (+https://github.com/mkdocs-ng/catalog)"
FILENAMES = ("mkdocs.yml", "mkdocs.yaml")
MAX_SIZE = 400_000  # code search skips files over 384 KB
SEARCH_LIMIT = 1000  # results code search returns for one query
SEARCH_INTERVAL = 6.2  # seconds between searches: 10 a minute
SLICE_TARGET = 850  # files per slice to aim for, leaving room for growth
OWN = {"mkdocs-ng", "mkdocs-sumi", "mkdocs-ng-material"}
# Names that come with MkDocs or Python-Markdown, not from a catalog project.
BUILTIN_PLUGINS = {"search"}
# Material for MkDocs ships more plugins than the catalog entry names (some came
# from Insiders); sites turn them on as "privacy" or "material/privacy".
MATERIAL_PLUGINS = {"blog", "group", "info", "meta", "offline", "optimize", "privacy", "projects", "social", "tags",
                    "typeset"}
NOTABLE = 8  # most starred users kept per project
NOTABLE_MIN_STARS = 50
WITH = 8  # projects listed as "often used with" (the website drops near-universal ones)
PAIRS = 60
HISTORY = 26  # weekly counts kept for trends
UNKNOWN = 50  # plugin names not in the catalog, most used first
REPO_BATCH = 100  # repositories per search when GraphQL isn't available
REPO_SEARCH_INTERVAL = 2.1  # repository search allows 30 requests a minute


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def as_list(value: str) -> list[str]:
    value = (value or "").strip()
    if value.startswith("["):
        return [v.strip().strip("'\"") for v in value[1:-1].split(",") if v.strip()]
    return [value] if value else []


# --- Catalog names -----------------------------------------------------------


def catalog_names(csv_path: Path | None = None) -> dict:
    """Theme, plugin and extension names → the PyPI name of the project that provides them.

    When two projects claim a name (a fork and its original, say), the more
    downloaded one gets it. Also returns each project's GitHub repository.
    """
    csv_path = csv_path or sorted((ROOT / "history").glob("*_projects.csv"))[-1]
    with csv_path.open(encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r.get("show", "True") == "True" and r.get("pypi_id")]
    rows.sort(key=lambda r: -float(r.get("monthly_downloads") or 0))
    names: dict[str, dict[str, str]] = {"theme": {}, "plugin": {}, "extension": {}}
    repos: dict[str, str] = {}
    for r in rows:
        pypi = normalize(r["pypi_id"])
        if pypi in OWN:
            continue
        for kind, column in (("theme", "mkdocs_theme"), ("plugin", "mkdocs_plugin"), ("extension", "markdown_extension")):
            for name in as_list(r.get(column, "")):
                if name and name not in BUILTIN_PLUGINS:
                    names[kind].setdefault(name, pypi)
        match = re.search(r"github\.com/([\w.-]+/[\w.-]+)", r.get("github_url", ""))
        if match:
            repos.setdefault(pypi, match.group(1).lower())
    material = names["theme"].get("material")
    if material:
        for name in MATERIAL_PLUGINS:
            names["plugin"].setdefault(f"material/{name}", material)
    # "pymdownx.emoji" when the project lists some pymdownx.* names: one
    # package owns the whole dotted namespace.
    prefixes: dict[str, set[str]] = {}
    for name, pypi in names["extension"].items():
        if "." in name:
            prefixes.setdefault(name.split(".")[0], set()).add(pypi)
    names["prefix"] = {k: next(iter(v)) for k, v in prefixes.items() if len(v) == 1}
    return {"names": names, "repos": repos}


class Loader(yaml.SafeLoader):
    """Reads mkdocs.yml files that use !ENV, !!python/name and other tags."""


def _any_tag(loader: yaml.SafeLoader, suffix: str, node: yaml.Node):
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    return loader.construct_mapping(node)


Loader.add_multi_constructor("!", _any_tag)
Loader.add_multi_constructor("tag:yaml.org,2002:python/", _any_tag)


def _entries(value) -> list[str]:
    """Names from a plugins or markdown_extensions value: a list of names or one-key dicts, or a dict."""
    out = []
    if isinstance(value, dict):
        value = list(value)
    if not isinstance(value, list):
        return out
    for item in value:
        if isinstance(item, str):
            out.append(item.strip())
        elif isinstance(item, dict) and len(item) >= 1:
            out.append(str(next(iter(item))).strip())
    return [n for n in out if n and len(n) < 100]


def parse_config(text: str) -> dict | None:
    """The theme, plugins and Markdown extensions a mkdocs.yml names, or None if it isn't one."""
    try:
        config = yaml.load(text, Loader=Loader)  # noqa: S506 - a SafeLoader subclass
    except yaml.YAMLError:
        return None
    if not isinstance(config, dict) or "site_name" not in config:
        return None
    theme = config.get("theme")
    if isinstance(theme, dict):
        theme = theme.get("name")
    return {
        "t": str(theme).strip() if isinstance(theme, str) and theme.strip() else "",
        "p": _entries(config.get("plugins")),
        "x": _entries(config.get("markdown_extensions")),
    }


def projects_in(parsed: dict, catalog: dict, unknown: set | None = None) -> set[str]:
    """The catalog projects one parsed mkdocs.yml uses; plugin names no project
    provides go into unknown."""
    names = catalog["names"]
    found = set()
    theme = parsed["t"]
    if theme in names["theme"]:
        found.add(names["theme"][theme])
    for plugin in parsed["p"]:
        # MkDocs resolves "tags" to "material/tags" when the theme is material.
        key = f"{theme}/{plugin}" if theme and "/" not in plugin and f"{theme}/{plugin}" in names["plugin"] else plugin
        if key in names["plugin"]:
            found.add(names["plugin"][key])
        elif unknown is not None and plugin not in BUILTIN_PLUGINS and re.fullmatch(r"[\w./-]{1,60}", plugin):
            unknown.add(plugin)
    for ext in parsed["x"]:
        if ext in names["extension"]:
            found.add(names["extension"][ext])
        elif "." in ext and ext.split(".")[0] in names["prefix"]:
            found.add(names["prefix"][ext.split(".")[0]])
    return found


# --- GitHub ------------------------------------------------------------------


class GitHub:
    def __init__(self, token: str):
        self.token = token
        self.last_search = 0.0

    def request(self, url: str, data: bytes | None = None, attempts: int = 6):
        headers = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json", "Authorization": f"Bearer {self.token}"}
        for attempt in range(attempts):
            request = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    return json.loads(response.read())
            except urllib.error.HTTPError as e:
                limited = e.code == 429 or (e.code == 403 and (
                    e.headers.get("Retry-After") or e.headers.get("X-RateLimit-Remaining") == "0"
                    or b"rate limit" in e.read().lower()))
                if limited and attempt < attempts - 1:
                    retry = e.headers.get("Retry-After")
                    reset = e.headers.get("X-RateLimit-Reset")
                    if retry:
                        wait = int(retry) + 1
                    elif e.headers.get("X-RateLimit-Remaining") == "0" and reset:
                        wait = max(int(reset) - time.time(), 0) + 2
                    else:
                        wait = 60 * (attempt + 1)
                    print(f"  rate limited, waiting {wait:.0f}s", file=sys.stderr)
                    time.sleep(min(wait, 900))
                    continue
                if e.code >= 500 and attempt < attempts - 1:
                    time.sleep(10 * (attempt + 1))
                    continue
                raise
            except OSError:
                if attempt == attempts - 1:
                    raise
                time.sleep(10 * (attempt + 1))
        raise AssertionError("unreachable")

    def search(self, query: str, page: int = 1, per_page: int = 100) -> dict:
        wait = self.last_search + SEARCH_INTERVAL - time.time()
        if wait > 0:
            time.sleep(wait)
        self.last_search = time.time()
        params = urllib.parse.urlencode({"q": query, "per_page": per_page, "page": page})
        return self.request(f"{API}/search/code?{params}")


def slice_query(filename: str, lo: int, hi: int) -> str:
    return f"site_name filename:{filename} size:{lo}..{hi}"


def split(filename: str, lo: int, hi: int, total: int) -> list[list]:
    """Equal-width parts that should each hold about SLICE_TARGET files."""
    parts = min(-(-total // SLICE_TARGET), hi - lo + 1)
    if hi > 4 * max(lo, 1):
        # Most files are small: a wide range gets parts of equal ratio, not width.
        base = max(lo, 1)
        edges = sorted({lo, *(round(base * ((hi + 1) / base) ** (i / parts)) for i in range(1, parts)), hi + 1})
    else:
        edges = [lo + round(i * (hi - lo + 1) / parts) for i in range(parts + 1)]
    return [[filename, a, b - 1] for a, b in zip(edges, edges[1:]) if b > a]


def search_all(gh: GitHub, state: dict, state_path: Path | None, deadline: float, plan: list | None = None) -> None:
    """Fill state["files"] with every mkdocs.yml code search finds, slice by slice.

    The slices start from the last scan's (plan), so most need no splitting;
    the ones that are done are kept in state["plan"] for the next scan.
    """
    files = state.setdefault("files", {})
    todo = state.setdefault("todo", [list(x) for x in plan] if plan else [[f, 0, MAX_SIZE] for f in FILENAMES])
    done = state.setdefault("plan", [])
    state.setdefault("capped", 0)
    while todo and time.time() < deadline:
        filename, lo, hi = todo[0]
        query = slice_query(filename, lo, hi)
        first = gh.search(query, per_page=100)
        total = first["total_count"]
        if total > SEARCH_LIMIT and hi > lo:
            print(f"  {query}: {total} files, splitting", file=sys.stderr)
            todo[0:1] = split(filename, lo, hi, total)
            continue
        if total > SEARCH_LIMIT:
            state["capped"] += total - SEARCH_LIMIT
        pages = [first]
        for page in range(2, min(-(-total // 100), SEARCH_LIMIT // 100) + 1):
            if time.time() >= deadline:
                return
            pages.append(gh.search(query, page=page))
        for result in pages:
            for item in result.get("items", []):
                if item["name"] not in FILENAMES:
                    continue  # mkdocs.yml~, mkdocs.yml.j2 and the like
                repo = item["repository"]
                commit = re.search(r"/blob/([0-9a-f]{40})/", item["html_url"])
                files[f"{repo['full_name']}/{item['path']}"] = {
                    "repo": repo["full_name"],
                    "node": repo.get("node_id", ""),
                    "org": (repo.get("owner") or {}).get("type") == "Organization",
                    "path": item["path"],
                    "sha": item["sha"],
                    "ref": commit.group(1) if commit else "HEAD",
                }
        done.append([filename, lo, hi, total])
        todo.pop(0)
        print(f"  {query}: {total} files, {len(files)} so far, {len(todo)} slices left", file=sys.stderr)
        if state_path:
            state_path.write_text(json.dumps(state), encoding="utf-8")


def fetch_raw(f: dict, token: str) -> str | None:
    """The file's text, or None if it is gone. The token raises the rate limit; a
    token raw.githubusercontent.com doesn't take gets a 404, so that is retried without."""
    path = urllib.parse.quote(f["path"])
    url = f"https://raw.githubusercontent.com/{f['repo']}/{f['ref']}/{path}"
    headers = {"User-Agent": USER_AGENT}
    if token:
        headers["Authorization"] = f"token {token}"
    request = urllib.request.Request(url, headers=headers)
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.read(MAX_SIZE).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code in (401, 404):
                return fetch_raw(f, "") if token else None
            if e.code == 429:
                time.sleep(30 * (attempt + 1))
                continue
            if attempt == 3:
                return None
        except OSError:
            if attempt == 3:
                return None
        time.sleep(2**attempt)
    return None


def fetch_all(files: dict, cache: dict, token: str, deadline: float, jobs: int = 8) -> None:
    """Parse every file not in the cache yet; the cache maps blob SHA → parsed names (or None)."""
    todo = [f for f in files.values() if f["sha"] not in cache]
    print(f"Fetching {len(todo)} of {len(files)} files ({len(files) - len(todo)} unchanged)", file=sys.stderr)
    done = 0
    with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
        futures = {}
        for f in todo:
            futures[pool.submit(fetch_raw, f, token)] = f
        for future in concurrent.futures.as_completed(futures):
            f = futures[future]
            text = future.result()
            if text is not None:
                cache[f["sha"]] = parse_config(text)
            done += 1
            if done % 2000 == 0:
                print(f"  fetched {done}", file=sys.stderr)
            if time.time() >= deadline:
                for other in futures:
                    other.cancel()
                break


def stars_for(gh: GitHub, repos: dict[str, dict], deadline: float, stars: dict[str, int] | None = None,
              save=None) -> dict[str, int]:
    """Star counts by repository, through GraphQL in batches of 100, or repository search.

    stars holds counts found before an interruption; save() is called now and
    then so a new run can carry on."""
    stars = stars if stars is not None else {}
    nodes = [(name, r["node"]) for name, r in repos.items() if r.get("node")]
    query = "query($ids:[ID!]!){nodes(ids:$ids){... on Repository{nameWithOwner stargazerCount}}}"
    try:
        for i in range(0, len(nodes), 100):
            batch = nodes[i : i + 100]
            body = json.dumps({"query": query, "variables": {"ids": [n for _, n in batch]}}).encode()
            # The first call finds out whether GraphQL works at all, so it isn't retried.
            data = gh.request(f"{API}/graphql", body, attempts=1 if i == 0 else 6)
            for node in (data.get("data") or {}).get("nodes") or []:
                if node:
                    stars[node["nameWithOwner"].lower()] = node["stargazerCount"]
        return stars
    except urllib.error.HTTPError as e:
        print(f"GraphQL not available ({e.code}); asking repository search instead", file=sys.stderr)
    # Repository search takes many repo: qualifiers at once and returns their stars.
    names = sorted(n for n in repos if n.lower() not in stars)
    last = 0.0
    for i in range(0, len(names), REPO_BATCH):
        if save and i and i % (REPO_BATCH * 50) == 0:
            save()
            print(f"  stars: {i} of {len(names)} repositories", file=sys.stderr)
        if time.time() >= deadline:
            print("::warning::Ran out of time looking up stars; some notable users are missing", file=sys.stderr)
            break
        wait = last + REPO_SEARCH_INTERVAL - time.time()
        if wait > 0:
            time.sleep(wait)
        last = time.time()
        query = " ".join(f"repo:{n}" for n in names[i : i + REPO_BATCH])
        try:
            data = gh.request(f"{API}/search/repositories?" + urllib.parse.urlencode({"q": query, "per_page": 100}))
        except urllib.error.HTTPError as e:
            print(f"  repository search failed ({e.code}), skipping {REPO_BATCH} repositories", file=sys.stderr)
            continue
        found = {item["full_name"].lower(): item["stargazers_count"] for item in data.get("items", [])}
        # Repositories search doesn't return (renamed, gone) count as 0, so they aren't asked again.
        stars.update({n.lower(): 0 for n in names[i : i + REPO_BATCH]} | found)
    return stars


# --- Counting ----------------------------------------------------------------


def summarize(files: dict, cache: dict, catalog: dict, stars: dict[str, int] | None = None) -> dict:
    """Per-project repository counts, notable users and pairs from the parsed files."""
    by_repo: dict[str, set[str]] = {}
    unknown_by_repo: dict[str, set[str]] = {}
    parsed_files = 0
    for f in files.values():
        parsed = cache.get(f["sha"])
        if not parsed:
            continue
        parsed_files += 1
        by_repo.setdefault(f["repo"], set()).update(projects_in(parsed, catalog, unknown_by_repo.setdefault(f["repo"], set())))
    unknown = Counter(name for names in unknown_by_repo.values() for name in names)
    own_repo = catalog["repos"]
    for repo, used in by_repo.items():
        used -= {p for p in used if own_repo.get(p) == repo.lower()}

    counts: Counter = Counter()
    pairs: Counter = Counter()
    users: dict[str, list[str]] = {}
    themes = set(catalog["names"]["theme"].values())
    for repo, used in by_repo.items():
        for p in used:
            counts[p] += 1
            users.setdefault(p, []).append(repo)
        plugins = sorted(used - themes)
        for i, a in enumerate(plugins):
            for b in plugins[i + 1 :]:
                pairs[(a, b)] += 1

    stars = stars or {}
    projects = {}
    for p, n in counts.items():
        with_counts: Counter = Counter()
        for (a, b), k in pairs.items():
            if a == p:
                with_counts[b] = k
            elif b == p:
                with_counts[a] = k
        if p in themes:  # a theme's companions: the plugins its sites use most
            for repo in users[p]:
                with_counts.update(by_repo[repo] - themes)
        notable = sorted(
            ((r, stars.get(r.lower(), 0)) for r in users[p]), key=lambda x: (-x[1], x[0].lower())
        )
        projects[p] = {
            "repos": n,
            "notable": [[r, s] for r, s in notable[:NOTABLE] if s >= NOTABLE_MIN_STARS],
            "with": [[q, k] for q, k in with_counts.most_common(WITH)],
        }
    return {
        "files": parsed_files,
        "repos": len(by_repo),
        "projects": dict(sorted(projects.items())),
        "pairs": [[a, b, k] for (a, b), k in pairs.most_common(PAIRS)],
        # Plugins that sites turn on but the catalog doesn't list: leads for discovery.
        "unknown": [[name, k] for name, k in unknown.most_common(UNKNOWN) if k >= 3],
    }


def check(path: Path) -> None:
    """Fail if a usage report doesn't have the shape the website expects."""
    report = json.loads(path.read_text(encoding="utf-8"))
    assert set(report) >= {"updated", "files", "repos", "projects", "pairs", "history", "complete"}, "missing keys"
    assert report["repos"] > 0 and report["files"] >= report["repos"]
    for name, entry in report["projects"].items():
        assert name not in OWN, f"{name} is one of MkDocs NG's own projects"
        assert re.fullmatch(r"[a-z0-9-]+", name), name
        assert 0 < entry["repos"] <= report["repos"]
        for repo, stars in entry["notable"]:
            assert re.fullmatch(r"[\w.-]+/[\w.-]+", repo) and isinstance(stars, int)
        for other, n in entry["with"]:
            assert other in report["projects"] and n <= entry["repos"]
    for a, b, n in report["pairs"]:
        assert a in report["projects"] and b in report["projects"] and n > 0
    for name, n in report.get("unknown", []):
        assert isinstance(name, str) and len(name) <= 60 and n > 0
    print(f"{path}: {len(report['projects'])} projects in {report['repos']} repositories, OK")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "usage.json")
    parser.add_argument("--cache", type=Path, help="parsed files by blob SHA, kept between runs")
    parser.add_argument("--state", type=Path, help="search progress, to resume an interrupted scan")
    parser.add_argument("--plan", type=Path, help="the size slices of the last full search, kept between runs")
    parser.add_argument("--budget-minutes", type=float, default=330)
    parser.add_argument("--min-share", type=float, default=0.8,
                        help="keep the old report when this scan found fewer repositories than this share of it")
    parser.add_argument("--check", type=Path, help="only check the shape of a report")
    args = parser.parse_args(argv)
    if args.check:
        check(args.check)
        return 0

    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        print("::warning::No GITHUB_TOKEN with code search; usage scan skipped", file=sys.stderr)
        return 0
    deadline = time.time() + args.budget_minutes * 60
    gh = GitHub(token)
    catalog = catalog_names()

    state = json.loads(args.state.read_text(encoding="utf-8")) if args.state and args.state.exists() else {}
    cache = json.loads(args.cache.read_text(encoding="utf-8")) if args.cache and args.cache.exists() else {}
    plan = json.loads(args.plan.read_text(encoding="utf-8")) if args.plan and args.plan.exists() else None
    search_all(gh, state, args.state, deadline - 40 * 60, plan)  # leave time to fetch and count
    complete = not state["todo"]
    if args.plan and complete:
        # Merge slices that came out small, so next week needs fewer searches.
        merged: list[list] = []
        for filename, lo, hi, total in sorted(state["plan"], key=lambda x: (x[0], x[1])):
            last = merged[-1] if merged else None
            if last and last[0] == filename and last[2] + 1 == lo and last[3] + total <= SLICE_TARGET:
                last[2], last[3] = hi, last[3] + total
            else:
                merged.append([filename, lo, hi, total])
        args.plan.write_text(json.dumps([x[:3] for x in merged]), encoding="utf-8")
    files = state["files"]
    fetch_all(files, cache, token, deadline - 10 * 60)
    if args.cache:
        live = {f["sha"] for f in files.values()}
        args.cache.write_text(json.dumps({k: v for k, v in cache.items() if k in live}), encoding="utf-8")

    first = summarize(files, cache, catalog)
    users = {f["repo"]: f for f in files.values() if cache.get(f["sha"]) and projects_in(cache[f["sha"]], catalog)}
    def save() -> None:
        if args.state:
            args.state.write_text(json.dumps(state), encoding="utf-8")

    stars = stars_for(gh, {k: {"node": v["node"], "org": v["org"]} for k, v in users.items()}, deadline,
                      state.setdefault("stars", {}), save)
    report = summarize(files, cache, catalog, stars)
    assert report["repos"] == first["repos"]

    old = json.loads(args.out.read_text(encoding="utf-8")) if args.out.exists() else {}
    if old.get("repos") and report["repos"] < old["repos"] * args.min_share:
        print(f"::warning::Found {report['repos']} repositories, fewer than {args.min_share:.0%} of the last scan's "
              f"{old['repos']}; keeping the old report", file=sys.stderr)
        return 0
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    history = {k: v for k, v in (old.get("history") or {}).items() if k != today}
    history[today] = {"repos": report["repos"], "projects": {p: e["repos"] for p, e in report["projects"].items()}}
    report = {
        "source": "GitHub code search: mkdocs.yml files on the default branch of public, non-fork repositories",
        "updated": today,
        "complete": complete,
        "capped": state.get("capped", 0),
        **report,
        "history": dict(sorted(history.items())[-HISTORY:]),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, separators=(",", ":"), sort_keys=True) + "\n", encoding="utf-8")
    print(f"Wrote usage of {len(report['projects'])} projects in {report['repos']} repositories "
          f"({report['files']} files{'' if complete else ', search not finished'}) to {args.out}")
    if args.state and complete:
        args.state.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

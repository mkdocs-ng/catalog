#!/usr/bin/env python3
"""Collect this week's data for every project in projects.yaml.

Writes ``history/YYYY-MM-DD_projects.csv``, the file the website, the README,
the weekly digest and the other scripts read. It replaces best-of-generator,
which the catalog used until 2026-12, and keeps its file format, its ranking
formula and its data sources, so the history since 2022 stays comparable:

- GitHub: stars, forks, watchers, issues, pull requests, commits (all time and
  the last 90 days), releases and license, in batched GraphQL queries, with a
  REST fallback for repositories GraphQL can't read; contributors from the REST
  API; dependents from the repository's "Used by" page;
- GitLab (gitlab.com or a self-hosted GitLab): the same from its public GraphQL
  API, plus the last commit, license and avatar from its REST API;
- Codeberg and other Forgejo or Gitea forges: the same from their REST API, for
  a project whose homepage is a repository there;
- PyPI: downloads in the last month from pypistats.org (30 requests a minute),
  and for a project without a GitHub repository also its license, first and
  latest release, so its rank doesn't suffer for the facts only GitHub gives.

Values set in projects.yaml always win over collected ones.

Usage: collect.py [--date YYYY-MM-DD] [--limit N] [--out PATH]

GITHUB_TOKEN (or GITHUB_API_KEY) must be set; without it GitHub data is skipped.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import json
import math
import os
import re
import sys
import textwrap
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
HISTORY = ROOT / "history"
GITHUB_GRAPHQL = "https://api.github.com/graphql"
GITHUB_REST = "https://api.github.com/repos/"
GITLAB_GRAPHQL = "https://gitlab.com/api/graphql"
PYPI_JSON = "https://pypi.org/pypi/{}/json"
# A homepage that may be a repository on a forge: https://host/owner/repo.
FORGE_PAGE = re.compile(r"^https?://([^/]+)/((?:[\w.-]+/)+?[\w.-]+?)(?:\.git)?/?$")
NOT_FORGE_HOSTS = ("github.com", "github.io", "gitlab.io", "readthedocs", "pypi.org", "codeberg.page")
PYPISTATS = "https://pypistats.org/api/packages/{}/recent?period=month"
DOCKERHUB = "https://hub.docker.com/v2/repositories/{}/"
USER_AGENT = "mkdocs-catalog-collect (+https://catalog.mkdocs-ng.org/)"

GITHUB_BATCH = 10  # repositories per GraphQL query; each can return 100 releases x 100 assets
RECENT_ACTIVITY_DAYS = 90
MIN_DESCRIPTION = 10  # a shorter description in projects.yaml is replaced by the repository's
MAX_DESCRIPTION = 120
MAX_TRENDING = 5
OTHERS = "others"

# The columns of every history CSV since 2022 (best-of-generator's), in order.
COLUMNS = [
    "name", "mkdocs_theme", "mkdocs_plugin", "extra_dependencies", "github_id", "pypi_id", "labels",
    "category", "github_url", "homepage", "license", "created_at", "updated_at", "last_commit_pushed_at",
    "commit_count", "recent_commit_count", "fork_count", "watchers_count", "pr_count", "open_issue_count",
    "closed_issue_count", "star_count", "latest_stable_release_published_at", "latest_stable_release_number",
    "release_count", "description", "dependent_project_count", "github_dependent_project_count",
    "contributor_count", "pypi_url", "pypi_monthly_downloads", "monthly_downloads", "projectrank", "show",
    "projectrank_placing", "markdown_extension", "github_release_downloads", "trending", "screenshot",
    "shadowed", "updated_github_id", "dockerhub_id", "dockerhub_url", "dockerhub_latest_release_published_at",
    "dockerhub_pulls", "gitlab_id", "gitlab_url", "bitbucket_id", "new_addition",
    # Added 2026-12 for projects that aren't on GitHub: their repository on
    # another forge (GitLab's stays in gitlab_url) and an avatar for the cards.
    "source_url", "avatar_url",
    # Added 2026-12-22: "Organization" or "User", the GitHub account that owns the
    # repository. The cards show an organization's avatar (usually the project's
    # logo) and a letter tile for a person's.
    "owner_type",
]

# Licenses the ranking knows (best-of-generator's list); "warning" ones score one point less.
LICENSES = {
    "MIT": ["mit-license"], "Apache-2.0": ["apache-2", "apache-license-2.0"], "ISC": [],
    "BSD-3-Clause": ["bsd-3", "bds-3-clause", "BSD-3.0-Clause"], "MPL-2.0": ["mpl-2"],
    "BSD-2-Clause": ["bsd-2", "freebsd", "bsd-2-Clause"], "Unlicense": [], "EPL-2.0": ["epl-2"],
    "CC-BY-SA-4.0": ["CC-BY-SA-4.0 License"], "PSF-2.0": ["Python License 2.0", "PSF-2", "Python-2"],
    "GPL-3.0": ["gpl-3", "gpl3", "gplv3", "gpl3.0"], "GPL-2.0": ["gpl-2"], "LGPL-3.0": ["lgpl-3"],
    "AGPL-3.0": ["agpl-3"],
}
LICENSE_NAMES = {"MIT": "MIT", "Apache-2.0": "Apache-2", "BSD-3-Clause": "BSD-3", "BSD-2-Clause": "BSD-2",
                 "PSF-2.0": "Python-2.0"}
COPYLEFT = {"GPL-3.0", "GPL-2.0", "LGPL-3.0", "AGPL-3.0"}
SEMVER = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)"
    r"(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$"
)

REPO_FIELDS = """
    name nameWithOwner description url homepageUrl createdAt updatedAt pushedAt
    owner { __typename }
    licenseInfo { spdxId }
    stargazerCount
    pullRequests { totalCount }
    forks { totalCount }
    watchers { totalCount }
    defaultBranchRef { target { ... on Commit {
      committedDate
      recent: history(since: $since) { totalCount }
      history { totalCount }
    } } }
    openIssues: issues(states: OPEN) { totalCount }
    closedIssues: issues(states: CLOSED) { totalCount }
    releases(first: 100, orderBy: {field: CREATED_AT, direction: DESC}) {
      nodes { publishedAt tagName isDraft isPrerelease releaseAssets(first: 100) { nodes { downloadCount } } }
    }
"""


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


# HTTP --------------------------------------------------------------------------------


def request(url: str, data: dict | None = None, headers: dict | None = None, timeout: int = 60,
            tries: int = 4) -> tuple[int, dict, bytes]:
    """GET (or POST JSON) with retries on rate limits and server errors; returns status, headers, body."""
    body = json.dumps(data).encode() if data is not None else None
    all_headers = {"User-Agent": USER_AGENT, **(headers or {})}
    if body is not None:
        all_headers["Content-Type"] = "application/json"
    for attempt in range(1, tries + 1):
        req = urllib.request.Request(url, data=body, headers=all_headers, method="POST" if body else "GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as error:
            status, response_headers, content = error.code, dict(error.headers), error.read()
            limited = status == 429 or (status == 403 and (
                response_headers.get("X-RateLimit-Remaining") == "0" or b"rate limit" in content.lower()))
            if attempt < tries and (limited or status >= 500):
                wait = retry_after(response_headers, attempt)
                log(f"  {status} from {url[:80]}; retrying in {wait}s")
                time.sleep(wait)
                continue
            return status, response_headers, content
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            if attempt < tries:
                time.sleep(5 * attempt)
                continue
            log(f"  {url[:80]}: {error}")
            return 0, {}, b""
    return 0, {}, b""


def retry_after(headers: dict, attempt: int) -> int:
    if headers.get("Retry-After", "").isdigit():
        return min(int(headers["Retry-After"]), 3600)
    reset = headers.get("X-RateLimit-Reset", "")
    if reset.isdigit():
        return min(max(int(reset) - int(time.time()), 5), 3600)
    return 10 * attempt


def parse_date(value) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def diff_month(now: datetime, then: datetime) -> int:
    return (now.year - then.year) * 12 + now.month - then.month


# GitHub ------------------------------------------------------------------------------


def github_graphql(ids: list[str], token: str, since: str) -> dict[str, dict | None]:
    """Repository data for each "owner/name" in ids; None where GraphQL can't read it."""
    parts, variables = [], {"since": since}
    for n, github_id in enumerate(ids):
        owner, name = github_id.split("/", 1)
        variables[f"o{n}"], variables[f"n{n}"] = owner, name
        parts.append(f"r{n}: repository(owner: $o{n}, name: $n{n}) {{ {REPO_FIELDS} }}")
    params = ", ".join(f"$o{n}: String!, $n{n}: String!" for n in range(len(ids)))
    query = f"query($since: GitTimestamp!, {params}) {{ {' '.join(parts)} }}"
    status, _, content = request(GITHUB_GRAPHQL, {"query": query, "variables": variables},
                                 {"Authorization": f"bearer {token}"}, timeout=120)
    if status != 200:
        log(f"  GraphQL {status}: {content[:200]!r}")
        return dict.fromkeys(ids)
    payload = json.loads(content)
    for error in payload.get("errors") or []:
        log(f"  GraphQL: {str(error.get('message'))[:160]}")
    data = payload.get("data") or {}
    return {github_id: data.get(f"r{n}") for n, github_id in enumerate(ids)}


def rest_count(url: str, headers: dict) -> int | None:
    """Items behind a paginated REST endpoint, from one request with per_page=1."""
    status, response_headers, content = request(url, headers=headers)
    if status != 200:
        return None
    last = re.search(r'[?&]page=(\d+)>; rel="last"', response_headers.get("Link", ""))
    return int(last.group(1)) if last else len(json.loads(content))


def github_rest(github_id: str, token: str, since: str) -> dict | None:
    """The same shape as github_graphql's, from the REST API (no pull request or issue counts)."""
    headers = {"Authorization": f"token {token}", "Accept": "application/vnd.github+json"}
    status, _, content = request(GITHUB_REST + github_id, headers=headers)
    if status != 200:
        log(f"  REST {status} for {github_id}")
        return None
    repo = json.loads(content)
    info = {
        "name": repo.get("name"), "nameWithOwner": repo.get("full_name"), "description": repo.get("description"),
        "url": repo.get("html_url"), "homepageUrl": repo.get("homepage"), "createdAt": repo.get("created_at"),
        "pushedAt": repo.get("pushed_at"), "licenseInfo": {"spdxId": (repo.get("license") or {}).get("spdx_id")},
        "stargazerCount": repo.get("stargazers_count"), "forks": {"totalCount": repo.get("forks_count")},
        "watchers": {"totalCount": repo.get("subscribers_count")},
        "owner": {"__typename": (repo.get("owner") or {}).get("type")},
    }
    branch = repo.get("default_branch")
    if branch:
        commits = f"{GITHUB_REST}{github_id}/commits?sha={branch}&per_page=1"
        info["defaultBranchRef"] = {"target": {
            "history": {"totalCount": rest_count(commits, headers)},
            "recent": {"totalCount": rest_count(f"{commits}&since={since}", headers)},
        }}
    status, _, content = request(f"{GITHUB_REST}{github_id}/releases?per_page=100", headers=headers)
    if status == 200:
        info["releases"] = {"nodes": [
            {"publishedAt": r.get("published_at"), "tagName": r.get("tag_name"), "isDraft": r.get("draft"),
             "isPrerelease": r.get("prerelease"),
             "releaseAssets": {"nodes": [{"downloadCount": a.get("download_count")} for a in r.get("assets") or []]}}
            for r in json.loads(content)
        ]}
    return info


def github_contributors(github_id: str, token: str) -> int | None:
    status, headers, _ = request(
        f"{GITHUB_REST}{github_id}/contributors?page=1&per_page=1&anon=True",
        headers={"Authorization": f"token {token}"})
    pages = [int(n) for n in re.findall(r"[?&]page=(\d+)", headers.get("Link", ""))] if status == 200 else []
    # Without a Link header there is at most one contributor; like best-of, count that as unknown.
    return max(pages) if pages else None


def github_dependents(github_id: str) -> int:
    """Repositories plus packages on the repository's "Used by" page."""
    status, _, content = request(f"https://github.com/{github_id}/network/dependents", timeout=60)
    if status != 200:
        return 0
    text = content.decode("utf-8", "replace")
    total = 0
    for kind in ("Repositories", "Packages"):
        match = re.search(r"([0-9][0-9,]*)\s+" + kind, text)
        if match:
            total += int(match.group(1).replace(",", ""))
    return total


def apply_github(p: dict, info: dict, now: datetime) -> None:
    if not p.get("github_url") and info.get("url"):
        p["github_url"] = info["url"]
    if not p.get("homepage"):
        p["homepage"] = p.get("github_url")
    owner_type = (info.get("owner") or {}).get("__typename")
    if owner_type in ("Organization", "User"):
        p["owner_type"] = owner_type
    renamed = info.get("nameWithOwner")
    if renamed and simplify(renamed) != simplify(p["github_id"]):
        p["updated_github_id"] = renamed
    spdx = (info.get("licenseInfo") or {}).get("spdxId")
    if not p.get("license") and spdx and spdx.lower() != "noassertion":
        p["license"] = spdx
    keep_min(p, "created_at", parse_date(info.get("createdAt")))
    keep_max(p, "updated_at", parse_date(info.get("pushedAt")))
    target = (info.get("defaultBranchRef") or {}).get("target") or {}
    keep_max(p, "last_commit_pushed_at", parse_date(target.get("committedDate")))
    if (target.get("history") or {}).get("totalCount"):
        p["commit_count"] = int(target["history"]["totalCount"])
    if (target.get("recent") or {}).get("totalCount"):
        p["recent_commit_count"] = int(target["recent"]["totalCount"])
    for field, key in [("fork_count", "forks"), ("watchers_count", "watchers"), ("pr_count", "pullRequests"),
                       ("open_issue_count", "openIssues"), ("closed_issue_count", "closedIssues")]:
        keep_max(p, field, (info.get(key) or {}).get("totalCount") or None)
    keep_max(p, "star_count", info.get("stargazerCount") or None)

    releases = (info.get("releases") or {}).get("nodes") or []
    first_release, asset_downloads = None, 0
    for release in releases:
        published = parse_date(release.get("publishedAt"))
        if published:
            first_release = min(first_release or published, published)
            stable = not release.get("isDraft") and not release.get("isPrerelease")
            if stable and release.get("tagName") and (
                    not p.get("latest_stable_release_published_at") or p["latest_stable_release_published_at"] < published):
                p["latest_stable_release_published_at"] = published
                tag = str(release["tagName"])
                p["latest_stable_release_number"] = tag.replace("v", "").strip() if tag.startswith("v") else tag
        for asset in ((release.get("releaseAssets") or {}).get("nodes") or []):
            asset_downloads += int(asset.get("downloadCount") or 0)
    if asset_downloads:
        p["github_release_downloads"] = asset_downloads
        months = max(1, diff_month(now, first_release)) if first_release else 1
        p["monthly_downloads"] = (p.get("monthly_downloads") or 0) + int(asset_downloads / months)
    keep_max(p, "release_count", len(releases) or None)
    if len(p.get("description") or "") < MIN_DESCRIPTION and info.get("description"):
        p["description"] = info["description"]


# GitLab ------------------------------------------------------------------------------


def gitlab(p: dict) -> None:
    api, path = p["gitlab_id"].split("::", 1) if "::" in p["gitlab_id"] else (GITLAB_GRAPHQL, p["gitlab_id"])
    query = """query($path: ID!) { project(fullPath: $path) {
      name forksCount starCount description createdAt lastActivityAt webUrl avatarUrl
      group { avatarUrl }
      repository { tree { lastCommit { committedDate } } }
      issueStatusCounts { closed opened }
      releases(first: 100) { nodes { tagName } }
    } }"""
    status, _, content = request(api, {"query": query, "variables": {"path": path}})
    info = ((json.loads(content).get("data") or {}).get("project") if status == 200 else None) or {}
    if not info:
        log(f"  no GitLab data for {path} ({status})")
        return
    p.setdefault("gitlab_url", info.get("webUrl"))
    if not p.get("homepage"):
        p["homepage"] = info.get("webUrl")
    keep_min(p, "created_at", parse_date(info.get("createdAt")))
    keep_max(p, "updated_at", parse_date(info.get("lastActivityAt")))
    keep_max(p, "fork_count", info.get("forksCount") or None)
    counts = info.get("issueStatusCounts") or {}
    keep_max(p, "open_issue_count", int(counts["opened"]) if counts.get("opened") else None)
    keep_max(p, "closed_issue_count", int(counts["closed"]) if counts.get("closed") else None)
    keep_max(p, "star_count", info.get("starCount") or None)
    keep_max(p, "release_count", len((info.get("releases") or {}).get("nodes") or []) or None)
    if len(p.get("description") or "") < MIN_DESCRIPTION and info.get("description"):
        p["description"] = info["description"]
    base = api.removesuffix("/api/graphql")
    last_commit = ((((info.get("repository") or {}).get("tree") or {}).get("lastCommit")) or {}).get("committedDate")
    keep_max(p, "last_commit_pushed_at", parse_date(last_commit))
    avatar = info.get("avatarUrl") or (info.get("group") or {}).get("avatarUrl")
    if avatar:
        p["avatar_url"] = avatar if avatar.startswith("http") else base + avatar
    gitlab_rest(p, base, path)


def gitlab_rest(p: dict, base: str, path: str) -> None:
    """The license and a user's avatar, which GraphQL doesn't show without a token.

    One try only: the REST API's limit for anonymous requests is low, and PyPI
    gives the license too, so a miss costs at most the avatar.
    """
    if p.get("license") and p.get("avatar_url"):
        return
    api = f"{base}/api/v4/projects/" + urllib.parse.quote(path, safe="")
    status, _, content = request(api + "?license=true", tries=1, timeout=30)
    info = json.loads(content) if status == 200 else {}
    if not info:
        return
    avatar = info.get("avatar_url") or (info.get("namespace") or {}).get("avatar_url")
    if avatar and not p.get("avatar_url"):
        p["avatar_url"] = avatar if avatar.startswith("http") else base + avatar
    license_ = info.get("license") or {}
    if not p.get("license") and license_.get("key") and license_["key"] != "other":
        known = license_info(license_["key"])
        p["license"] = known[0] if known else (license_.get("name") or license_["key"])


# Other forges ------------------------------------------------------------------------


def forge_repo(p: dict) -> tuple[str, str] | None:
    """(https://host, owner/repo) when the homepage looks like a repository page."""
    match = FORGE_PAGE.match((p.get("homepage") or "").strip())
    if not match or any(h in match.group(1).lower() for h in NOT_FORGE_HOSTS):
        return None
    return "https://" + match.group(1), match.group(2)


def forge(p: dict) -> None:
    """A repository on Codeberg, another Forgejo or Gitea, or a self-hosted GitLab."""
    found = forge_repo(p)
    if not found:
        return
    base, path = found
    if "gitlab" in base:
        p["gitlab_id"] = f"{base}/api/graphql::{path}"
        gitlab(p)
        p["gitlab_id"] = None  # projects.yaml didn't name it; the homepage stays the source
        return
    status, _, content = request(f"{base}/api/v1/repos/{path}", tries=2, timeout=30)
    try:
        info = json.loads(content) if status == 200 else {}
    except ValueError:
        info = {}
    if not info.get("html_url"):
        return
    p["source_url"] = info["html_url"]
    avatar = info.get("avatar_url") or (info.get("owner") or {}).get("avatar_url")
    if avatar:
        p["avatar_url"] = avatar
    keep_min(p, "created_at", parse_date(info.get("created_at")))
    keep_max(p, "updated_at", parse_date(info.get("updated_at")))
    keep_max(p, "star_count", info.get("stars_count") or None)
    keep_max(p, "fork_count", info.get("forks_count") or None)
    keep_max(p, "watchers_count", info.get("watchers_count") or None)
    keep_max(p, "open_issue_count", info.get("open_issues_count") or None)
    keep_max(p, "release_count", info.get("release_counter") or None)
    licenses = info.get("licenses") or []
    if not p.get("license") and licenses:
        p["license"] = licenses[0]
    status, _, content = request(f"{base}/api/v1/repos/{path}/commits?limit=1&stat=false&verification=false&files=false",
                                 tries=2, timeout=30)
    try:
        commits = json.loads(content) if status == 200 else []
    except ValueError:
        commits = []
    if commits and isinstance(commits, list):
        keep_max(p, "last_commit_pushed_at", parse_date(commits[0].get("created")))
    if len(p.get("description") or "") < MIN_DESCRIPTION and info.get("description"):
        p["description"] = info["description"]


# PyPI facts --------------------------------------------------------------------------

CLASSIFIER_LICENSES = {
    "MIT License": "MIT", "Apache Software License": "Apache-2.0", "BSD License": "BSD-3-Clause",
    "ISC License (ISCL)": "ISC", "Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
    "GNU General Public License v3 (GPLv3)": "GPL-3.0", "GNU General Public License v2 (GPLv2)": "GPL-2.0",
    "GNU Lesser General Public License v3 (LGPLv3)": "LGPL-3.0",
    "GNU Affero General Public License v3": "AGPL-3.0", "The Unlicense (Unlicense)": "Unlicense",
    "Python Software Foundation License": "PSF-2.0", "Eclipse Public License 2.0 (EPL-2.0)": "EPL-2.0",
}
PRERELEASE = re.compile(r"(?:a|b|c|rc|alpha|beta|pre|preview|dev)\.?\d*$|\.dev\d*", re.IGNORECASE)


def pypi_facts(p: dict) -> None:
    """License, first and latest release from PyPI, for a project without a GitHub repository.

    GitHub projects keep their GitHub-only data, so their ranks stay comparable
    with every week since 2022; the others would otherwise lose the points for
    a license and recent releases that their PyPI page shows plainly.
    """
    status, _, content = request(PYPI_JSON.format(p["pypi_id"]), tries=2, timeout=30)
    data = json.loads(content) if status == 200 else {}
    if not data:
        return
    info = data.get("info") or {}
    stable = []
    first = None
    for version, files in (data.get("releases") or {}).items():
        uploads = [parse_date(f.get("upload_time_iso_8601")) for f in files if not f.get("yanked")]
        uploads = [u for u in uploads if u]
        if not uploads:
            continue
        first = min(first or min(uploads), min(uploads))
        if not PRERELEASE.search(version.split("+")[0].replace("-", "")):
            stable.append((min(uploads), version))
    keep_min(p, "created_at", first)
    if stable:
        published, version = max(stable)
        if not p.get("latest_stable_release_published_at") or p["latest_stable_release_published_at"] < published:
            p["latest_stable_release_published_at"] = published
            p["latest_stable_release_number"] = version
        keep_max(p, "release_count", len(stable))
        keep_max(p, "updated_at", published)
    if not p.get("license"):
        expression = (info.get("license_expression") or "").strip()
        classifiers = [c.rsplit(" :: ", 1)[-1] for c in info.get("classifiers") or [] if c.startswith("License :: ")]
        named = next((CLASSIFIER_LICENSES[c] for c in classifiers if c in CLASSIFIER_LICENSES), None)
        text = (info.get("license") or "").strip()
        short_text = text if text and len(text) <= 40 and "\n" not in text else ""
        license_value = expression or named or short_text
        if license_value and license_value.lower() not in ("unknown", "none", "other", "proprietary"):
            known = license_info(license_value)
            p["license"] = known[0] if known else license_value
    if len(p.get("description") or "") < MIN_DESCRIPTION and info.get("summary"):
        p["description"] = info["summary"]


# Docker Hub --------------------------------------------------------------------------


def dockerhub(p: dict, now: datetime) -> None:
    """Pulls of a Docker image, spread over the months since the project started."""
    status, _, content = request(DOCKERHUB.format(p["dockerhub_id"]))
    info = json.loads(content) if status == 200 else {}
    if not info:
        log(f"  no Docker Hub data for {p['dockerhub_id']} ({status})")
        return
    p["dockerhub_url"] = "https://hub.docker.com/r/" + p["dockerhub_id"]
    keep_max(p, "star_count", info.get("star_count") or None)
    updated = parse_date(info.get("last_updated"))
    if updated:
        p["dockerhub_latest_release_published_at"] = updated
        keep_max(p, "updated_at", updated)
    pulls = int(info.get("pull_count") or 0)
    if pulls:
        p["dockerhub_pulls"] = pulls
        months = max(1, diff_month(now, p["created_at"])) if p.get("created_at") else 1
        p["monthly_downloads"] = (p.get("monthly_downloads") or 0) + int(pulls / months)


# PyPI --------------------------------------------------------------------------------


def pypistats(package: str) -> int | None:
    """Downloads in the last month; pypistats.org allows 30 requests a minute."""
    package = re.sub(r"[-_.]+", "-", package).lower()  # it only knows normalized names
    for attempt in range(1, 10):
        status, _, content = request(PYPISTATS.format(package), tries=1, timeout=30)
        if status == 200:
            time.sleep(2)
            return int(json.loads(content)["data"]["last_month"])
        if status == 429:
            time.sleep(2 * attempt)
            continue
        log(f"  pypistats {status} for {package}")
        return None
    return None


# Ranking -----------------------------------------------------------------------------


def simplify(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]", "", text.strip()).lower()


def license_info(value: str) -> tuple[str, bool] | None:
    """The known license (SPDX id, copyleft?) for a name, SPDX id or keyword."""
    wanted = simplify(value)
    for spdx, keywords in LICENSES.items():
        if wanted in {simplify(spdx), simplify(LICENSE_NAMES.get(spdx, spdx)), *map(simplify, keywords)}:
            return spdx, spdx in COPYLEFT
    return None


def log_points(value, divisor: float, offset: int = 1) -> int:
    return round(math.log(value) / divisor) - offset


def projectrank(p: dict, now: datetime) -> int:
    """best-of-generator's quality score, unchanged, so ranks stay comparable over the years."""
    rank = 0
    if p.get("homepage") and p.get("description"):
        rank += 1
    if p.get("github_url") or p.get("gitlab_url") or p.get("source_url"):  # a public repository, on any forge
        rank += 1
    if p.get("license"):
        rank += 1
        known = license_info(str(p["license"]))
        if known and not known[1]:
            rank += 1
    if (p.get("release_count") or 0) > 1:
        rank += 1
    if p.get("latest_stable_release_number") and SEMVER.match(str(p["latest_stable_release_number"])):
        rank += 1
    if p.get("latest_stable_release_published_at") and diff_month(now, p["latest_stable_release_published_at"]) < 6:
        rank += 1
    if p.get("updated_at") and diff_month(now, p["updated_at"]) < 3:
        rank += 1
    if p.get("created_at") and diff_month(now, p["created_at"]) >= 6:
        rank += 1
    if p.get("dependent_project_count"):
        rank += round(math.log(p["dependent_project_count"]) / 1.5)
    # Log-scale points; a known zero costs a point, an unknown value nothing.
    for field, divisor, offset, zero in [
        ("star_count", 2, 1, True), ("fork_count", 2, 0, False), ("contributor_count", 2, 1, False),
        ("commit_count", 2, 1, False), ("watchers_count", 2, 1, True), ("closed_issue_count", 2, 1, True),
        ("monthly_downloads", 2, 1, True), ("recent_commit_count", 1.5, 1, True),
    ]:
        value = p.get(field)
        if value:
            rank += log_points(value, divisor, offset)
        elif value == 0 and zero:
            rank -= 1
    return rank


def percentile(values: list[int], q: float) -> float:
    """numpy.percentile with linear interpolation."""
    ordered = sorted(values)
    k = (len(ordered) - 1) * q / 100
    lo, hi = math.floor(k), math.ceil(k)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def placings(projects: list[dict]) -> None:
    """1, 2 or 3: in the top 10 %, the top 40 % or the rest of its category (🥇🥈🥉)."""
    by_category: dict[str, list[int]] = {}
    for p in projects:
        if p.get("projectrank"):
            by_category.setdefault(p["category"], []).append(p["projectrank"])
    for p in projects:
        if not p.get("projectrank"):
            continue
        ranks = by_category[p["category"]]
        p["projectrank_placing"] = 1 if p["projectrank"] >= percentile(ranks, 90) else (
            2 if p["projectrank"] >= percentile(ranks, 60) else 3)


def changes(projects: list[dict], previous: Path | None) -> None:
    """new_addition for projects not in the last CSV; trending for the 5 biggest score moves each way."""
    if not previous:
        return
    with previous.open(encoding="utf-8") as f:
        reader = csv.DictReader(f)
        before = {r["name"]: int(float(r["projectrank"])) for r in reader if r.get("projectrank")}
        # Before 2026-12 projects off GitHub were scored without their forge and
        # PyPI facts: their first jump under the new data isn't a trend.
        rescored = "source_url" not in (reader.fieldnames or [])
    moves = {}
    for p in projects:
        if p["name"] not in before:
            p["new_addition"] = True
            continue
        if rescored and "/" not in str(p.get("github_id") or ""):
            continue
        diff = p["projectrank"] - before[p["name"]]
        if diff and abs(diff) <= 10:  # a bigger jump is a data glitch, not a trend
            moves[p["name"]] = diff
    up = [n for n, d in sorted(moves.items(), key=lambda x: -x[1]) if d > 0][:MAX_TRENDING]
    down = [n for n, d in sorted(moves.items(), key=lambda x: x[1]) if d < 0][:MAX_TRENDING]
    for p in projects:
        if p["name"] in up or p["name"] in down:
            p["trending"] = moves[p["name"]]


# Assembly ----------------------------------------------------------------------------


def keep_min(p: dict, field: str, value) -> None:
    if value is not None and (p.get(field) is None or value < p[field]):
        p[field] = value


def keep_max(p: dict, field: str, value) -> None:
    if value is not None and (p.get(field) is None or value > p[field]):
        p[field] = int(value) if isinstance(value, (int, float)) else value


def clean_description(text: str) -> str:
    text = re.sub(r":[a-zA-Z_]*:", "", text or "").strip()  # GitHub emoji codes
    text = text.encode("ascii", "ignore").decode("ascii").strip()
    for char in "\"'<>":
        text = text.replace(char, "")
    if not text:
        return ""
    if not text.endswith("."):
        text += "."
    return " ".join(textwrap.shorten(text, width=MAX_DESCRIPTION, placeholder="..").split())


def cell(value) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, (list, dict)):
        return repr(value)
    return str(value)


def collect(config: dict, now: datetime, limit: int | None, token: str) -> list[dict]:
    categories = {c["category"] for c in config["categories"]}
    projects, seen = [], set()
    for entry in config["projects"]:
        if entry["name"].lower() in seen:
            log(f"Skipping duplicate {entry['name']}")
            continue
        seen.add(entry["name"].lower())
        projects.append(dict(entry))
    projects = projects[:limit] if limit else projects
    since = (now - timedelta(days=RECENT_ACTIVITY_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")

    github = [p for p in projects if "/" in str(p.get("github_id") or "")]
    if token:
        log(f"GitHub: {len(github)} repositories")
        ids = sorted({p["github_id"] for p in github})
        infos: dict[str, dict | None] = {}
        for start in range(0, len(ids), GITHUB_BATCH):
            infos.update(github_graphql(ids[start:start + GITHUB_BATCH], token, since))
        missing = [i for i, info in infos.items() if not info]
        log(f"  {len(ids) - len(missing)} from GraphQL, {len(missing)} from REST")
        for github_id in missing:
            infos[github_id] = github_rest(github_id, token, since)
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            contributors = dict(zip(ids, pool.map(lambda i: github_contributors(i, token), ids)))
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            dependents = dict(zip(ids, pool.map(github_dependents, ids)))
        for p in github:
            info = infos.get(p["github_id"])
            if not info:
                log(f"  no GitHub data for {p['github_id']}")
                continue
            apply_github(p, info, now)
            if dependents.get(p["github_id"]):
                p["dependent_project_count"] = (p.get("dependent_project_count") or 0) + dependents[p["github_id"]]
                p["github_dependent_project_count"] = dependents[p["github_id"]]
            keep_max(p, "contributor_count", contributors.get(p["github_id"]) or None)
    else:
        log("No GITHUB_TOKEN: skipping GitHub data")

    gitlab_projects = [p for p in projects if p.get("gitlab_id")]
    log(f"GitLab: {len(gitlab_projects)} projects")
    for p in gitlab_projects:
        gitlab(p)

    elsewhere = [p for p in projects if not p.get("github_id") and not p.get("gitlab_id") and forge_repo(p)]
    log(f"Other forges: {len(elsewhere)} projects")
    for p in elsewhere:
        forge(p)

    no_github = [p for p in projects if p.get("pypi_id") and "/" not in str(p.get("github_id") or "")]
    log(f"PyPI facts for {len(no_github)} projects without a GitHub repository")
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        list(pool.map(pypi_facts, no_github))

    for p in projects:
        if p.get("dockerhub_id"):
            dockerhub(p, now)

    pypi = [p for p in projects if p.get("pypi_id")]
    log(f"PyPI: {len(pypi)} packages, about {len(pypi) * 2 // 60 + 1} minutes")
    for n, p in enumerate(pypi, 1):
        p.setdefault("pypi_url", "https://pypi.org/project/" + p["pypi_id"])
        downloads = pypistats(p["pypi_id"])
        if downloads is not None:
            p["pypi_monthly_downloads"] = downloads
            p["monthly_downloads"] = (p.get("monthly_downloads") or 0) + downloads
        if n % 100 == 0:
            log(f"  {n}/{len(pypi)}")

    for p in projects:
        if not p.get("updated_at") and p.get("created_at"):
            p["updated_at"] = p["created_at"]
        p["projectrank"] = projectrank(p, now)
        p["show"] = bool(p.get("name"))
        p["description"] = clean_description(p.get("description") or "")
        if p.get("category") not in categories:
            p["category"] = OTHERS
    projects.sort(key=lambda p: (p["projectrank"], p.get("star_count") or 0), reverse=True)
    placings(projects)
    return projects


def write_csv(projects: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["", *COLUMNS])
        for n, p in enumerate(projects):
            writer.writerow([n, *(cell(p.get(column)) for column in COLUMNS)])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--date", default=datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    parser.add_argument("--limit", type=int, help="only the first N projects, for a quick test")
    parser.add_argument("--out", help="default: history/<date>_projects.csv")
    args = parser.parse_args()

    config = yaml.safe_load((ROOT / "projects.yaml").read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    out = Path(args.out) if args.out else HISTORY / f"{args.date}_projects.csv"
    previous = [p for p in sorted(HISTORY.glob("*_projects.csv")) if p.resolve() != out.resolve()]
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GITHUB_API_KEY") or ""

    projects = collect(config, now, args.limit, token)
    changes(projects, previous[-1] if previous else None)
    write_csv(projects, out)
    with_github = sum(1 for p in projects if p.get("github_id") and p.get("created_at"))
    log(f"Wrote {len(projects)} projects to {out} ({with_github} with GitHub data)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

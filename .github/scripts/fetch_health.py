#!/usr/bin/env python3
"""Fetch what each project's PyPI page says about its packaging into data/health.json.

The weekly collection (collect.py) knows a project's activity: commits, releases,
issues. The health score on the website (website/healthscore.py) also looks at
how the package is published, which only PyPI knows. For every catalog project
with a PyPI package this asks PyPI's JSON API for the latest release and keeps:

- ``version`` and ``released``: the latest release and its upload date;
- ``requires_python`` and ``python``: the ``Requires-Python`` value and the
  ``Programming Language :: Python :: 3.x`` classifiers;
- ``mkdocs``: the version range of its ``mkdocs`` requirement, if it has one;
- ``framework``: whether it has the ``Framework :: MkDocs`` classifier;
- ``license``: whether the metadata names a license;
- ``readme``: the length of the long description;
- ``links``: which of ``source``, ``changelog``, ``docs`` and ``issues`` its
  project URLs give;
- ``wheel`` and ``yanked``: whether the release has a wheel, and whether it
  was yanked;
- ``vulns``: the ids of known vulnerabilities in that release (PyPI lists the
  advisories of https://osv.dev/);
- ``attested``: whether the release's files carry a provenance attestation
  (PEP 740), which Trusted Publishing adds.

It only records facts; the score and its weights are in healthscore.py, so they
can change without fetching again.

A package PyPI doesn't answer for keeps its entry from the last run. If more
than a fifth of the packages fail, the old file stays as it is and the script
exits 0 with a warning, so the weekly update still runs.

Usage: fetch_health.py [PROJECTS_CSV] [OUTPUT_JSON]
"""

from __future__ import annotations

import concurrent.futures
import csv
import http.client
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PYPI_JSON = "https://pypi.org/pypi/{}/json"
PROVENANCE = "https://pypi.org/integrity/{}/{}/{}/provenance"
USER_AGENT = "mkdocs-catalog-health (+https://catalog.mkdocs-ng.org/)"
WORKERS = 8
MAX_FAILED = 0.2
ERRORS = (OSError, ValueError, http.client.HTTPException)

FORGES = ("github.com", "gitlab.com", "codeberg.org", "bitbucket.org", "sr.ht")
# Project URL labels, normalized as PyPI does (lowercase, no punctuation or spaces):
# https://packaging.python.org/en/latest/specifications/well-known-project-urls/
LINK_LABELS = {
    "source": {"source", "sourcecode", "repository", "code", "github", "gitlab"},
    "changelog": {"changelog", "changes", "releasenotes", "whatsnew", "history", "release", "releases"},
    "docs": {"documentation", "docs"},
    "issues": {"issues", "bugs", "issue", "tracker", "issuetracker", "bugtracker", "bugreports"},
}
NO_LICENSE = {"", "unknown", "none", "other", "proprietary"}
REQUIREMENT = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*\(?\s*([^;()]*?)\s*\)?\s*(?:;(.*))?$")


def normalize(name: str) -> str:
    """PEP 503 name."""
    return re.sub(r"[-_.]+", "-", name).lower()


def get(url: str, accept: str = "application/json", tries: int = 3) -> tuple[int, bytes]:
    """The status and body of a GET; 0 when the server couldn't be reached."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    for attempt in range(1, tries + 1):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            if error.code not in (429, 500, 502, 503, 504) or attempt == tries:
                return error.code, b""
        except ERRORS:
            if attempt == tries:
                return 0, b""
        time.sleep(3 * attempt)
    return 0, b""


def mkdocs_requirement(requires: list[str]) -> str | None:
    """The version range of the package's own requirement on ``mkdocs`` ("" for any version).

    Requirements behind an extra (``; extra == "docs"``) are for the package's
    own docs or tests, not for its users.
    """
    for line in requires:
        match = REQUIREMENT.match(line)
        if not match or normalize(match.group(1)) != "mkdocs":
            continue
        if "extra" in (match.group(3) or ""):
            continue
        return match.group(2).replace(" ", "")
    return None


def links(info: dict) -> list[str]:
    found = set()
    urls = dict(info.get("project_urls") or {})
    for label, url in urls.items():
        key = re.sub(r"[^a-z0-9]", "", label.lower())
        for kind, labels in LINK_LABELS.items():
            if key in labels:
                found.add(kind)
        # "Homepage: https://github.com/owner/repo" is a source link under another name.
        host = urllib.parse.urlsplit(str(url)).hostname or ""
        if any(host == forge or host.endswith("." + forge) for forge in FORGES):
            path = urllib.parse.urlsplit(str(url)).path.strip("/").split("/")
            if len(path) == 2:
                found.add("source")
            elif len(path) > 2 and path[2] in ("issues", "-"):
                found.add("issues")
    return sorted(found)


def has_license(info: dict) -> bool:
    if (info.get("license_expression") or "").strip():
        return True
    if any(c.startswith("License :: ") and not c.endswith(":: Other/Proprietary License")
           for c in info.get("classifiers") or []):
        return True
    return (info.get("license") or "").strip().lower() not in NO_LICENSE


def facts(name: str) -> dict | None:
    """One package's entry; None when PyPI gave no answer (as opposed to "no such package")."""
    status, body = get(PYPI_JSON.format(urllib.parse.quote(name)))
    if status == 404:
        return {"missing": True}
    if status != 200:
        return None
    try:
        data = json.loads(body)
    except ValueError:
        return None
    info = data.get("info") or {}
    files = [f for f in data.get("urls") or [] if f.get("filename")]
    classifiers = info.get("classifiers") or []
    python = sorted(
        {m.group(1) for c in classifiers if (m := re.fullmatch(r"Programming Language :: Python :: (3\.\d+)", c))},
        key=lambda v: int(v.split(".")[1]),
    )
    uploads = sorted(f.get("upload_time_iso_8601") or "" for f in files)
    entry = {
        "version": info.get("version") or "",
        "released": uploads[0][:10] if uploads and uploads[0] else "",
        "requires_python": (info.get("requires_python") or "").strip(),
        "python": python,
        "mkdocs": mkdocs_requirement(info.get("requires_dist") or []),
        "framework": "Framework :: MkDocs" in classifiers,
        "license": has_license(info),
        "readme": len((info.get("description") or "").strip()),
        "links": links(info),
        "wheel": any(f.get("packagetype") == "bdist_wheel" for f in files),
        "yanked": bool(info.get("yanked")),
        "vulns": sorted({v.get("id") for v in data.get("vulnerabilities") or [] if v.get("id") and not v.get("withdrawn")}),
        "attested": False,
    }
    # One file is enough: a release is published from one place.
    wheel = next((f for f in files if f.get("packagetype") == "bdist_wheel"), files[0] if files else None)
    if wheel and entry["version"]:
        status, _ = get(
            PROVENANCE.format(urllib.parse.quote(name), urllib.parse.quote(entry["version"]),
                              urllib.parse.quote(wheel["filename"])),
            accept="application/vnd.pypi.integrity.v1+json",
        )
        if status == 0:
            return None
        entry["attested"] = status == 200
    return entry


def main(csv_path: str | None = None, out_path: str | None = None) -> int:
    csv_file = Path(csv_path) if csv_path else sorted((ROOT / "history").glob("*_projects.csv"))[-1]
    out = Path(out_path) if out_path else ROOT / "data" / "health.json"
    with csv_file.open(encoding="utf-8") as f:
        names = sorted({normalize(r["pypi_id"]) for r in csv.DictReader(f) if r.get("pypi_id")})
    if not names:
        print("No PyPI projects found", file=sys.stderr)
        return 1
    try:
        old = json.loads(out.read_text(encoding="utf-8")).get("projects", {})
    except (OSError, ValueError):
        old = {}

    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        results = dict(zip(names, pool.map(facts, names)))
    failed = [n for n, entry in results.items() if entry is None]
    if len(failed) > MAX_FAILED * len(names):
        print(f"::warning::PyPI didn't answer for {len(failed)} of {len(names)} packages, keeping the old file",
              file=sys.stderr)
        return 0
    projects = {}
    for name, entry in results.items():
        if entry is None:
            entry = old.get(name)
        if entry and not entry.get("missing"):
            projects[name] = entry

    result = {
        "source": "PyPI (https://pypi.org/), the latest release of each package",
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "projects": projects,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, separators=(",", ":"), sort_keys=True) + "\n", encoding="utf-8")
    print(f"Wrote packaging facts for {len(projects)} packages to {out} ({len(failed)} kept from the last run)")
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))

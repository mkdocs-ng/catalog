#!/usr/bin/env python3
"""Record which MkDocs plugins Zensical supports, from Zensical's own docs.

Zensical doesn't run MkDocs plugins. It ships native rewrites of some of them
and silently ignores the configuration of the rest. Its documentation lists
the supported, unsupported and planned plugins
(https://zensical.org/compatibility/plugins/), so this reads that page's source
and writes data/zensical.json, keyed by PyPI name. Plugins Zensical doesn't list
are not supported; the website says so and links to the page.

The plugin names on the page are the names used in mkdocs.yml. NAMES maps them
to the PyPI project that provides each one: several projects register the same
name (`tags`, `blog`, `callouts`), so matching names alone would be wrong. A
name that isn't in NAMES is reported as a warning and left out until someone
adds it.

If the page can't be fetched or parsed, the old file stays and the script
exits 0 with a warning.
"""

from __future__ import annotations

import json
import re
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = "https://raw.githubusercontent.com/zensical/docs/master/docs/compatibility/mkdocs/plugins.md"
PAGE = "https://zensical.org/compatibility/plugins/"

# mkdocs.yml plugin name -> PyPI projects. Material for MkDocs' own plugins
# (blog, tags, social, ...) map to mkdocs-material.
MATERIAL = ["mkdocs-material"]
NAMES = {
    "api-autonav": ["mkdocs-api-autonav"],
    "audio": ["mkdocs-audio"],
    "autoapi": ["mkdocs-autoapi"],
    "autorefs": ["mkdocs-autorefs"],
    "awesome-nav": ["mkdocs-awesome-nav"],
    "blog": MATERIAL,
    "callouts": ["mkdocs-callouts"],
    "exclude": ["mkdocs-exclude"],
    "gen-files": ["mkdocs-gen-files"],
    "gh-admonitions": ["mkdocs-github-admonitions-plugin"],
    "git-authors": ["mkdocs-git-authors-plugin"],
    "git-committers": ["mkdocs-git-committers-plugin", "mkdocs-git-committers-plugin-2"],
    "git-revision-date-localized": ["mkdocs-git-revision-date-localized-plugin"],
    "glightbox": ["mkdocs-glightbox"],
    "include-markdown": ["mkdocs-include-markdown-plugin"],
    "literate-nav": ["mkdocs-literate-nav"],
    "llmstxt": ["mkdocs-llmstxt"],
    "macros": ["mkdocs-macros-plugin"],
    "markdown-exec": ["markdown-exec"],
    "markdownextradata": ["mkdocs-markdownextradata-plugin"],
    "meta": MATERIAL,
    "meta-descriptions": ["mkdocs-meta-descriptions-plugin"],
    "mike": ["mike"],
    "minify": ["mkdocs-minify-plugin"],
    "mkdocstrings": ["mkdocstrings", "mkdocstrings-python"],
    "nav-weight": ["mkdocs-nav-weight"],
    "offline": MATERIAL,
    "open-in-new-tab": ["mkdocs-open-in-new-tab"],
    "optimize": MATERIAL,
    "privacy": MATERIAL,
    "redirects": ["mkdocs-redirects"],
    "rss": ["mkdocs-rss-plugin"],
    "search": [],  # built into every engine
    "section-index": ["mkdocs-section-index"],
    "social": MATERIAL,
    "table-reader": ["mkdocs-table-reader-plugin"],
    "tags": MATERIAL,
    "video": ["mkdocs-video"],
}


def version(value: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", value))


def section(text: str, start: str, end: str) -> str:
    if start not in text:
        raise ValueError(f"no {start!r} section")
    return text.split(start, 1)[1].split(end, 1)[0]


def parse(text: str) -> dict[str, dict]:
    """plugin name -> {"status": "native" | "unsupported" | "planned", "since": version}."""
    plugins = {}
    supported = section(text, "\n## Supported plugins", "\n## Unsupported plugins")
    for block in re.split(r"^### ", supported, flags=re.M)[1:]:
        name = re.match(r"`([^`]+)`", block)
        if name:
            since = re.search(r"^_Since \[([^\]]+)\]_", block, re.M)
            plugins[name.group(1)] = {"status": "native", "since": since.group(1) if since else ""}
    unsupported = section(text, "\n## Unsupported plugins", "\n## Compatibility roadmap")
    for match in re.finditer(r"^### `([^`]+)`", unsupported, re.M):
        plugins[match.group(1)] = {"status": "unsupported"}
    planned = section(text, "\n### Planned", "\n## ")
    for match in re.finditer(r"^- \[ \] \[?`([^`]+)`", planned, re.M):
        plugins.setdefault(match.group(1), {"status": "planned"})
    if sum(p["status"] == "native" for p in plugins.values()) < 10:
        raise ValueError("found fewer than 10 supported plugins; the page layout may have changed")
    return plugins


def main(out_path: str | None = None) -> int:
    out = Path(out_path) if out_path else ROOT / "data" / "zensical.json"
    try:
        request = urllib.request.Request(SOURCE, headers={"User-Agent": "mkdocs-catalog"})
        with urllib.request.urlopen(request, timeout=60) as response:
            plugins = parse(response.read().decode())
    except (OSError, ValueError) as e:
        print(f"::warning::Could not read Zensical's plugin list, keeping the old file: {e}", file=sys.stderr)
        return 0

    projects: dict[str, dict] = {}
    unknown = []
    for name, info in sorted(plugins.items()):
        if name not in NAMES:
            unknown.append(name)
            continue
        for pypi in NAMES[name]:
            entry = projects.setdefault(pypi, {"status": info["status"], "plugins": []})
            entry["plugins"].append(name)
            if info.get("since"):
                entry["since"] = max(entry.get("since", "0"), info["since"], key=version)
            # A project whose plugins are all native stays native; any other mix is partial.
            if entry["status"] != info["status"]:
                entry["status"] = "partial"
    if unknown:
        print(f"::warning::Zensical lists plugins this script can't map to PyPI yet: {', '.join(unknown)}. "
              "Add them to NAMES in .github/scripts/fetch_zensical.py.", file=sys.stderr)

    result = {
        "source": PAGE,
        "checked": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "projects": projects,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Wrote Zensical support for {len(projects)} projects to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))

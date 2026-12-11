#!/usr/bin/env python3
"""Apply a "Claim a project" issue: mark a project as claimed by its maintainer.

Run by .github/workflows/claim.yml. The issue form gives the project and an
optional note. The issue's author counts as a maintainer of the project's GitHub
repository when they own it, are a public member of the organization that owns
it, or are one of its three biggest contributors. Then the script adds them to
the project's `maintainers` in projects.yaml, stores the note as `notes`, pushes
to main and closes the issue. Otherwise it explains why in a comment and leaves
the issue open for a person to decide.

Environment: GH_TOKEN, REPOSITORY, ISSUE_NUMBER, ISSUE_AUTHOR, ISSUE_BODY.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
PROJECTS = ROOT / "projects.yaml"
API = "https://api.github.com"
MAX_NOTE = 500
TOP_CONTRIBUTORS = 3


def api(method: str, path: str, body: dict | None = None) -> tuple[int, object]:
    request = urllib.request.Request(
        API + path, method=method, data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {os.environ['GH_TOKEN']}", "Accept": "application/vnd.github+json",
                 "User-Agent": "mkdocs-ng-catalog-claim"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        return e.code, None


def form_fields(body: str) -> dict[str, str]:
    """The answers of an issue form, by heading."""
    fields, current = {}, None
    for line in body.splitlines():
        if line.startswith("### "):
            current = line[4:].strip().lower()
            fields[current] = ""
        elif current is not None:
            fields[current] += line + "\n"
    return {k: ("" if v.strip() == "_No response_" else v.strip()) for k, v in fields.items()}


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower().strip()


def clean_note(note: str) -> str:
    """Plain Markdown only: no HTML, no images, no headings, at most MAX_NOTE characters."""
    note = re.sub(r"<[^>]*>", "", note)
    note = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", note)
    note = re.sub(r"(?m)^\s*#+\s*", "", note)
    note = re.sub(r"\n{3,}", "\n\n", note).strip()
    return note[:MAX_NOTE].rstrip()


def find_project(projects: list[dict], wanted: str) -> dict | None:
    key = normalize(wanted.removeprefix("https://pypi.org/project/").strip("/"))
    for p in projects:
        if key in {normalize(p.get("name", "")), normalize(str(p.get("pypi_id", "")))}:
            return p
    return None


def maintains(author: str, repo: str) -> str | None:
    """Why the author counts as a maintainer of repo, or None."""
    status, data = api("GET", f"/repos/{repo}")
    if status != 200 or not data:
        return None
    owner = data["owner"]["login"]
    if owner.lower() == author.lower():
        return f"you own {repo}"
    if data["owner"]["type"] == "Organization":
        status, _ = api("GET", f"/orgs/{owner}/members/{author}")
        if status == 204:
            return f"you are a public member of {owner}"
    status, contributors = api("GET", f"/repos/{repo}/contributors?per_page={TOP_CONTRIBUTORS}")
    if status == 200 and contributors:
        if author.lower() in {c["login"].lower() for c in contributors[:TOP_CONTRIBUTORS]}:
            return f"you are one of the {TOP_CONTRIBUTORS} biggest contributors to {repo}"
    return None


def update_entry(text: str, index: int, author: str, note: str, current: list[str]) -> str:
    """Set `maintainers` and `notes` of the index-th project, keeping the rest of the file as it is."""
    lines = text.split("\n")
    first = lines.index("projects:")
    starts = [i for i in range(first + 1, len(lines)) if lines[i].startswith("- name:")]
    start = starts[index]
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("- ") or not lines[i].startswith("  ")),
               len(lines))
    block = [line for line in lines[start:end] if not line.startswith(("  maintainers:", "  notes:"))]
    maintainers = current + [author] if author.lower() not in {m.lower() for m in current} else current
    extra = [f"  maintainers: [{', '.join(maintainers)}]"]
    if note:
        extra.append(f"  notes: {json.dumps(note, ensure_ascii=False)}")
    at = next((i for i, line in enumerate(block) if line.startswith("  labels:")), len(block))
    block[at:at] = extra
    return "\n".join(lines[:start] + block + lines[end:])


def reply(number: str, message: str, close: bool) -> None:
    api("POST", f"/repos/{os.environ['REPOSITORY']}/issues/{number}/comments", {"body": message})
    if close:
        api("PATCH", f"/repos/{os.environ['REPOSITORY']}/issues/{number}", {"state": "closed", "state_reason": "completed"})


def push(message: str) -> None:
    git = ["git", "-c", "user.name=github-actions[bot]",
           "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com"]
    subprocess.run([*git, "commit", "-am", message], check=True)
    for attempt in range(4):
        if subprocess.run(["git", "push", "origin", "HEAD:main"]).returncode == 0:
            return
        time.sleep(2 ** attempt)
        subprocess.run(["git", "pull", "--rebase", "origin", "main"], check=True)
    raise SystemExit("could not push")


def main() -> int:
    number, author = os.environ["ISSUE_NUMBER"], os.environ["ISSUE_AUTHOR"]
    fields = form_fields(os.environ.get("ISSUE_BODY") or "")
    wanted, note = fields.get("project", ""), clean_note(fields.get("note for readers", ""))
    text = PROJECTS.read_text(encoding="utf-8")
    project = find_project(yaml.safe_load(text)["projects"], wanted) if wanted else None
    if not project:
        reply(number, f"I couldn't find a project called `{wanted}` in the catalog. Open a new claim with the name "
                      "or PyPI package shown on its catalog page.", close=False)
        return 0
    repo = project.get("github_id")
    if not repo:
        reply(number, f"`{project['name']}` has no GitHub repository in the catalog, so I can't check who maintains "
                      "it. A maintainer of the catalog will look at this request.", close=False)
        return 0
    why = maintains(author, repo)
    if not why:
        reply(number, f"I couldn't confirm that @{author} maintains {repo}: you don't own it, aren't a public member "
                      f"of its organization and aren't one of its {TOP_CONTRIBUTORS} biggest contributors. "
                      "A maintainer of the catalog will look at this request. If you are in the organization, "
                      "making your membership public lets me confirm it next time.", close=False)
        return 0
    current = project.get("maintainers") or []
    current = [current] if isinstance(current, str) else list(current)
    index = yaml.safe_load(text)["projects"].index(project)
    note = note or str(project.get("notes") or "")  # an empty note keeps the one already there
    PROJECTS.write_text(update_entry(text, index, author, note, current), encoding="utf-8")
    yaml.safe_load(PROJECTS.read_text(encoding="utf-8"))  # still valid
    push(f"Claim {project['name']} for @{author} (#{number})")
    reply(number, f"Done: {why}, so `{project['name']}` is now claimed by @{author}"
                  + (" with your note" if note else "") + ". The catalog page shows it after the next website build, "
                  "within a few minutes. To change the note later, open a new claim.", close=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

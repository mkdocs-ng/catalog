#!/usr/bin/env python3
"""Refuse a weekly update that lost most of its data.

collect.py keeps going when GitHub or PyPI requests fail, and a project
without GitHub data drops in rank. A failing API once turned a 300-project list
into an 18-project one. Run this after collect.py and before committing.

Usage: check_update.py OLD_PROJECTS_CSV NEW_PROJECTS_CSV
"""

import csv
import sys

# The new list may shrink a little (projects removed from projects.yaml,
# repositories deleted upstream), but not by more than this.
MAX_PROJECT_LOSS = 0.10
# Share of projects with a GitHub repo that must come back with GitHub data.
MIN_GITHUB_COVERAGE = 0.90
# Share of projects with a PyPI package that must come back with downloads.
MIN_PYPI_COVERAGE = 0.90


def rows(path: str) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        return [row for row in csv.DictReader(f) if row.get("show", "True") == "True"]


def coverage(items: list[dict], fields: tuple[str, ...]) -> tuple[int, float]:
    # A repository with no stars has an empty star_count, so look at any
    # field that only the source fills in.
    with_data = sum(1 for row in items if any(row.get(field) for field in fields))
    return with_data, (with_data / len(items) if items else 1.0)


def main(old_csv: str, new_csv: str) -> None:
    old, new = rows(old_csv), rows(new_csv)
    print(f"Projects: {len(old)} -> {len(new)}")

    github = [row for row in new if row.get("github_id")]
    with_github, github_share = coverage(github, ("star_count", "created_at", "updated_at", "last_commit_pushed_at"))
    print(f"GitHub data: {with_github}/{len(github)} projects ({github_share:.0%})")
    pypi = [row for row in new if row.get("pypi_id")]
    with_pypi, pypi_share = coverage(pypi, ("pypi_monthly_downloads",))
    print(f"PyPI downloads: {with_pypi}/{len(pypi)} packages ({pypi_share:.0%})")

    problems = []
    if len(new) < len(old) * (1 - MAX_PROJECT_LOSS):
        problems.append(f"the catalog lost {len(old) - len(new)} of {len(old)} projects")
    if github_share < MIN_GITHUB_COVERAGE:
        problems.append(f"only {github_share:.0%} of GitHub projects got data")
    if pypi_share < MIN_PYPI_COVERAGE:
        problems.append(f"only {pypi_share:.0%} of PyPI packages got downloads")
    if problems:
        sys.exit("Refusing this update: " + "; ".join(problems) + ".")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(*sys.argv[1:])

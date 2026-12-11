#!/usr/bin/env python3
"""Build a small site with each popular catalog project on three MkDocs engines.

For the most downloaded plugins, themes and Markdown extensions in the newest
``history/*_projects.csv`` this creates a fresh virtual environment per engine,
installs the project, turns it on in a two-page site and runs a build:

- ``mkdocs``: upstream MkDocs 1.6.1, the last MkDocs 1.x release;
- ``ng``: MkDocs NG, the newest release on PyPI;
- ``properdocs``: ProperDocs, the newest release on PyPI.

A project with a hand-written case in mkdocs-ng/mkdocs ``compat/cases.yaml``
uses that case's configuration and files. Every other project gets the
smallest configuration that turns it on: ``theme: {name: ...}``, the first
plugin it registers after ``search``, or its first Markdown extension. Some
projects need more than that (an API key, a config option, system libraries),
so when a project fails on every engine the website reports it as not tested
rather than broken.

This runs the projects' own code, so the workflow gives this job read-only
permissions and commits the JSON it writes in a separate job.

Usage: compat_test.py [--top N] [--only a,b] [--jobs N] [--cases CASES_YAML] OUTPUT_JSON
       compat_test.py --check OUTPUT_JSON

Requires ``uv`` on PATH.
"""

from __future__ import annotations

import argparse
import ast
import concurrent.futures
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
ENGINES = {
    "mkdocs": ["mkdocs==1.6.1"],
    "ng": ["mkdocs-ng"],
    # ProperDocs moved the default theme to its own package.
    "properdocs": ["properdocs", "properdocs-theme-mkdocs"],
}
INSTALL_TIMEOUT = 600
BUILD_TIMEOUT = 300
LOG_LINES = 15
LOG_CHARS = 1500

BASE_CONFIG = {"site_name": "Compat", "site_url": "https://example.com/compat/"}
BASE_FILES = {
    "docs/index.md": """\
        # Home

        Welcome. Read [the guide](guide/page.md).

        ## Section

        ```python
        print("hello")
        ```
        """,
    "docs/guide/page.md": """\
        # Guide

        Back to [the section](../index.md#section).

        ## Details

        More text.
        """,
}


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def as_list(value: str) -> list[str]:
    if not value:
        return []
    if value.startswith("["):
        return [str(v) for v in ast.literal_eval(value)]
    return [value]


def package_name(requirement: str) -> str:
    return normalize(re.split(r"[\[<>=!~; ]", requirement, maxsplit=1)[0])


def load_projects(top: int, cases: dict[str, dict]) -> list[dict]:
    """The most downloaded projects that the catalog shows and that the test can turn on."""
    csv_path = sorted((ROOT / "history").glob("*_projects.csv"))[-1]
    with csv_path.open(encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r.get("show", "True") == "True" and r.get("pypi_id")]
    rows.sort(key=lambda r: -float(r.get("monthly_downloads") or 0))
    projects, seen = [], set()
    for row in rows:
        pypi = normalize(row["pypi_id"])
        if pypi in seen:
            continue
        themes = as_list(row.get("mkdocs_theme", ""))
        theme = themes[0] if themes else ""  # packages like mkdocs-bootswatch ship several
        plugins = [p for p in as_list(row.get("mkdocs_plugin", "")) if p != "search"]
        extensions = as_list(row.get("markdown_extension", ""))
        case = cases.get(pypi)
        if case:
            # A hand-written case from mkdocs-ng/mkdocs knows the setup better.
            project = {
                "install": case["install"],
                "config": {k: v for k, v in case.get("config", {}).items() if k != "strict"},
                "files": case.get("files", {}),
                "case": "curated",
            }
        elif theme:
            config = {"theme": {"name": theme}}
            # Some themes need their own plugin (Sumi, for one).
            if theme in plugins:
                config["plugins"] = ["search", theme]
            project = {"install": [row["pypi_id"]], "config": config, "files": {}, "case": "auto"}
        elif plugins:
            project = {"install": [row["pypi_id"]], "config": {"plugins": ["search", plugins[0]]}, "files": {}, "case": "auto"}
        elif extensions:
            project = {"install": [row["pypi_id"]], "config": {"markdown_extensions": [extensions[0]]}, "files": {}, "case": "auto"}
        else:
            continue
        seen.add(pypi)
        projects.append({"pypi": pypi, **project})
        if len(projects) >= top:
            break
    return projects


def load_cases(cases_path: Path | None) -> dict[str, dict]:
    """mkdocs-ng/mkdocs compat cases, by the PyPI name they install and by their own name."""
    if not cases_path or not cases_path.exists():
        return {}
    cases = {}
    for case in yaml.safe_load(cases_path.read_text(encoding="utf-8")):
        cases.setdefault(package_name(case["install"][0]), case)
        cases.setdefault(normalize(case["name"]), case)
    return cases


def _run(cmd: list[str], cwd: Path, timeout: int, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, timeout=timeout,
    )


def _tail(text: str) -> str:
    lines = [line for line in text.strip().splitlines() if line.strip()][-LOG_LINES:]
    return "\n".join(lines)[-LOG_CHARS:]


def install(p: dict, engine: str, work: Path, python: str) -> tuple[Path, str]:
    venv = work / "venv"
    proc = _run(["uv", "venv", "-q", "--python", python, str(venv)], work, INSTALL_TIMEOUT)
    if proc.returncode:
        raise RuntimeError(proc.stdout)
    py = venv / "bin" / "python"
    base = ["uv", "pip", "install", "-q", "--python", str(py)]
    if engine == "ng":
        # Users install MkDocs NG first, then their plugins.
        steps = [[*base, *ENGINES["ng"]], [*base, *p["install"]]]
    else:
        steps = [[*base, *p["install"], *ENGINES[engine]]]
    for cmd in steps:
        proc = _run(cmd, work, INSTALL_TIMEOUT)
        if proc.returncode:
            raise RuntimeError(proc.stdout)

    module = "properdocs" if engine == "properdocs" else "mkdocs"
    proc = _run([str(py), "-c", f"import {module}; print({module}.__version__)"], work, 60)
    version = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""
    if proc.returncode or not version:
        raise RuntimeError(f"could not import {module}\n{proc.stdout}")
    # MkDocs NG still installs as the `mkdocs` package; make sure it won.
    if engine == "ng" and version == "1.6.1":
        raise RuntimeError("upstream MkDocs replaced MkDocs NG during the install")
    if engine == "mkdocs" and version != "1.6.1":
        raise RuntimeError(f"expected MkDocs 1.6.1, got {version}")
    return py, version


def write_site(p: dict, site: Path) -> None:
    config = {**BASE_CONFIG, **p["config"]}
    (site / "mkdocs.yml").write_text(yaml.safe_dump(config, sort_keys=False, allow_unicode=True), encoding="utf-8")
    for name, content in {**BASE_FILES, **p["files"]}.items():
        path = site / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(content), encoding="utf-8")
    # Git plugins need a repository with a commit.
    env = {**os.environ, "GIT_AUTHOR_NAME": "Compat", "GIT_AUTHOR_EMAIL": "compat@example.com",
           "GIT_COMMITTER_NAME": "Compat", "GIT_COMMITTER_EMAIL": "compat@example.com"}
    for cmd in (["git", "init", "-q", "-b", "main"], ["git", "add", "-A"], ["git", "commit", "-q", "-m", "Initial commit"]):
        subprocess.run(cmd, cwd=site, env=env, check=True, capture_output=True)


def run(p: dict, engine: str, python: str) -> dict:
    work = Path(tempfile.mkdtemp(prefix=f"compat-{p['pypi']}-{engine}-"))
    try:
        try:
            py, version = install(p, engine, work, python)
            site = work / "site"
            site.mkdir()
            write_site(p, site)
        except (RuntimeError, subprocess.SubprocessError, OSError) as e:
            return {"status": "error", "log": _tail(str(e))}
        env = {**os.environ, "DISABLE_MKDOCS_2_WARNING": "true", "NO_MKDOCS_2_WARNING": "1"}
        env.pop("PYTHONPATH", None)
        module = "properdocs" if engine == "properdocs" else "mkdocs"
        start = time.perf_counter()
        try:
            proc = _run([str(py), "-m", module, "build", "-f", "mkdocs.yml"], site, BUILD_TIMEOUT, env)
        except subprocess.TimeoutExpired:
            return {"status": "fail", "version": version, "log": "build timed out"}
        result = {"status": "pass" if proc.returncode == 0 else "fail", "version": version,
                  "seconds": round(time.perf_counter() - start, 1)}
        if proc.returncode:
            result["log"] = _tail(proc.stdout)
        return result
    finally:
        shutil.rmtree(work, ignore_errors=True)


def describe(config: dict) -> str:
    """The setting the test turned on, as shown on the website."""
    if "theme" in config:
        theme = config["theme"].get("name", "") if isinstance(config["theme"], dict) else config["theme"]
        return f"theme: {theme}"
    if "plugins" in config:
        names = [next(iter(x)) if isinstance(x, dict) else x for x in config["plugins"]]
        return "plugins: " + ", ".join(n for n in names if n != "search")
    if "markdown_extensions" in config:
        names = [next(iter(x)) if isinstance(x, dict) else x for x in config["markdown_extensions"]]
        return "markdown_extensions: " + ", ".join(names)
    return ""


STATUSES = {"pass", "fail", "error"}


def check(path: Path) -> None:
    """Make sure a report has only the expected shape before it is committed.

    The report comes from a job that ran the projects' own code, so this is
    what stands between that code and the repository.
    """
    report = json.loads(path.read_text(encoding="utf-8"))
    assert set(report) == {"updated", "run", "engines", "projects"}, "unexpected top-level keys"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", report["updated"])
    assert report["run"] == "" or re.fullmatch(r"https://github\.com/mkdocs-ng/catalog/actions/runs/\d+", report["run"])
    assert set(report["engines"]) <= set(ENGINES)
    assert all(re.fullmatch(r"[\w.+-]{0,40}", v) for v in report["engines"].values())
    assert 0 < len(report["projects"]) <= 1000
    for name, entry in report["projects"].items():
        assert re.fullmatch(r"[a-z0-9-]{1,100}", name), name
        assert set(entry) == {"case", "config", "results"} and entry["case"] in {"auto", "curated"}
        assert isinstance(entry["config"], str) and len(entry["config"]) <= 300
        assert set(entry["results"]) <= set(ENGINES)
        for result in entry["results"].values():
            assert set(result) <= {"status", "version", "seconds", "log"} and result["status"] in STATUSES
            assert len(str(result.get("version", ""))) <= 40 and len(result.get("log", "")) <= LOG_CHARS
            assert isinstance(result.get("seconds", 0), (int, float))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("output", type=Path)
    parser.add_argument("--check", action="store_true", help="only validate an existing report")
    parser.add_argument("--top", type=int, default=150)
    parser.add_argument("--only", help="comma-separated PyPI names")
    parser.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 2))
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--cases", type=Path, help="mkdocs-ng/mkdocs compat/cases.yaml")
    args = parser.parse_args(argv)
    if args.check:
        check(args.output)
        print(f"{args.output} looks right", file=sys.stderr)
        return 0
    if not shutil.which("uv"):
        parser.error("uv is required")

    projects = load_projects(args.top if not args.only else 10_000, load_cases(args.cases))
    if args.only:
        wanted = {normalize(n) for n in args.only.split(",") if n.strip()}
        projects = [p for p in projects if p["pypi"] in wanted]

    results: dict[str, dict] = {p["pypi"]: {} for p in projects}
    jobs = [(p, e) for p in projects for e in ENGINES]
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = {pool.submit(run, p, e, args.python): (p, e) for p, e in jobs}
        for done, future in enumerate(concurrent.futures.as_completed(futures), 1):
            p, engine = futures[future]
            results[p["pypi"]][engine] = future.result()
            print(f"[{done}/{len(jobs)}] {p['pypi']} on {engine}: {results[p['pypi']][engine]['status']}", file=sys.stderr)

    versions = {}
    for engine in ENGINES:
        found = [r[engine]["version"] for r in results.values() if r.get(engine, {}).get("version")]
        versions[engine] = max(set(found), key=found.count) if found else ""
    run_url = ""
    if os.environ.get("GITHUB_RUN_ID"):
        run_url = f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    report = {
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "run": run_url,
        "engines": versions,
        "projects": {
            p["pypi"]: {"case": p["case"], "config": describe(p["config"]), "results": results[p["pypi"]]}
            for p in projects
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    passed = {e: sum(r[e]["status"] == "pass" for r in results.values()) for e in ENGINES}
    print(f"Tested {len(projects)} projects: " + ", ".join(f"{e} {n} pass" for e, n in passed.items()), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

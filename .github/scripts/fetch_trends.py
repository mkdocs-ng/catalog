#!/usr/bin/env python3
"""Fetch the PyPI download history of every catalog project into data/trends.json.

The weekly collection only records this month's downloads, and the catalog went
a year without updates (2025-11 to 2026-11), so the history CSVs can't draw a
trend. ClickPy (https://clickpy.clickhouse.com/) keeps every daily PyPI download
count since 2016 in a public ClickHouse database that anyone can query, so this
asks it for:

- ``months``: downloads in each of the last 24 complete calendar months;
- ``last30``: downloads in the 30 days up to the newest full day ClickPy has;
- ``before30``: the 30 days before that;
- ``ago90``: the 30 days that ended 90 days before ``last30`` ended, which the
  website compares ``last30`` with to find the projects that are rising.

If ClickPy can't be reached, the old file stays as it is and the script exits 0
with a warning, so the weekly update still runs.

Usage: fetch_trends.py [PROJECTS_CSV] [OUTPUT_JSON]
"""

from __future__ import annotations

import csv
import http.client
import json
import re
import sys
import time
import urllib.request
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
URL = "https://sql-clickhouse.clickhouse.com/?user=demo"
MONTHS = 24


def normalize(name: str) -> str:
    """PEP 503 name, as ClickPy stores it."""
    return re.sub(r"[-_.]+", "-", name).lower()


ERRORS = (OSError, ValueError, IndexError, http.client.HTTPException)
TRIES = 4


def query(sql: str) -> list[list[str]]:
    """Run one query; a dropped connection is tried again, up to TRIES times.

    On 2026-12-17 ClickPy cut a reply short (IncompleteRead), and that one error
    failed the whole weekly update.
    """
    request = urllib.request.Request(
        URL, data=sql.encode(), headers={"User-Agent": "mkdocs-catalog-trends"}, method="POST"
    )
    for attempt in range(1, TRIES + 1):
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                text = response.read().decode()
            return [line.split("\t") for line in text.splitlines() if line]
        except ERRORS as e:
            if attempt == TRIES:
                raise
            print(f"ClickPy query failed ({e!r}), trying again", file=sys.stderr)
            time.sleep(15 * attempt)
    raise AssertionError("unreachable")


def main(csv_path: str | None = None, out_path: str | None = None) -> int:
    csv_file = Path(csv_path) if csv_path else sorted((ROOT / "history").glob("*_projects.csv"))[-1]
    out = Path(out_path) if out_path else ROOT / "data" / "trends.json"
    with csv_file.open(encoding="utf-8") as f:
        names = sorted({normalize(r["pypi_id"]) for r in csv.DictReader(f) if r.get("pypi_id")})
    if not names:
        print("No PyPI projects found", file=sys.stderr)
        return 1
    # Only lowercase letters, digits and dashes are left after normalize().
    projects = ",".join(f"'{n}'" for n in names if re.fullmatch(r"[a-z0-9-]+", n))

    try:
        (end,) = query("SELECT max(date) FROM pypi.pypi_downloads_per_day WHERE project = 'mkdocs' FORMAT TSV")[0]
        end_day = date.fromisoformat(end)
        first_month = (end_day.replace(day=1) - timedelta(days=1)).replace(day=1)
        for _ in range(MONTHS - 1):
            first_month = (first_month - timedelta(days=1)).replace(day=1)
        monthly = query(
            f"SELECT project, toStartOfMonth(date) AS m, sum(count) FROM pypi.pypi_downloads_per_day "
            f"WHERE project IN ({projects}) AND date >= '{first_month}' AND date < '{end_day.replace(day=1)}' "
            f"GROUP BY project, m FORMAT TSV"
        )
        windows = query(
            f"SELECT project, "
            f"sumIf(count, date > '{end_day - timedelta(days=30)}'), "
            f"sumIf(count, date <= '{end_day - timedelta(days=30)}' AND date > '{end_day - timedelta(days=60)}'), "
            f"sumIf(count, date <= '{end_day - timedelta(days=90)}' AND date > '{end_day - timedelta(days=120)}') "
            f"FROM pypi.pypi_downloads_per_day "
            f"WHERE project IN ({projects}) AND date > '{end_day - timedelta(days=120)}' AND date <= '{end_day}' "
            f"GROUP BY project FORMAT TSV"
        )
    except ERRORS as e:
        print(f"::warning::Could not fetch download trends from ClickPy, keeping the old file: {e}", file=sys.stderr)
        return 0

    month_keys = []
    m = first_month
    while m < end_day.replace(day=1):
        month_keys.append(f"{m:%Y-%m}")
        m = (m + timedelta(days=32)).replace(day=1)

    data: dict[str, dict] = {n: {"months": dict.fromkeys(month_keys, 0)} for n in names}
    for project, month, count in monthly:
        if project in data:
            data[project]["months"][month[:7]] = int(count)
    for project, last30, before30, ago90 in windows:
        if project in data:
            data[project].update(last30=int(last30), before30=int(before30), ago90=int(ago90))
    for entry in data.values():
        entry.setdefault("last30", 0)
        entry.setdefault("before30", 0)
        entry.setdefault("ago90", 0)
        entry["months"] = list(entry["months"].values())

    if sum(e["last30"] for e in data.values()) == 0:
        print("::warning::ClickPy returned no downloads, keeping the old file", file=sys.stderr)
        return 0

    result = {
        "source": "ClickPy (https://clickpy.clickhouse.com/), PyPI downloads",
        "updated": end,
        "months": month_keys,
        "projects": data,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, separators=(",", ":"), sort_keys=True) + "\n", encoding="utf-8")
    print(f"Wrote download trends for {len(data)} projects up to {end} to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))

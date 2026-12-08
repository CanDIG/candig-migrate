"""`candig-migrate export` (runbook Step 1).

Exports this site's clinical data from the v3 stack:

1. GET {url}/ingest/program for this site's programs; stop if the list is empty.
2. Write programs.txt.
3. Dry run per program -> per-program, per-table counts in baseline_counts.txt.
4. Export per program -> one CSV per table in clinical_data/, written by the
   download client.
5. Count the CSV rows per program and table and compare with the baseline.
6. Warn about programs with no clinical data.
7. Write program_metadata_template.csv (never overwriting a filled-in one).

Only this site's data is exported. Every clinical request goes to federation
with `Federation: false`, so federation passes it to this site's katsu alone,
and every request is filtered to one of this site's programs. A response that
looks federated, or a record from another program, stops the export.
"""

from __future__ import annotations

import argparse
import csv
import logging
import shutil
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
from client import clinical_helpers
from client import config as client_config

from candig_migrate import workdir as wd
from candig_migrate.errors import MigrationError
from candig_migrate.model import CLINICAL_TABLES, PROGRAM_METADATA_COLUMNS
from candig_migrate.settings import Settings

# Log the download client's messages to export_log.txt too.
CAPTURE_LOGGERS = ("client",)

PROGRAMS_PATH = "/ingest/program"
# A full export of a large program can take minutes.
TIMEOUT = httpx.Timeout(900.0, connect=30.0)


def make_client(settings: Settings) -> httpx.Client:
    """HTTP client for the site. Tests replace this to mock the stack."""
    return httpx.Client(
        base_url=settings.url,
        headers={
            "Authorization": f"Bearer {settings.token}",
            "Accept": "application/json",
        },
        timeout=TIMEOUT,
    )


# ---------------------------------------------------------------- requests


def _request(client: httpx.Client, method: str, path: str, what: str, **kwargs: Any) -> Any:
    """Send a request and return its JSON body, or stop with a clear message."""
    try:
        response = client.request(method, path, **kwargs)
    except httpx.TimeoutException:
        raise MigrationError(f"Timed out while {what} ({client.base_url}{path}).")
    except httpx.RequestError as e:
        raise MigrationError(f"Could not reach {client.base_url}{path} while {what}: {e}")

    if response.status_code in (401, 403):
        raise MigrationError(
            f"Not authorised while {what} (HTTP {response.status_code}). The token may have "
            "expired, or may not belong to a site admin. Get a new site admin token and re-run."
        )
    if response.status_code != 200:
        raise MigrationError(
            f"HTTP {response.status_code} while {what} ({path}): {response.text[:500]}"
        )
    try:
        return response.json()
    except ValueError:
        raise MigrationError(f"Response while {what} ({path}) is not JSON: {response.text[:500]}")


def fetch_programs(client: httpx.Client) -> list[str]:
    """This site's programs, from the ingest service. Reads this site's Vault only."""
    body = _request(client, "GET", PROGRAMS_PATH, "listing this site's programs")
    if not isinstance(body, list) or not all(isinstance(p, str) for p in body):
        raise MigrationError(f"Unexpected response listing programs: {str(body)[:500]}")
    return sorted({p.strip() for p in body if p.strip()})


def fetch_clinical(client: httpx.Client, program_id: str, summary_only: bool) -> dict[str, Any]:
    """Katsu's clinical download response for one program, from this site only.

    Returns {"summary": {"record_counts": {...}}, "data": {table: [records]} or None}.
    """
    request = clinical_helpers.build_clinical_request_payload(
        program_ids=[program_id], summary_only=summary_only
    )
    what = f"{'counting' if summary_only else 'exporting'} clinical data for {program_id}"
    body = _request(
        client,
        "POST",
        client_config.FEDERATION_PATH,
        what,
        json=request,
        headers={"Federation": "false", "Content-Type": "application/json"},
    )

    # With Federation: false, federation returns one object for this site. A
    # list means the request went to other sites as well.
    if isinstance(body, list):
        raise MigrationError(
            f"Federation queried other sites while {what}, although the request asked for "
            "this site only. Stopping so that no other site's data is exported."
        )
    if not isinstance(body, dict) or body.get("status") != 200:
        detail = body.get("message") or body.get("results") if isinstance(body, dict) else body
        raise MigrationError(f"katsu returned an error while {what}: {str(detail)[:500]}")

    results = body.get("results")
    if not isinstance(results, dict) or not isinstance(results.get("summary"), dict):
        raise MigrationError(f"Unexpected katsu response while {what}: {str(results)[:500]}")
    counts = results["summary"].get("record_counts")
    if not isinstance(counts, dict):
        raise MigrationError(f"katsu response has no record counts while {what}.")
    if set(counts) != set(CLINICAL_TABLES):
        raise MigrationError(
            f"katsu returned tables {sorted(counts)} while {what}; expected the 12 v3 tables. "
            "Is this site still on the v3 release?"
        )
    return results


# ---------------------------------------------------------------- files


def write_programs(folder: Path, programs: list[str]) -> None:
    (folder / wd.PROGRAMS).write_text("".join(f"{p}\n" for p in programs), encoding="utf-8")


def write_baseline(folder: Path, baseline: dict[str, dict[str, int]]) -> None:
    lines = ["\t".join(wd.BASELINE_HEADER)]
    for program_id in sorted(baseline):
        for table in CLINICAL_TABLES:
            lines.append(f"{program_id}\t{table}\t{baseline[program_id][table]}")
    (folder / wd.BASELINE_COUNTS).write_text("\n".join(lines) + "\n", encoding="utf-8")


def count_csv_rows(clinical_dir: Path) -> dict[str, Counter[str]]:
    """Rows per program in each table's CSV: {table: Counter(program_id -> rows)}."""
    counts: dict[str, Counter[str]] = {}
    for table in CLINICAL_TABLES:
        path = clinical_dir / f"{table}.csv"
        counts[table] = Counter()
        if not path.is_file():
            continue
        with path.open(newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            if "program_id" not in (reader.fieldnames or ()):
                raise MigrationError(f"{path} has no program_id column.")
            for row in reader:
                counts[table][row["program_id"]] += 1
    return counts


def write_metadata_template(folder: Path, programs: list[str], log: logging.Logger) -> None:
    """Write the template, unless one exists: it may already be filled in."""
    path = folder / wd.PROGRAM_METADATA_TEMPLATE
    if path.exists():
        with path.open(newline="", encoding="utf-8") as f:
            existing = {row.get("program_id", "").strip() for row in csv.DictReader(f)}
        log.warning(
            "%s already exists, so it was not overwritten, in case it has been filled in.",
            path.name,
        )
        missing = [p for p in programs if p not in existing]
        if missing:
            log.warning("It has no row for: %s. Add rows for them if needed.", ", ".join(missing))
        return
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=PROGRAM_METADATA_COLUMNS)
        writer.writeheader()
        for program_id in programs:
            writer.writerow({"program_id": program_id})


# ---------------------------------------------------------------- command


def run(settings: Settings, args: argparse.Namespace, log: logging.Logger) -> None:
    folder = settings.workdir
    log.info("Site: %s", settings.url)
    log.info("Working folder: %s", folder.resolve())

    with make_client(settings) as client:
        # 1-2. This site's programs.
        programs = fetch_programs(client)
        if not programs:
            raise MigrationError(
                "The ingest service lists no programs for this site, so there is nothing to "
                "export. The export never runs without a program list, because it would "
                "then include other sites' data."
            )
        write_programs(folder, programs)
        log.info("%d programs: %s", len(programs), ", ".join(programs))

        # 3. Baseline counts.
        baseline: dict[str, dict[str, int]] = {}
        for program_id in programs:
            counts = fetch_clinical(client, program_id, summary_only=True)["summary"]["record_counts"]
            baseline[program_id] = {table: int(counts[table]) for table in CLINICAL_TABLES}
            log.info("Counted %s: %d donors", program_id, baseline[program_id]["donors"])
        write_baseline(folder, baseline)
        totals = {t: sum(baseline[p][t] for p in programs) for t in CLINICAL_TABLES}
        log.info("Baseline totals: %s", ", ".join(f"{t} {n}" for t, n in totals.items()))

        # 4. Export.
        records: dict[str, list[dict[str, Any]]] = {table: [] for table in CLINICAL_TABLES}
        for program_id in programs:
            if baseline[program_id]["donors"] == 0:
                continue
            results = fetch_clinical(client, program_id, summary_only=False)
            data = results.get("data") or {}
            for table in CLINICAL_TABLES:
                rows = data.get(table) or []
                other = {r.get("program_id") for r in rows} - {program_id}
                if other:
                    raise MigrationError(
                        f"The export of {program_id} returned {table} records from other "
                        f"programs: {', '.join(sorted(map(str, other)))}."
                    )
                records[table].extend(rows)
            log.info("Exported %s", program_id)

    clinical_dir = folder / wd.CLINICAL_DATA
    if clinical_dir.exists():
        log.info("Replacing the previous %s/", wd.CLINICAL_DATA)
        shutil.rmtree(clinical_dir)
    clinical_dir.mkdir()
    clinical_helpers.write_clinical_csvs(records, str(clinical_dir))

    # 5. Check the CSVs on disk against the baseline.
    on_disk = count_csv_rows(clinical_dir)
    mismatches = []
    for program_id in programs:
        for table in CLINICAL_TABLES:
            expected = baseline[program_id][table]
            found = on_disk[table][program_id]
            if found != expected:
                mismatches.append(f"{program_id} {table}: expected {expected}, exported {found}")
    for table in CLINICAL_TABLES:
        unexpected = set(on_disk[table]) - set(programs)
        if unexpected:
            mismatches.append(f"{table}: rows for programs not in {wd.PROGRAMS}: {', '.join(sorted(unexpected))}")
    if mismatches:
        raise MigrationError(
            "The export does not match the baseline counts. Make sure clinical data is not "
            "changing, then re-run `export`.\n  " + "\n  ".join(mismatches)
        )
    log.info("Every CSV matches the baseline counts.")

    # 6. Programs with no clinical data.
    empty = [p for p in programs if baseline[p]["donors"] == 0]
    if empty:
        log.warning(
            "These programs are registered but have no clinical data in katsu: %s. "
            "Confirm this is expected.",
            ", ".join(empty),
        )

    # 7. Program metadata template.
    write_metadata_template(folder, programs, log)
    log.info(
        "Exported %d donors from %d programs to %s/",
        totals["donors"],
        len(programs) - len(empty),
        wd.CLINICAL_DATA,
    )

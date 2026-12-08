# CLAUDE.md

This file provides guidance to Claude Code when working with code in this repository.

## What this is

`candigv2-migration` provides `candig-migrate`, a one-off command-line tool that moves a CanDIG site's clinical data from the MoH clinical data model v3 to v4. Sites run it around the upgrade to the CanDIG stable release that introduces v4.

The full process is in [docs/v3_to_v4_migration_runbook.md](docs/v3_to_v4_migration_runbook.md). Read it before changing behaviour: it is the spec, and code and runbook must stay in step. If a change alters what a site has to do, update the runbook in the same change.

## The migration in brief

1. **Back up and export (v3 stack).** Site runs `make backup-all-postgres` and `make backup-vault` in CanDIGv2, then `candig-migrate export`.
2. **Transform and report (local files only).** `candig-migrate transform` (also writes the migration report), `signoff`.
3. **Upgrade (destructive).** `candig-migrate upgrade`, run on the server against the CanDIGv2 checkout. Drops only katsu's `clinical` database, clears Redis db 1, runs `make rebuild-keep-data`, checks katsu, runs the production-safe integration tests without `TestKatsu`.
4. **Ingest (v4 stack).** `candig-migrate ingest`, refused unless `upgrade` succeeded. Once every program has ingested, runs `make test-integration-prod ARGS='-k TestKatsu'` in the CanDIGv2 checkout (left out of `upgrade` because katsu is empty then).
5. **Verify.** Manual checks in the runbook.

## Decisions already made

- **Separate repo, not part of CanDIGv2.** Sites run `export` and `transform` while still on v3, before checking out the new CanDIGv2 release.
- **Every step runs on the server** (decided 2026-12-07). The runbook tells sites to install `candig-migrate` on the CanDIGv2 host and run the whole workflow there from one working folder, so the folder never has to be copied between machines. The code does not enforce this: only `upgrade` needs local Docker and the CanDIGv2 checkout.
- **One CLI with subcommands:** `export`, `transform`, `signoff`, `upgrade`, `ingest`, `status`. There is no separate `report` command: `transform` writes the report. Keep it small: `argparse` or `click`, nothing designed for future migrations.
- **The destructive upgrade step is the `upgrade` command in this tool** (decided 2026-12-07; it was going to be a bash script in CanDIGv2). It runs on the server, in the CanDIGv2 checkout given by `--candigv2-repo` / `CANDIG_MIGRATE_CANDIGV2_REPO` / `candigv2-repo` in the config, and runs CanDIGv2's own `make` targets and `docker` commands there. It requires a signed-off report and asks twice before dropping anything. Being in this tool means it shares the config file, order checks and logging (`upgrade_log.txt`), and `ingest` requires it to have succeeded.
- **Working folder (`--workdir`).** Every command reads its inputs from and writes its outputs to one folder. That folder is the record of the migration. Fixed file names:
  - `programs.txt`, `baseline_counts.txt`, `clinical_data/`, `program_metadata_template.csv` (from `export`)
  - `clinical_data_map.json` (from `transform`)
  - `migration_report.html` or `.md` (format not decided), `migration_report.json` (also from `transform`; `signoff` writes name and date into it)
  - `ingest_log.json` (from `ingest`)
  - one log file per command, e.g. `export_log.txt`
- **Order is enforced.** Each command checks the previous step's outputs exist and succeeded. `ingest` refuses unless the report is signed off. `signoff` is refused while any program fails. Re-running `transform` clears the sign-off.
- **Shared settings:** `--url` (site CanDIG URL), `--token` (site admin token), `--workdir`. Each can also come from an environment variable or a TOML config file (`candig-migrate.toml` in the current folder, or `--config`/`CANDIG_MIGRATE_CONFIG`). Priority: option, then environment variable, then config file. A config file holding a token is refused unless only its owner can read it.
- **Export is always limited to this site's programs.** The download client queries through federation and merges results from every connected site. `export` must always pass the program list, and must stop if the list is empty rather than running unfiltered.
- **Single ingest for all programs.** One `POST /ingest` of the whole file; `--programs` re-submits selected programs only. `ingest` never deletes data: deleting a failed program's partial data in katsu stays a manual step.
- **No backup in this tool and no change-detection check.** The runbook tells sites to freeze clinical changes from Step 1 and start again if data may have changed.

## First tasks

1. Scaffold the package: `pyproject.toml` with `uv`, `src/` layout, entry point `candig-migrate`, Python >= 3.10 (matches the download client).
2. Shared modules: settings (`--url`, `--token`, `--workdir`, env var fallbacks), working-folder paths and order checks, per-command logging, `status`.
3. Build `export` (runbook Step 1, and "Tooling to build" item 1):
    1. Get the site's programs from the ingest service: `GET {url}/ingest/program` (returns a JSON list of program IDs from this site's Vault; not federated; needs a site admin token). Stop if empty.
    2. Write `programs.txt`.
    3. Download client dry run for those programs → per-table counts → `baseline_counts.txt`.
    4. Download client clinical export for those programs → `clinical_data/` (up to 12 CSVs, one per table).
    5. Check each CSV's row count against the baseline and that every program appears. Fail on mismatch.
    6. List programs with no clinical data (warning, not error).
    7. Write `program_metadata_template.csv`: v4 program columns, one row per program, only `program_id` filled.
4. Stub `transform`: it should exit with a clear message that it is not available until the clinical_ETL v4 release exists.

`signoff` and `ingest` come later; `transform` (with the report) waits on clinical_ETL v4. See the runbook for their behaviour.

## How `export` calls the stack (decided)

The download client ([candigv2-download-client](https://github.com/CanDIG/candigv2-download-client)) is a library dependency, pinned to tag `v0.9.0` in `pyproject.toml` (it is not on PyPI). `export` uses only two of its functions:

- `clinical_helpers.build_clinical_request_payload(program_ids=[...], summary_only=...)` to build the request.
- `clinical_helpers.write_clinical_csvs(...)` to write `clinical_data/`, so the CSVs are exactly what the client produces and what the transform mapping expects.

`export` sends the HTTP requests itself with `httpx`, not with the client's `execute_federation_call`:

- It sends `Federation: false`, so federation passes the request to this site's katsu only. Federation then returns one object, `{"status", "results", "service"}`, where `results` is katsu's response, instead of a list with one entry per site. `execute_federation_call` expects the list and breaks on the object.
- The client's server URL is hard-coded (`config.DEFAULT_BASE_URL`); `export` uses `--url` instead.

One dry run and one export per program, which gives per-program baseline counts for the report and keeps each request small. Katsu (`chord_metadata_service/mohpackets/apis/download.py` on `develop`) returns `summary.record_counts` for the 12 tables and `data` with one list per table; every record has `program_id`.

Tests mock the stack with `httpx.MockTransport` by replacing `export.make_client`.

## v4 program metadata columns

For `program_metadata_template.csv`, from katsu's v4 `Program` model:

`program_id`, `program_name`, `program_description`, `keywords`, `status`, `context`, `participant_criteria`, `principal_investigators`, `lead_organizations`, `collaborators`, `funding_sources`, `publication_links`, `program_url`, `pancan_cohort`, `pancan_id`

Multi-value cells use `|`. Fixed values: `status` is `Ongoing` or `Completed`; `context` is `Clinical` or `Research`; `pancan_cohort` is `Yes` or `No`. Do not include `metadata`, `created` or `updated`: ingest computes `metadata` and katsu sets the timestamps.

## Related code

- **CanDIGv2** (`CanDIG/CanDIGv2`): the stack. `site_admin_token.py` gets a site admin token; `make test-integration-prod` runs the production-safe tests.
- **candig-ingest** (`CanDIG/candigv2-ingest`): `GET /program` lists programs; `POST /ingest` queues clinical ingest and returns a `queue_id`; `GET /status/{queue_id}` reports per-program results. Branch `v4-clinical-etl` reads the `programs` root (program metadata) from the ingest JSON; `v4-data-model` ignores it.
- **clinical_ETL_code** (`CanDIG/clinical_ETL_code`): branch `v4-program-donor-multiroot` has `MoHSchemaV4`, reads an optional program sheet (`Program.csv`) and writes a `programs` root alongside `donors`. Not released yet. The v3-to-v4 mapping template and functions will live there.
- **katsu** (`CanDIG/katsu`): branch `features/model_4`. Migrations `0003` to `0011` define the v3-to-v4 field changes listed in the runbook.

## Conventions

- Default branch `develop`; work on branches cut from it.
- All tests must pass before opening a PR.

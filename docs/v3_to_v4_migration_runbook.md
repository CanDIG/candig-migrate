# CanDIG clinical data migration runbook: MoH model v3 to v4

2026-12-01

## Overview

This runbook moves a site's clinical data from the MoH clinical data model v3 to v4 when the site upgrades to the new CanDIG stable release. Clinical data is exported, transformed to v4 and re-ingested into an empty katsu database. All other data stays where it is.

**Who runs it:** the site's CanDIG administrator, with a site admin account.

**What changes:** only katsu's clinical database (`clinical`). DRS, htsget, rnaget, Keycloak and Vault data are kept, including program authorisations, DAC access and S3 credentials.

**Why re-ingest instead of upgrading in place:** v4 renames, removes and adds fields. Transforming the data outside the stack lets you review every change in a report before anything is deleted.

**Tools:** the work is done with `candig-migrate`, a command-line tool installed from its own repository. The one destructive step, emptying the katsu database during the upgrade, is its own command, `candig-migrate upgrade`. Run every step on the CanDIGv2 host (the server), from one working folder.

**Downtime:** clinical data is unavailable in the portal from Step 3 until Step 5 signs off. Steps 1 and 2 run while the v3 stack stays online.

| Stage                                   | Stack version | Run with                                        | Destructive?             | Gate to continue                                  |
| --------------------------------------- | ------------- | ----------------------------------------------- | ------------------------ | ------------------------------------------------- |
| 1. Back up and export                   | v3            | `make` backups, `candig-migrate export`         | No                       | Backups valid; export counts match the live stack |
| 2. Transform and report                 | v3            | `candig-migrate transform`, `signoff`           | No                       | Migration report passes and is signed off         |
| 3. Upgrade with an empty katsu database | v3 to v4      | `candig-migrate upgrade`                        | Yes: katsu database only | katsu healthy, migrations applied, zero donors    |
| 4. Ingest transformed data              | v4            | `candig-migrate ingest`                         | No                       | Every program ingests successfully                |
| 5. Verify and sign off                  | v4            | Checks below                                    | No                       | Counts match the Step 2 report                    |

## Before you start

Have all of the following ready before Step 1. Steps 3 to 5 should run in one scheduled window.

- [ ] **Site admin access.** A site admin account on this site's Keycloak and a valid token. A curator or team member account only exports the programs it can read, with no warning that the export is partial.
- [ ] **Shell access to the CanDIGv2 host.** Needed for the backups in Step 1 and the upgrade in Step 3, with `.env` and `env.sh` up to date.
- [ ] **`candig-migrate` installed** on the CanDIGv2 host. Run every step there: Step 3 has to, and keeping all steps on one machine keeps the working folder in one place. Installing it also installs the matching versions of the download client and clinical_ETL v4.
- [ ] **A working folder** for `candig-migrate`, for example `migration/`. Every command reads and writes there, and it becomes the record of the migration. Keep it on the server, outside the CanDIGv2 checkout, so checking out the new release in Step 3 does not touch it. Use the same folder for every step.
- [ ] **Disk space.** Room for a full Postgres and Vault backup, the CSV export and the transformed output. Check free space against the size of the existing backups.
- [ ] **An archive location off the server** for the backups and the working folder.
- [ ] **A downtime window announced to users.** The portal shows no clinical data from Step 3 until Step 5 signs off.
- [ ] **A sign-off person** who will review the migration report in Step 2 and the verification in Step 5.

## Step 1: Back up and export (v3 stack)

Step 1 produces a restorable backup, a baseline count of every clinical record, and the clinical data as CSV files. The v3 stack stays online throughout, and nothing is changed.

**Stop clinical data changes from this point.** Tell curators that clinical ingests, edits and deletions are frozen from the start of Step 1 until the migration is finished. Changes to users, DAC access and program authorisations can continue, because the migration does not touch Vault.

1. **Back up all Postgres databases.** From the CanDIGv2 directory, run `make backup-all-postgres`. This writes a `pg_dump` of the DRS, htsget, katsu (`clinical`) and rnaget databases to `$BACKUP_LOCATION` (default `tmp/backups`).
2. **Back up Vault.** Run `make backup-vault`. Vault holds program authorisations, site roles, DAC access and S3 credentials.
3. **Back up Keycloak, if it stores your users' usernames and passwords.** The commands above do not cover Keycloak. If your site's Keycloak holds user accounts and passwords itself, rather than signing users in through another identity provider, your site is responsible for backing it up, with your usual Keycloak backup method. The migration is not expected to remove or change the Keycloak container or its data: `make rebuild-keep-data` in Step 3 keeps Keycloak and rebuilds the other services around it. Back it up anyway, so user accounts can be recovered if anything goes wrong.
4. **Check the katsu backup.** Run `head tmp/backups/clinical-backup.sql | grep "PostgreSQL database dump"`. If it prints nothing, stop and fix the backup before going further.
5. **Copy every backup file off the server** to the archive location, and leave the originals in `$BACKUP_LOCATION`. Do not move them: `upgrade` checks the katsu backup there before it deletes anything, and Rollback restores from it. Step 3 cannot start until the copy is done.
6. **Export the clinical data:**

   ```bash
   candig-migrate export --url <SITE_URL> --token <SITE_ADMIN_TOKEN> --workdir migration/
   ```

   It does the following, and stops at the first failure.
   1. **Lists this site's programs** with the ingest service's `GET $CANDIG_INGEST_PUBLIC_URL/program`. This reads the programs registered in this site's Vault. It is not federated, so it never returns other sites' programs. It stops if the list is empty.
   2. **Saves the program list** to `programs.txt`, so later steps use exactly the same set.
   3. **Records the baseline counts** with a dry run (counts only) for each program. It saves the record count of each of the 12 clinical tables, per program, to `baseline_counts.txt`. Steps 2 and 5 are measured against it.
   4. **Exports the clinical data** for each program. The download client writes up to 12 CSV files, one per table, into `clinical_data/`. Any `clinical_data/` from an earlier run is replaced.
   5. **Checks the export is complete.** It counts the rows of each CSV per program and compares them with `baseline_counts.txt`. Any mismatch is reported, and the export must be re-run before continuing.
   6. **Lists programs with no clinical data.** A program can be registered in Vault but have no data in katsu. These are listed for the administrator to confirm, not treated as errors. They are usually leftovers, and are left out of the transformation in Step 2.
   7. **Writes a program metadata template.** It creates `program_metadata_template.csv`, with one row per program in `programs.txt` and a column for each v4 program field. Filling it in is optional (see Step 2). If the file already exists, it is not overwritten, in case it has been filled in; programs it has no row for are listed.

**The export is always limited to this site's data.** Clinical requests go through federation, which normally sends them to every connected site and merges the results. Other sites' data must not be re-ingested here, so `export` uses two safeguards. Every request carries the `Federation: false` header, so federation passes it to this site's katsu only, and `export` stops if the response comes from more than one site. Every request is also filtered to one program from `programs.txt`, and `export` stops if a record from any other program comes back. This is also why `export` stops if the program list is empty, rather than exporting with no filter.

**Program details are not exported.** The client exports donors and everything below them, but not the program table, and v3 programs hold no descriptive fields anyway. v4 adds program fields such as name, description and principal investigators. Sites can supply these through the program metadata template in Step 2.

## Step 2: Transform and review the migration report

Step 2 turns the v3 CSV export into v4 ingest-ready JSON and produces a report of everything that changed. Continue to Step 3 only if the report passes and is signed off. This step changes nothing on the stack, so it can be repeated as often as needed.

1. **Optionally, fill in the program metadata.** Complete `program_metadata_template.csv` from Step 1 for any programs you have details for (see Program metadata below). Programs can be left blank.
2. **Transform the export and generate the migration report:**

   ```bash
   candig-migrate transform --workdir migration/ [--program-metadata migration/program_metadata_template.csv]
   ```

   If a program metadata file is given, it is added to the input as the program sheet. `transform` then runs clinical_ETL's `CSVConvert` at the v4 release with the v3-to-v4 mapping. This writes `clinical_data_map.json`, which holds the v4 donor records, a program record for each program with metadata, validation errors and warnings, and summary statistics. It then compares the output with the export and the baseline counts, and writes the migration report.

3. **Read the summary page** of the report. It gives one status per program: pass, warning or fail.
4. **Review every warning and failure** using the detail sections of the report.
5. **Fix and re-run if needed.** Data problems are fixed in the CSVs or the program metadata file, or by adjusting the mapping, then steps 2 to 4 are repeated. Never edit `clinical_data_map.json` by hand.
6. **Sign off.** The sign-off person records that the report was reviewed and accepted:

   ```bash
   candig-migrate signoff --workdir migration/ --by "<name>"
   ```

   This records the name and date in `migration_report.json`. It is refused while any program fails. `upgrade` and `ingest` both check for it.

### How v3 fields change

Every v3 field falls into one of these groups. The field-by-field rules are in Tooling to build, item 2.

| Change                   | Examples                                               | What the migration does                                                             | Shown in the report as                          |
| ------------------------ | ------------------------------------------------------ | ----------------------------------------------------------------------------------- | ----------------------------------------------- |
| Unchanged                | Most identifiers and core fields                       | Copies the value                                                                    | Counts only                                     |
| Renamed or reshaped      | `*_not_available` flags become `missing_reason` values | Maps the value with a migration function                                            | Count of values changed, per field              |
| Removed in v4            | Surgery margin types involved                          | Cannot carry the value over                                                         | Every non-empty value lost, per donor and field |
| New in v4                | Treatment setting, radiopharmaceutical therapy         | Leaves the field empty                                                              | List of new fields to fill in later             |
| New in v4, program level | Program name, description, principal investigators     | Fills them from the program metadata file, if supplied; otherwise leaves them empty | Which programs have metadata and which do not   |

### Program metadata (optional)

v4 programs can carry descriptive details that v3 did not have. Supply them by filling in `program_metadata_template.csv` from Step 1. Each row is one program, identified by `program_id`. Leave a cell empty if the value is unknown. Separate multiple values in a cell with `|`, for example `UHN|UBC`.

| Column                    | Values                             |
| ------------------------- | ---------------------------------- |
| `program_id`              | Pre-filled. Do not change.         |
| `program_name`            | Text                               |
| `program_description`     | Text                               |
| `keywords`                | Multiple values, separated by `\|` |
| `status`                  | `Ongoing` or `Completed`           |
| `context`                 | `Clinical` or `Research`           |
| `participant_criteria`    | Text                               |
| `principal_investigators` | Multiple values, separated by `\|` |
| `lead_organizations`      | Multiple values, separated by `\|` |
| `collaborators`           | Multiple values, separated by `\|` |
| `funding_sources`         | Multiple values, separated by `\|` |
| `publication_links`       | Multiple URLs, separated by `\|`   |
| `program_url`             | One URL                            |
| `pancan_cohort`           | `Yes` or `No`                      |
| `pancan_id`               | One value                          |

The values for `status`, `context` and `pancan_cohort` are fixed lists in the v4 katsu schema, and anything else fails validation. The program's `metadata` field (completeness statistics) is not supplied here: ingest calculates it.

Supply program metadata now if you have it. Ingest creates each program once and does not update existing programs, so details cannot be added later by re-running ingest. Changing them afterwards needs katsu's program endpoint, or deleting and re-ingesting the program.

### What the migration report contains

- **Summary:** per program, donors and records in the export against donors and records in the output, and a pass, warning or fail status. This part is meant to be read in a couple of minutes.
- **Data lost:** every value in a field removed in v4, by donor and field.
- **Values changed:** each field transformed by a migration function, with counts and a sample of before and after values.
- **Validation results:** errors and warnings from clinical_ETL, by donor and field.
- **Identifier check:** confirmation that every `program_id`, `submitter_donor_id` and `submitter_sample_id` in the export is in the output unchanged. Genomic files in DRS link to clinical data through these IDs.
- **New fields:** v4 fields that are empty after migration.
- **Program metadata:** for each program in `programs.txt`, whether metadata was supplied, and any metadata rows that do not match a program in `programs.txt`.
- **Programs with no donors:** programs in `programs.txt` that have no clinical data. They are left out of the transformation, and any metadata supplied for them is not ingested.

### Go or no-go

A program **passes** when its donor and record counts match the baseline, it has no validation errors, and every identifier is unchanged.

A program gets a **warning** when the only differences are expected ones: values lost from removed fields, warnings that do not block ingest, or no program metadata supplied. A program with no donors also gets a warning: it is left out of the transformation, and any metadata row for it is not ingested. Warnings need sign-off.

A program **fails** on any unexplained count difference, a validation error, or a changed identifier. Do not continue to Step 3 while any program fails.

A program metadata row for a `program_id` that is not in `programs.txt` also **fails** the report. Ingest only creates program records for programs that have donors, so that row would be silently dropped. This is usually a typo in the `program_id`.

## Step 3: Upgrade CanDIGv2 Stack with an empty katsu database

Step 3 upgrades the stack to the new stable release and gives katsu an empty `clinical` database. Every other database is kept. This is the only destructive step, and downtime starts here.

**Check out the new release first.** In the CanDIGv2 directory, check out the new stable release, update the submodules, and copy any new settings from `etc/env/example.env` into `.env`. The release notes list the exact commands.

**If clinical data may have changed since Step 1, start again from Step 1.** Any ingest, edit or deletion in katsu after the export is missing from the transformed data, and is lost when the database is dropped below. The Step 1 backup would also be out of date for rollback. If there is any doubt, redo Steps 1 and 2 before continuing.

Then run the upgrade, with the same working folder as Steps 1 and 2:

```bash
candig-migrate upgrade --candigv2-repo <path to CanDIGv2> --url <SITE_URL> --token <SITE_ADMIN_TOKEN> --workdir migration/
```

`--candigv2-repo` is the CanDIGv2 checkout at the new release. It can also be set as `candigv2-repo` in `candig-migrate.toml`. Run it from the shell you use for CanDIGv2's `make` commands, with CanDIGv2's Python environment active: `upgrade` reads the stack's settings with CanDIGv2's own `settings.py`.

It does the following, in order, and stops at the first failure.

1. **Pre-flight checks.** `migration_report.json` shows the report was signed off; `KATSU_DB` and `BACKUP_LOCATION` are set in CanDIGv2's `.env`; the Postgres and Redis containers are running; and the Step 1 backup, `$BACKUP_LOCATION/$KATSU_DB-backup.sql`, is a complete `pg_dump` file. It warns if the backup was taken more than a day before the export.
2. **Confirmation.** Prints what will be deleted, the CanDIGv2 release it will rebuild from, and who signed off the report. Asks whether any clinical data has changed since the export (type `no` to continue), then asks you to type the database name (`clinical`).
3. **Drop the katsu database.** Runs `dropdb --force clinical` inside the Postgres container. `--force` disconnects the running v3 katsu, which returns errors until it is replaced in step 5. The DRS, htsget and rnaget databases are not touched.
4. **Clear katsu's cache.** Clears Redis database 1, which only katsu uses. Otherwise the portal could keep showing v3 counts until the cache expires.
5. **Upgrade the stack.** Runs `make rebuild-keep-data`, showing its output and saving it in `upgrade_log.txt`. On a production stack (`CANDIG_DEBUG_MODE=0`), `make` asks you to type `I UNDERSTAND` first. This rebuilds every service on the new release and keeps Postgres, Redis, Keycloak, Vault and logging. On startup, katsu v4 creates an empty `clinical` database and applies all its migrations.
6. **Check katsu.** Waits up to 15 minutes for katsu to respond at `<SITE_URL>/katsu/v3/service-info`, then confirms every migration is applied (`manage.py migrate --check`) and the database holds zero programs and donors.
7. **Run the production-safe integration tests.** Runs `make test-integration-prod ARGS='-k "not TestKatsu"'`, passing the token as `SITE_ADMIN_TOKEN` in the environment. These tests only read from the stack. They confirm Keycloak, Tyk, OPA, htsget, query and federation all work on the new release before any data is ingested. `TestKatsu` is left out because its two tests expect katsu to hold programs and donors, which it does not yet. `ingest` runs it in Step 4, once the data is in. If any test fails, fix the stack before Step 4, or follow Rollback.

**Why the database is dropped before the rebuild:** if the v3 data were still there, the v4 migrations would run against it. They could fail on values that no longer fit, such as fields whose type changes, and any data left behind would clash with the re-ingest in Step 4.

**What is kept:** genomic file records (DRS), variant indexes (htsget), expression data (rnaget), users (Keycloak), and program authorisations, site roles, DAC access and S3 credentials (Vault and OPA).

**If `upgrade` stops partway**, read its last message, which is also in `upgrade_log.txt`. Before step 3 nothing has been deleted, so fix the problem and re-run. From step 3 on, either re-run `upgrade` or follow Rollback. A re-run asks for confirmation again; if the database has already been dropped, it skips the drop and carries on from step 4.

## Step 4: Ingest the transformed clinical data

Step 4 loads `clinical_data_map.json` into the upgraded stack in a single ingest covering all of the site's programs, and keeps a log of the result for each program. A failed program can be fixed and re-ingested without touching the others.

```bash
candig-migrate ingest --candigv2-repo <path to CanDIGv2> --url <SITE_URL> --token <SITE_ADMIN_TOKEN> --workdir migration/
```

It does the following.

1. **Checks the report was signed off.** It refuses to run otherwise.
2. **Submits the whole file** to the ingest service: `POST $CANDIG_INGEST_PUBLIC_URL/ingest`. The service queues the job and returns a `queue_id`.
3. **Polls** `GET $CANDIG_INGEST_PUBLIC_URL/status/{queue_id}` until the job finishes.
4. **Writes the result** to `ingest_log.json`: the `queue_id`, start and end time, and the status and any errors for each program. It prints a short summary listing any programs that need to be re-submitted.
5. **Runs katsu's integration tests,** once every program has ingested successfully: `make test-integration-prod ARGS='-k TestKatsu'` in the CanDIGv2 checkout, with the token passed in the environment. They confirm katsu v4 returns programs and donors through its API. If they fail, `ingest` fails, but the data stays in katsu: investigate katsu, then re-run the tests with `make test-integration-prod SITE_ADMIN_TOKEN=<token> ARGS='-k TestKatsu'`. If some programs failed, the tests run after the re-submission that makes every program succeed.

**What the ingest service checks first.** Before writing anything, it validates every donor against the schema of the running v4 katsu, and warns if the file was built from a different schema version. It also refuses any program with no authorisation in Vault. Those authorisations were kept in Step 3, so each program should already exist. If any program fails these checks, the whole submission is rejected, nothing is written, and the response names the failing programs. Fix them (go back to Step 2) and submit again.

**How it runs.** Once the checks pass, the service ingests the programs one after another and records a result for each. A failure in one program does not stop the others.

**If a program fails during ingest:**

1. Read its errors in `ingest_log.json`.
2. Delete that program's partial data in katsu (katsu `DELETE /v3/ingest/program/{program_id}/`). Do not delete the program through the ingest service, which may also remove its authorisation from Vault.
3. Fix the cause, either by going back to Step 2 for that program or by fixing the stack.
4. Re-ingest only the failed programs, with `candig-migrate ingest ... --programs <PROGRAM_1> <PROGRAM_2>`.

Katsu ingest is not all-or-nothing: if a batch fails partway, the records before the failure stay in the database. That is why a failed program is deleted before it is re-ingested.

## Step 5: Verify and sign off

Step 5 confirms the v4 stack holds the same donors as before, with every expected change explained in the Step 2 report, before users are let back in.

- [ ] **The ingest succeeded.** Every program in `ingest_log.json` shows success.
- [ ] **Record counts match.** Run the download client dry run again on the v4 stack, for the programs in `programs.txt`. Donor counts must equal `baseline_counts.txt`. Counts for other tables must equal the output counts in the Step 2 report.
- [ ] **Genomic links are intact.** For each program, every sample with files in DRS has a matching sample registration in katsu. Check this by running a genomic search in the portal for a program known to have variant data, and confirming donors come back.
- [ ] **The portal shows the data.** Program overview pages show donor counts and completeness statistics. Completeness is recalculated during ingest.
- [ ] **Production-safe integration tests pass.** Run the full set once more, `make test-integration-prod SITE_ADMIN_TOKEN=<token>`, with nothing left out. `ingest` has already run `TestKatsu`.
- [ ] **Sign-off recorded.** The sign-off person confirms the checks above, with the date.
- [ ] **Users told the site is back.** Announce the end of the downtime window.

Keep the backups and the whole working folder together in the archive location. They are the record of what was migrated.

## Rollback

If Step 3, 4 or 5 cannot be completed in the downtime window, go back to the v3 release and restore the katsu database from the Step 1 backup. Only katsu's data changed, so only katsu is restored.

1. **Return to the v3 release.** Check out the previous stable release in the CanDIGv2 directory, update the submodules, and restore the previous `.env`.
2. **Rebuild the stack.** Run `make rebuild-keep-data`.
3. **Point the restore at the backup.** Write the absolute path of `clinical-backup.sql` from Step 1 into `lib/katsu/restore.txt`.
4. **Restore katsu.** Run `make restore-postgres-katsu`. It drops the `clinical` database, reloads it from the backup, and restarts katsu.
5. **Clear katsu's cache.** Clear Redis database 1 so the portal does not show stale counts.
6. **Check the data is back.** Run the download client dry run and compare with `baseline_counts.txt`.

Vault and the other databases do not need restoring, because the migration does not change them. If they were changed by mistake, restore them from the Step 1 backups with `make restore-vault` and `make restore-all-postgres`.

## Tooling to build

The runbook depends on three pieces of tooling.

| #   | Tool                                                      | Used in                                    | Location                                  |
| --- | --------------------------------------------------------- | ------------------------------------------ | ----------------------------------------- |
| 1   | `candig-migrate` command-line tool                        | Steps 1, 2 and 4                           | Its own repository, installable with uv   |
| 2   | v3-to-v4 manifest, mapping template and mapping functions | Step 2, through `candig-migrate transform` | clinical_ETL, shipped with the v4 release |
| 3   | Upgrade command, `candig-migrate upgrade`                 | Step 3                                     | `candig-migrate`                          |

### 1. `candig-migrate` command-line tool

One Python package that runs every step of the migration except the backups. It is kept in its own repository, not in CanDIGv2, because sites run `export` and `transform` while still on the v3 release, before they check out the new CanDIGv2. Sites run every step on the CanDIGv2 host, from one working folder.

It is a one-off tool, so it should stay small: a handful of subcommands built with `argparse` or `click`, and nothing designed for future migrations.

**Shared across all commands:**

- **Settings:** `--url` (the site's CanDIG URL), `--token` (a site admin token) and, for `upgrade` and `ingest`, `--candigv2-repo` (the CanDIGv2 checkout), also readable from environment variables or from an optional config file, `candig-migrate.toml`. A config file that holds a token must be readable only by its owner.
- **Working folder:** `--workdir`. Every command reads its inputs from it and writes its outputs to it. The folder is the record of the migration.
- **Order checks:** each command checks the previous step's outputs exist and succeeded. For example, `signoff` needs `transform`'s report, `upgrade` needs a signed-off report, and `ingest` needs a successful `upgrade`.
- **Logging:** each command writes a log file to the working folder, such as `export_log.txt`.
- **Pinned dependencies:** the download client and the clinical_ETL v4 release, so every site uses the same versions.

**Subcommands:**

| Command     | Step | Reads                                                                                                            | Writes                                                                                   | Contacts the stack? |
| ----------- | ---- | ---------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------- | ------------------- |
| `export`    | 1    | Site URL and token                                                                                               | `programs.txt`, `baseline_counts.txt`, `clinical_data/`, `program_metadata_template.csv` | Read-only           |
| `transform` | 2    | `clinical_data/`, `baseline_counts.txt`, `programs.txt`, optional program metadata file                          | `clinical_data_map.json`, `migration_report.html` or `.md` (format to be decided), `migration_report.json` | No |
| `signoff`   | 2    | `migration_report.json`                                                                                          | Sign-off name and date in `migration_report.json`                                        | No                  |
| `upgrade`   | 3    | Signed-off `migration_report.json`, the CanDIGv2 checkout, the Step 1 backup                                     | `upgrade_log.txt`                                                                        | Yes: drops and recreates katsu's database |
| `ingest`    | 4    | `clinical_data_map.json`, signed-off `migration_report.json`, CanDIGv2 checkout                                  | `ingest_log.json`                                                                        | Adds data only      |
| `status`    | Any  | The working folder                                                                                               | Nothing; prints which steps are done and their result                                    | No                  |

**`export`**

1. Gets the site's programs from `GET $CANDIG_INGEST_PUBLIC_URL/program`, and stops if the list is empty.
2. Writes the list to `programs.txt`.
3. For each program, sends a dry-run clinical download request (`summary_only`) and saves the per-table counts to `baseline_counts.txt`: tab-separated `program_id`, `table`, `count`, one line per program and table.
4. For each program with donors, sends the full clinical download request. Writes the records with the download client's `write_clinical_csvs` into a fresh `clinical_data/`.
5. Counts the rows of each CSV per program and compares them with the baseline. Exits with an error on any mismatch, or on rows from a program not in `programs.txt`.
6. Lists programs that have no clinical data.
7. Writes `program_metadata_template.csv`: the v4 program columns, with one row per program and only `program_id` filled in. An existing file is left as it is.

Clinical requests are `POST /federation/v1/fanout` with katsu's `v3/download/clinical_data/` path, built with the download client's `build_clinical_request_payload`, and the header `Federation: false` so that only this site's katsu answers. It stops if federation returns a multi-site response, if katsu does not return the 12 v3 tables, or if a record belongs to a program other than the one requested. It never sends a request without a program filter.

**`transform`**

1. Checks that the installed clinical_ETL is the v4 release.
2. Removes any earlier `migration_report.json`, which clears any earlier sign-off: a changed output has to be reviewed and signed off again.
3. Adds the program metadata file to the input as the program sheet, if one is given.
4. Runs `CSVConvert` with the migration manifest from item 2.
5. Exits with an error if clinical_ETL fails to produce output. Validation errors do not stop it: they go in the report.
6. Writes the migration report (below).

Programs with no donors are left out, including any program metadata row for them. They are usually leftovers in Vault, and ingest would not create them anyway.

`transform` succeeds when it has written the output and the report, even if some programs fail the go or no-go rules. Those programs are marked as failing in the report, and `signoff` is refused until they pass.

The migration report:

1. Counts donors and records per table and program in the export and in the output, and compares them with the baseline.
2. For each field removed in v4, lists every non-empty value that is lost, by donor and field.
3. For each field transformed by a mapping function, counts the values changed and shows a sample of before and after values.
4. Lists the conflicts the mapping functions report, such as specimens whose sample registrations disagree.
5. Collects clinical_ETL's validation errors and warnings from `clinical_data_map.json`, by donor and field.
6. Checks every `program_id`, `submitter_donor_id` and `submitter_sample_id` in the export is in the output unchanged.
7. Checks program metadata: which programs have it, any rows for programs not in `programs.txt` (fail), and any rows for programs with no donors (warning: the metadata is not ingested).
8. Gives each program a pass, warning or fail status using the go or no-go rules in Step 2, and puts a one-page summary at the top.

**`signoff`**

Records who signed off and when in `migration_report.json`. It is refused while any program fails.

**`ingest`**

1. Refuses to run unless the report was signed off.
2. Optionally filters `clinical_data_map.json` down to the programs given with `--programs`, both donors and program records.
3. Submits it with `POST $CANDIG_INGEST_PUBLIC_URL/ingest` and saves the `queue_id`.
4. If the submission is rejected before ingest, writes the failing programs and their errors to the log and stops.
5. Otherwise polls `GET $CANDIG_INGEST_PUBLIC_URL/status/{queue_id}` until the job finishes.
6. Writes each program's status and errors to `ingest_log.json`, and prints a short summary with the programs that need to be re-submitted.
7. Once every program has succeeded, runs `make test-integration-prod ARGS='-k TestKatsu'` in the CanDIGv2 checkout, and fails if the tests fail.

It only adds data. It does not delete failed programs: that stays a manual step (see Step 4), so nothing is removed without a person deciding to.

### 2. v3-to-v4 manifest, mapping template and mapping functions

Tells clinical_ETL how to turn the v3 CSV export into v4 records. This holds the real migration logic. `candig-migrate transform` uses it, but it lives in clinical_ETL so it is versioned with the v4 schema.

- **Manifest:** points at the v4 schema with the `MoHSchemaV4` schema class, and names the CSV files the download client writes as the input sheets.
- **Mapping template:** based on clinical_ETL's `moh_v4_template.csv`, with each v4 field mapped from its v3 column. The program lines for `metadata`, `created` and `updated` are removed.
- **Mapping functions:** a Python module for the fields that cannot be copied directly. The changes below come from katsu's v4 migrations (`0003` to `0011`).

| Change                            | v3 fields                                                                                                                                                                      | v4 fields                                                                                                           | Migration rule                                                                                                                                          |
| --------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Missing-value flags reshaped      | 20 `*_not_available` flags on biomarker, comorbidity, exposure, radiation, surgery and systemic therapy (for example `ca125_not_available`, `pack_years_smoked_not_available`) | Matching `*_missing_reason` fields                                                                                  | v4 replaces the boolean flags with string fields that take enum values, so a mapping function converts them. In the export the flags are the strings `True` and `False`. If the flag is `True` and the value is empty, set `*_missing_reason` to `Not available`. Report any record where the flag is `True` but a value is present. |
| Fields moved to a different table | `specimen_tissue_source`, `specimen_type`, `tumour_normal_designation` on sample registration                                                                                  | The same fields on specimen                                                                                         | Copy the value up to the parent specimen. If a specimen's sample registrations disagree, report a conflict for review.                                  |
| Donor follow-up reshaped          | `lost_to_followup_after_clinical_event_identifier`, `date_alive_after_lost_to_followup`                                                                                        | `lost_to_follow_up` (`Yes`, `No`, `Not available`)                                                                  | To be decided: for example, `Yes` when the v3 identifier is set. The two v3 values themselves are lost.                                                 |
| Surgery margins reshaped          | `margin_types_involved`, `margin_types_not_involved`, `margin_types_not_assessed`                                                                                              | `margins_status` (`Margins clear`, `Margin(s) involved`, `Not applicable`, `Not available`, `Currently incomplete`) | To be decided with clinical input: for example, `Margin(s) involved` when any margin type is involved. The margin type detail is lost.                  |
| Type or format changes            | `ca125`, `cea`, `psa_level`; surgery `greatest_dimension_tumour`, `tumour_length`, `tumour_width`                                                                              | Same names                                                                                                          | Check the v4 type of each field, and convert or report values that no longer fit.                                                                       |
| New with no v3 source             | `date_of_death_is_estimated`, `treatment_setting`, `ca19_9`, the `*_date_missing_reason` fields, the radiopharmaceutical therapy table                                         | Same names                                                                                                          | Left empty. Listed in the report.                                                                                                                       |
| Program fields                    | none                                                                                                                                                                           | `program_name`, `program_description` and the other program fields                                                  | Taken from the optional program metadata file.                                                                                                          |

**How values look in the export.** Checked against an export from a v3 development server. The mapping must read these formats:

- **Dates are date intervals, and are copied as they are.** Katsu v3 stores dates as intervals from the date of diagnosis, not as calendar dates, so the export has no calendar dates. Each date cell holds a JSON object such as `{"day_interval": 62, "month_interval": 2}`. Some cells have only `day_interval`, depending on the donor's `date_resolution`. v4 also expects date intervals for these fields, so they are copied without converting them to dates and back. The 12 date fields are donor `date_of_birth`, `date_of_death` and `date_alive_after_lost_to_followup`; primary diagnosis `date_of_diagnosis`; specimen `specimen_collection_date`; treatment `treatment_start_date` and `treatment_end_date`; systemic therapy `start_date` and `end_date`; follow-up `date_of_followup` and `date_of_relapse`; biomarker `test_date`.
- **Missing-value flags are the strings `True` and `False`.** See the first row of the table above.
- **Multi-value fields are JSON arrays,** such as `["Surgery", "Systemic therapy"]`. clinical_ETL's `pipe_delim` function cannot parse them, so a new helper in clinical_ETL will parse these cells for the mapping. The fields are treatment `treatment_type`, biomarker `hpv_strain`, exposure `tobacco_type`, follow-up `method_of_progression_status`, and surgery `margin_types_involved`, `margin_types_not_involved` and `margin_types_not_assessed`.

The development server's data is synthetic and partly random, for example a surgery listing both `Not applicable` and a named margin in `margin_types_involved`. Real data should not look like this, but the mapping should still handle it without crashing.

v4 also tightens some validation, such as stricter regexes on coded fields. v3 values that no longer pass appear as validation errors in the report and are fixed in the CSVs.

### 3. Upgrade command (`candig-migrate upgrade`)

Upgrades the stack to the v4 release with an empty katsu database, keeping every other database. It is a `candig-migrate` command rather than a script in CanDIGv2, so it shares the config file, the sign-off and order checks, and the per-command log with the other steps, and `status` shows its result. It must run on the server with Docker. It runs CanDIGv2's own commands in the CanDIGv2 checkout, and reads `KATSU_DB` and the other settings with CanDIGv2's `settings.py`. It finds the Postgres, Redis and katsu containers by their CanDIGv2 compose labels. Its two confirmations keep the one destructive step a deliberate action.

- **Inputs:** `--candigv2-repo`, the CanDIGv2 checkout at the new release, with its `.env`; the Step 1 backup; `--workdir`, for `migration_report.json`; `--url` and `--token`, a site admin token, for the katsu check and the integration tests.
- **Outputs:** an upgraded stack with an empty v4 katsu; `upgrade_log.txt` in the working folder.
- **What it does:** the seven steps listed in Step 3. In short:
  1. Pre-flight checks: the stack is running, the Step 1 `clinical` backup is a valid dump, and the report was signed off.
  2. Confirmation that clinical data has not changed since Step 1, then typing the database name.
  3. `dropdb --force $KATSU_DB` inside the Postgres container, before the rebuild.
  4. Clearing Redis database 1.
  5. `make rebuild-keep-data`.
  6. Checking katsu responds, every migration is applied, and it holds zero programs and donors.
  7. `make test-integration-prod` with `TestKatsu` deselected, and stopping with the test output if anything fails.
- **Safety:** it only touches the database named in `KATSU_DB`, asks twice before dropping it, and stops at the first failure.
- **Reuses:** the drop-and-recreate pattern in `lib/postgres/restore_db.sh`. Katsu's own `create_db.sh` recreates the database and runs migrations on startup.

## Open questions

These need answers from the CanDIG team before the runbook is final.

- [ ] **Name and home of the CLI.** What is the `candig-migrate` repository called, and is it published to PyPI or installed from GitHub?
- [ ] **Release branches for clinical_ETL and ingest.** Program metadata needs clinical_ETL `v4-program-donor-multiroot`, which reads a program sheet, and candig-ingest `v4-clinical-etl`, which ingests the `programs` records. The `v4-data-model` branches of both repos ignore program metadata. Confirm these are the branches being released, and that they validate against the same schema as the katsu release.
- [ ] **Migration mapping template.** The v4 template maps the program's `metadata`, `created` and `updated` fields from the program sheet. Remove these from the migration template: ingest calculates `metadata` and katsu sets the timestamps.
- [ ] **Fixes missing from katsu `features/model_4`.** It lacks 14 commits that katsu `develop` has, including #332 (sample-registration detail from `/authorized/query/`) and the #326 and #328 typo and synthetic-data fixes. These need merging in before the release.
- [ ] **Mapping rules that need a decision.** Tooling to build, item 2, lists the field changes from katsu's migrations. Two rules need clinical input: how to set `lost_to_follow_up` from the v3 donor fields, and how to set `margins_status` from the v3 margin types. The v4 types of `ca125`, `cea`, `psa_level` and the surgery tumour dimensions also need checking.
- [ ] **Download client on v4.** Step 5 re-runs the dry run on the v4 stack. Does the current client handle v4, including the new radiopharmaceutical therapy table, or is a new client release needed?
- [ ] **Mixed versions across federation.** Sites will upgrade at different times. What happens when a v4 site's federation queries a v3 peer, or the reverse?
- [ ] **Owners for the tooling.** Who builds each of the three pieces in Tooling to build?

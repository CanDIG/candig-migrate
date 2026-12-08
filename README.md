# candig-migrate

`candig-migrate` is a one-off command-line tool that moves a CanDIG site's clinical data from the MoH clinical data model v3 to v4. Sites run it around the upgrade to the CanDIG stable release that introduces v4.

The full process, including the steps that are not in this tool, is in the [migration runbook](docs/v3_to_v4_migration_runbook.md). Read it before you start.

> **Status: in development.** `export` and `status` work. `upgrade` is written but has not yet been run against a real stack. `signoff` and `ingest` are being built. `transform`, which also writes the migration report, waits on the clinical_ETL v4 release. Do not use this tool on a production site yet.

## How the migration works

Clinical data is exported from the v3 stack, transformed to v4 outside the stack, and re-ingested into an empty katsu database after the upgrade. Only katsu's clinical database changes. Everything else is kept.

| Step                       | Stack    | Command                                       | Changes the stack?       |
| -------------------------- | -------- | --------------------------------------------- | ------------------------ |
| 1. Back up and export      | v3       | `make` backups in CanDIGv2, then `export`     | No                       |
| 2. Transform and report    | v3       | `transform`, `signoff`                        | No                       |
| 3. Upgrade                 | v3 to v4 | `upgrade`                                     | Yes: katsu database only |
| 4. Ingest                  | v4       | `ingest`                                      | Adds data only           |
| 5. Verify                  | v4       | Manual checks in the runbook                  | No                       |

Each command checks that the step before it succeeded, and refuses to run otherwise. `ingest` also refuses unless the migration report has been signed off.

## Install

Install on the server that runs your site's CanDIGv2 stack, and run every step there from one working folder. Step 3 has to run there, and keeping all steps on one machine keeps the record of the migration in one place. You need [uv](https://docs.astral.sh/uv/getting-started/installation/). uv downloads Python 3.10 or later if the machine does not have it.

Install `candig-migrate` as a tool. uv gives it its own environment, separate from any other Python on the machine, and puts the `candig-migrate` command on your `PATH`:

```bash
uv tool install git+https://github.com/CanDIG/candig-migrate.git
candig-migrate --version
```

If `candig-migrate` is not found, run `uv tool update-shell` and open a new terminal.

To install a specific release, so that every step of the migration uses the same version, add the tag:

```bash
uv tool install git+https://github.com/CanDIG/candig-migrate.git@<tag>
```

To manage the installation:

```bash
uv tool list                                   # installed tools and their versions
uv tool upgrade candigv2-migration             # upgrade to the latest version
uv tool install --force git+https://github.com/CanDIG/candig-migrate.git@<tag>   # switch to another release
uv tool uninstall candigv2-migration           # remove it after the migration
```

The installed package is called `candigv2-migration`, and the command it installs is `candig-migrate`. Use the package name with `uv tool upgrade` and `uv tool uninstall`.

Only upgrade `candig-migrate` between migrations, not partway through one: every step should run with the same version.

## Use

Put your settings in a config file once, so you don't have to give them to every command. In the folder you'll run `candig-migrate` from, create `candig-migrate.toml`:

```toml
url = "https://candig.example.org"   # the site's CanDIG URL
workdir = "migration/"               # relative to this file's folder
candigv2-repo = "/opt/CanDIGv2"      # the CanDIGv2 checkout, for upgrade and ingest
token = "<site admin token>"         # optional; see below
```

[candig-migrate.example.toml](candig-migrate.example.toml) is a template to copy. Then run each step:

```bash
candig-migrate export       # Step 1
candig-migrate transform    # Step 2: also writes the migration report
candig-migrate signoff --by "<name>"
candig-migrate upgrade      # Step 3: destructive
candig-migrate ingest       # Step 4
candig-migrate status       # any time: which steps are done
```

Run `candig-migrate <command> --help` for each command's options.

### Settings

Each setting can come from a command-line option, an environment variable or the config file. When it is set in more than one place, the option wins, then the environment variable, then the config file.

| Option            | Environment variable           | Config file key | Used by                            |
| ----------------- | ------------------------------ | --------------- | ---------------------------------- |
| `--url`           | `CANDIG_MIGRATE_URL`           | `url`           | `export`, `upgrade`, `ingest`      |
| `--token`         | `CANDIG_MIGRATE_TOKEN`         | `token`         | `export`, `upgrade`, `ingest`      |
| `--workdir`       | `CANDIG_MIGRATE_WORKDIR`       | `workdir`       | every command                      |
| `--candigv2-repo` | `CANDIG_MIGRATE_CANDIGV2_REPO` | `candigv2-repo` | `upgrade`, `ingest`                |

The token must belong to a site admin: other accounts export only the programs they can read, with no warning that the export is partial. Avoid `--token`, which leaves the token in your shell history.

**Which config file is used.** `candig-migrate` reads `candig-migrate.toml` from the current folder if there is one. To use a file somewhere else, pass `--config <file>` or set `CANDIG_MIGRATE_CONFIG`. A file named this way must exist. A relative `workdir` or `candigv2-repo` in the file is taken relative to the file's own folder, so the commands work from anywhere.

**Keeping the token safe.** If the config file holds a token, only you may be able to read it: run `chmod 600 candig-migrate.toml`. `candig-migrate` refuses to use a token from a file that other users can read. Do not put the config file inside the working folder, which is archived and may be copied to other machines. `candig-migrate.toml` is in `.gitignore`. Site admin tokens expire: when yours does, update the file or set `CANDIG_MIGRATE_TOKEN`, which overrides it.

### The working folder

Every command reads from and writes to the working folder. Keep it: it is the record of the migration, and it is archived with the backups at the end.

| File                            | Written by             |
| ------------------------------- | ---------------------- |
| `programs.txt`                  | `export`               |
| `baseline_counts.txt`           | `export`               |
| `clinical_data/`                | `export`               |
| `program_metadata_template.csv` | `export`               |
| `clinical_data_map.json`        | `transform`            |
| `migration_report.json`         | `transform`, `signoff` |
| `ingest_log.json`               | `ingest`               |
| `<command>_log.txt`             | each command           |

Each run of a command appends to its log file and ends with a `RESULT: succeeded` or `RESULT: failed` line. The order checks and `status` read that line.

## Development

The project uses [uv](https://docs.astral.sh/uv/).

```bash
uv sync                      # create .venv with the package and dev tools
uv run candig-migrate --help
uv run pytest
```

Code layout:

```
src/candig_migrate/
  cli.py          argument parsing and the run sequence for every command
  settings.py     --url, --token, --workdir: options, environment variables, config file
  workdir.py      working-folder file names, step results, order checks
  logs.py         per-command log files and RESULT lines
  errors.py       errors shown to the user without a traceback
  model.py        the 12 v3 clinical tables and the v4 program metadata columns
  commands/       one module per subcommand
tests/
```

A command module provides `run(settings, args, log)`. While a command is not ready, its module sets `NOT_AVAILABLE` to the message shown to users.

Work on branches cut from `develop`. All tests must pass before you open a pull request. The runbook is the spec: if a change alters what a site has to do, update the runbook in the same pull request.

## Licence

Apache 2.0. See [LICENSE](LICENSE).

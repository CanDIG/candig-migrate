"""`candig-migrate upgrade` (runbook Step 3). The only destructive command.

Runs on the server, against the CanDIGv2 checkout (`candigv2-repo`) at the new
release. Upgrades the stack to v4 with an empty katsu database, keeping every
other database:

1. Pre-flight checks: the report is signed off, the CanDIGv2 checkout and its
   settings (KATSU_DB, BACKUP_LOCATION) can be read, the stack is running, and
   the Step 1 backup of the katsu database is a complete pg_dump.
2. Confirmation that clinical data has not changed since Step 1, then typing
   the database name.
3. `dropdb --force $KATSU_DB` inside the Postgres container.
4. Clear Redis database 1 (katsu's cache).
5. `make rebuild-keep-data`.
6. Check katsu responds, every migration is applied, and it holds zero
   programs and donors.
7. `make test-integration-prod` with TestKatsu deselected.

Stops at the first failure. Only touches the database named in KATSU_DB.

Everything it runs on the host goes through `Host`, and every question through
`ask`, so tests can replace both.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Sequence

import httpx

from candig_migrate import workdir as wd
from candig_migrate.commands.export import make_client
from candig_migrate.errors import MigrationError
from candig_migrate.settings import Settings

# Compose labels CanDIGv2 puts on the containers this command uses.
POSTGRES_LABEL = "candigv2=postgres"
REDIS_LABEL = "candigv2=redis"
KATSU_LABEL = "candigv2=chord-metadata"

# Katsu's Django cache (CanDIGv2 lib/katsu/.../settings/prod.py).
KATSU_REDIS_DB = "1"

# The CanDIGv2 settings this command reads, with CanDIGv2's own settings.py.
STACK_SETTINGS = ("KATSU_DB", "BACKUP_LOCATION", "DEFAULT_ADMIN_USER", "TYK_KATSU_API_LISTEN_PATH")

# Tests that only read from the stack. TestKatsu expects katsu to hold
# programs and donors, which it does not until Step 4.
INTEGRATION_TEST_ARGS = '-k "not TestKatsu"'

# Katsu v4 tables that must be empty after the upgrade (Django default names).
KATSU_EMPTY_TABLES = ("mohpackets_program", "mohpackets_donor")

KATSU_WAIT_SECONDS = 900
KATSU_POLL_SECONDS = 10

# Warn if the backup is this much older than the export.
BACKUP_MAX_AGE_BEFORE_EXPORT = timedelta(days=1)

_DB_NAME = re.compile(r"^[A-Za-z0-9_]+$")


# ------------------------------------------------------------ host and prompts


class Host:
    """Runs commands on this machine. Tests replace `make_host`."""

    def __init__(self, log: logging.Logger) -> None:
        self.log = log

    def capture(self, args: Sequence[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess:
        """Run a command and return its output, without showing it."""
        try:
            return subprocess.run(
                list(args), cwd=cwd, capture_output=True, text=True, stdin=subprocess.DEVNULL
            )
        except FileNotFoundError:
            raise MigrationError(f"`{args[0]}` was not found. Run `upgrade` on the CanDIGv2 host.")

    def stream(
        self, args: Sequence[str], *, cwd: Path, env: dict[str, str] | None = None
    ) -> int:
        """Run a command, showing and logging its output as it goes.

        Its input stays connected to the terminal, so CanDIGv2's own prompts
        (such as `make`'s "I UNDERSTAND") can be answered.
        """
        try:
            process = subprocess.Popen(
                list(args),
                cwd=cwd,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
        except FileNotFoundError:
            raise MigrationError(f"`{args[0]}` was not found. Run `upgrade` on the CanDIGv2 host.")
        assert process.stdout is not None
        for line in process.stdout:
            self.log.info("  | %s", line.rstrip("\n"))
        return process.wait()


def make_host(log: logging.Logger) -> Host:
    return Host(log)


def ask(prompt: str) -> str:
    """Ask a question on the terminal. Tests replace this."""
    try:
        return input(prompt)
    except EOFError:
        return ""


sleep = time.sleep


# ------------------------------------------------------------ stack settings


@dataclass
class Stack:
    repo: Path
    katsu_db: str
    backup_file: Path
    admin_user: str
    katsu_path: str
    release: str


def read_stack(host: Host, repo: Path | None) -> Stack:
    """Read the CanDIGv2 settings this command needs from the checkout."""
    if repo is None:
        raise MigrationError(
            "No CanDIGv2 checkout given. Use --candigv2-repo, set CANDIG_MIGRATE_CANDIGV2_REPO, "
            "or set `candigv2-repo` in the config file."
        )
    for name in ("Makefile", ".env", "settings.py"):
        if not (repo / name).is_file():
            raise MigrationError(
                f"{repo} does not look like a CanDIGv2 checkout: it has no {name}."
            )

    script = (
        "import json, settings; "
        f"print(json.dumps({{k: settings.get_env_value(k) for k in {list(STACK_SETTINGS)!r}}}))"
    )
    result = host.capture(["python", "-c", script], cwd=repo)
    if result.returncode != 0:
        raise MigrationError(
            f"Could not read CanDIGv2's settings with its settings.py in {repo}. Run `upgrade` "
            "from the shell you use for CanDIGv2's make commands, with its Python environment "
            f"active.\n{(result.stderr or result.stdout).strip()[-1000:]}"
        )
    try:
        values = json.loads(result.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        raise MigrationError(f"Unexpected output from CanDIGv2's settings.py: {result.stdout[-500:]}")

    katsu_db = values.get("KATSU_DB") or ""
    if not katsu_db:
        raise MigrationError(f"KATSU_DB is not set in {repo / '.env'}.")
    if not _DB_NAME.match(katsu_db):
        raise MigrationError(f"KATSU_DB in {repo / '.env'} is not a plain database name: {katsu_db!r}.")
    backup_location = values.get("BACKUP_LOCATION")
    if not backup_location:
        raise MigrationError(f"BACKUP_LOCATION is not set in {repo / '.env'}.")

    described = host.capture(["git", "describe", "--tags", "--always", "--dirty"], cwd=repo)
    release = described.stdout.strip() if described.returncode == 0 else "unknown"

    return Stack(
        repo=repo,
        katsu_db=katsu_db,
        backup_file=repo / backup_location / f"{katsu_db}-backup.sql",
        admin_user=values.get("DEFAULT_ADMIN_USER") or "admin",
        katsu_path=(values.get("TYK_KATSU_API_LISTEN_PATH") or "katsu").strip("/"),
        release=release,
    )


# ------------------------------------------------------------ docker helpers


def find_container(host: Host, label: str, service: str) -> str:
    result = host.capture(["docker", "ps", "--filter", f"label={label}", "--format", "{{.Names}}"])
    if result.returncode != 0:
        raise MigrationError(f"Could not list Docker containers: {result.stderr.strip()}")
    names = [line for line in result.stdout.splitlines() if line.strip()]
    if not names:
        raise MigrationError(f"The {service} container is not running. Start the stack and re-run.")
    if len(names) > 1:
        raise MigrationError(f"More than one {service} container is running: {', '.join(names)}.")
    return names[0]


def psql(host: Host, postgres: str, stack: Stack, database: str, sql: str) -> str:
    result = host.capture(
        ["docker", "exec", postgres, "psql", "-U", stack.admin_user, "-d", database, "-tAc", sql]
    )
    if result.returncode != 0:
        raise MigrationError(f"psql failed in {postgres}: {result.stderr.strip()}")
    return result.stdout.strip()


def database_exists(host: Host, postgres: str, stack: Stack) -> bool:
    sql = f"SELECT 1 FROM pg_database WHERE datname = '{stack.katsu_db}'"
    return psql(host, postgres, stack, "postgres", sql) == "1"


# ------------------------------------------------------------ 1. pre-flight


def check_backup(stack: Stack, workdir: Path, log: logging.Logger) -> None:
    """The Step 1 backup of the katsu database exists and is a complete pg_dump."""
    path = stack.backup_file
    if not path.is_file() or path.stat().st_size == 0:
        raise MigrationError(
            f"No backup of the {stack.katsu_db} database at {path}. If you moved the Step 1 "
            "backup off the server, copy it back to that path: the runbook keeps a copy there "
            "for this check and for Rollback. Otherwise run `make backup-all-postgres` in CanDIGv2 "
            "(Step 1) and start again from Step 1."
        )
    with path.open("rb") as f:
        head = f.read(4096)
        f.seek(max(0, path.stat().st_size - 4096))
        tail = f.read()
    if b"PostgreSQL database dump" not in head:
        raise MigrationError(f"{path} is not a pg_dump file.")
    if b"PostgreSQL database dump complete" not in tail:
        raise MigrationError(f"{path} is incomplete: it does not end like a finished pg_dump.")

    taken = datetime.fromtimestamp(path.stat().st_mtime)
    log.info("Backup: %s (%s, taken %s)", path, _size(path.stat().st_size), f"{taken:%Y-%m-%d %H:%M}")
    exported = wd.last_result(workdir, "export").finished_at
    if exported:
        exported_at = datetime.strptime(exported, "%Y-%m-%d %H:%M:%S")
        if taken < exported_at - BACKUP_MAX_AGE_BEFORE_EXPORT:
            log.warning(
                "WARNING: the backup was taken %s, more than a day before the export (%s). "
                "Step 1 takes the backup just before the export. If data may have changed in "
                "between, take a new backup and export before continuing.",
                f"{taken:%Y-%m-%d %H:%M}",
                exported,
            )


def _size(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


# ------------------------------------------------------------ 2. confirmation


def confirm(stack: Stack, workdir: Path, signoff: dict, log: logging.Logger) -> None:
    exported = wd.last_result(workdir, "export").finished_at or "unknown"
    print(
        "\n"
        "This upgrade will:\n"
        f"  - DELETE the katsu database `{stack.katsu_db}` and all clinical data in it\n"
        f"  - clear katsu's cache (Redis database {KATSU_REDIS_DB})\n"
        f"  - rebuild the stack from {stack.repo} (release {stack.release}) with `make rebuild-keep-data`\n"
        "It keeps every other database, and Keycloak, Vault and Redis data.\n"
        "\n"
        f"Backup checked (Rollback restores from this): {stack.backup_file}\n"
        f"Export (Step 1) finished: {exported}\n"
        f"Report signed off by {signoff.get('by', '?')} on {signoff.get('date', '?')}\n",
        file=sys.stderr,
    )
    answer = ask(
        f"Has any clinical data been ingested, edited or deleted since the export ({exported})? "
        "Type `no` to continue: "
    )
    log.info("Asked whether clinical data changed since the export; answer: %r", answer.strip())
    if answer.strip().lower() != "no":
        raise MigrationError(
            "Stopped before deleting anything. If clinical data may have changed since Step 1, "
            "start again from Step 1."
        )
    answer = ask(f"Type the database name ({stack.katsu_db}) to delete it: ")
    log.info("Asked for the database name; answer: %r", answer.strip())
    if answer.strip() != stack.katsu_db:
        raise MigrationError("The name did not match. Stopped before deleting anything.")


# ------------------------------------------------------------ 3-5. destructive


def drop_database(host: Host, postgres: str, stack: Stack, log: logging.Logger) -> None:
    log.info("Dropping database %s in %s", stack.katsu_db, postgres)
    result = host.capture(
        ["docker", "exec", postgres, "dropdb", "-U", stack.admin_user, "--force", stack.katsu_db]
    )
    if result.returncode != 0:
        raise MigrationError(f"dropdb failed: {result.stderr.strip()}")
    if database_exists(host, postgres, stack):
        raise MigrationError(f"The {stack.katsu_db} database still exists after dropdb.")
    log.info("Dropped %s", stack.katsu_db)


def clear_katsu_cache(host: Host, redis: str, log: logging.Logger) -> None:
    log.info("Clearing katsu's cache (Redis database %s) in %s", KATSU_REDIS_DB, redis)
    command = (
        'redis-cli -a "$(cat "$REDIS_PASSWORD_FILE")" --no-auth-warning '
        f"-n {KATSU_REDIS_DB} FLUSHDB"
    )
    result = host.capture(["docker", "exec", redis, "sh", "-c", command])
    if result.returncode != 0 or result.stdout.strip() != "OK":
        raise MigrationError(
            f"Could not clear Redis database {KATSU_REDIS_DB}: "
            f"{(result.stderr or result.stdout).strip()}"
        )


def rebuild(host: Host, stack: Stack, log: logging.Logger) -> None:
    log.info("Running `make rebuild-keep-data` in %s. This takes a while.", stack.repo)
    code = host.stream(["make", "rebuild-keep-data"], cwd=stack.repo)
    if code != 0:
        raise MigrationError(
            f"`make rebuild-keep-data` failed (exit {code}). The katsu database has already been "
            "dropped: fix the problem and re-run `upgrade`, or follow Rollback in the runbook."
        )


# ------------------------------------------------------------ 6. check katsu


def check_katsu(host: Host, settings: Settings, stack: Stack, log: logging.Logger) -> None:
    url = f"/{stack.katsu_path}/v3/service-info"
    log.info("Waiting for katsu to respond at %s%s", settings.url, url)
    deadline = time.monotonic() + KATSU_WAIT_SECONDS
    last = ""
    with make_client(settings) as client:
        while True:
            try:
                response = client.get(url, timeout=30)
                if response.status_code == 200:
                    break
                last = f"HTTP {response.status_code}"
            except httpx.HTTPError as e:
                last = str(e) or type(e).__name__
            if time.monotonic() >= deadline:
                raise MigrationError(
                    f"Katsu did not respond within {KATSU_WAIT_SECONDS // 60} minutes "
                    f"(last: {last}). Check katsu's logs."
                )
            sleep(KATSU_POLL_SECONDS)
    log.info("Katsu responds")

    katsu = find_container(host, KATSU_LABEL, "katsu")
    check = (
        "export SECRET_KEY=$(cat .secret_key); "
        'if [ "$DEBUG_MODE" = 1 ]; then export DJANGO_SETTINGS_MODULE=config.settings.dev; '
        "else export DJANGO_SETTINGS_MODULE=config.settings.prod; fi; "
        "python manage.py migrate --check"
    )
    result = host.capture(["docker", "exec", katsu, "sh", "-c", check])
    if result.returncode != 0:
        raise MigrationError(
            f"Katsu has unapplied migrations:\n{(result.stdout + result.stderr).strip()[-2000:]}"
        )
    log.info("Every katsu migration is applied")

    postgres = find_container(host, POSTGRES_LABEL, "Postgres")
    sql = "SELECT " + ", ".join(f"(SELECT count(*) FROM {table})" for table in KATSU_EMPTY_TABLES)
    counts = psql(host, postgres, stack, stack.katsu_db, sql).split("|")
    found = {table: int(n) for table, n in zip(KATSU_EMPTY_TABLES, counts)}
    if any(found.values()):
        raise MigrationError(f"Katsu is not empty after the upgrade: {found}.")
    log.info("Katsu holds no programs or donors")


# ------------------------------------------------------------ 7. integration tests


def run_integration_tests(host: Host, settings: Settings, stack: Stack, log: logging.Logger) -> None:
    log.info("Running the production-safe integration tests (%s)", INTEGRATION_TEST_ARGS)
    # The token goes in the environment, not the command line, so it is not
    # visible in the process list.
    env = {**os.environ, "SITE_ADMIN_TOKEN": settings.token or ""}
    code = host.stream(
        ["make", "test-integration-prod", f"ARGS={INTEGRATION_TEST_ARGS}"], cwd=stack.repo, env=env
    )
    if code != 0:
        raise MigrationError(
            "The integration tests failed (see the output above and upgrade_log.txt). "
            "Fix the stack before Step 4, or follow Rollback in the runbook."
        )


# ------------------------------------------------------------ run


def run(settings: Settings, args: argparse.Namespace, log: logging.Logger) -> None:
    workdir = settings.workdir
    host = make_host(log)

    # 1. Pre-flight checks. Nothing is changed until all of these pass.
    signoff = wd.require_signoff(workdir)
    stack = read_stack(host, settings.candigv2_repo)
    log.info("CanDIGv2 checkout: %s (release %s); katsu database: %s", stack.repo, stack.release, stack.katsu_db)
    postgres = find_container(host, POSTGRES_LABEL, "Postgres")
    redis = find_container(host, REDIS_LABEL, "Redis")
    check_backup(stack, workdir, log)
    exists = database_exists(host, postgres, stack)

    # 2. Confirmation.
    confirm(stack, workdir, signoff, log)

    # 3-5. The destructive part.
    if exists:
        drop_database(host, postgres, stack, log)
    else:
        log.info("The %s database does not exist (dropped by an earlier run); nothing to drop", stack.katsu_db)
    clear_katsu_cache(host, redis, log)
    rebuild(host, stack, log)

    # 6-7. Checks on the upgraded stack.
    check_katsu(host, settings, stack, log)
    run_integration_tests(host, settings, stack, log)
    log.info("The stack is upgraded with an empty katsu database. Next: `candig-migrate ingest` (Step 4).")

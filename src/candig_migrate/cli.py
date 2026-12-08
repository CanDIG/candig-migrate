"""Command-line entry point: `candig-migrate <command> [options]`."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from types import ModuleType

from candig_migrate import __version__
from candig_migrate import workdir as wd
from candig_migrate.commands import export, ingest, signoff, status, transform, upgrade
from candig_migrate.errors import MigrationError
from candig_migrate.logs import command_log
from candig_migrate.settings import (
    CONFIG_FILENAME,
    ENV_CANDIGV2_REPO,
    ENV_CONFIG,
    ENV_TOKEN,
    ENV_URL,
    ENV_WORKDIR,
    resolve,
)

# Commands that record a result in the working folder. Those that contact the
# stack also need --url and --token.
STEP_COMMANDS: dict[str, tuple[ModuleType, bool]] = {
    "export": (export, True),
    "transform": (transform, False),
    "signoff": (signoff, False),
    "upgrade": (upgrade, True),
    "ingest": (ingest, True),
}


def _workdir_parent() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(
        "--workdir",
        help=f"working folder that holds the migration's inputs and outputs (env: {ENV_WORKDIR})",
    )
    parser.add_argument(
        "--config",
        metavar="FILE",
        help=f"TOML file with settings (env: {ENV_CONFIG}; "
        f"default: {CONFIG_FILENAME} in the current folder, if present)",
    )
    return parser


def _site_parent() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--url", help=f"the site's CanDIG URL (env: {ENV_URL})")
    parser.add_argument(
        "--token",
        help=f"a site admin token (env: {ENV_TOKEN}; the variable keeps it out of shell history)",
    )
    return parser


def _add_candigv2_repo(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--candigv2-repo",
        metavar="DIR",
        help=f"the site's CanDIGv2 checkout, at the new release (env: {ENV_CANDIGV2_REPO})",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="candig-migrate",
        description="Move a CanDIG site's clinical data from MoH model v3 to v4. "
        "See docs/v3_to_v4_migration_runbook.md for the full process.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<command>", required=True)

    workdir_opts = _workdir_parent()
    site_opts = _site_parent()

    sub.add_parser(
        "export",
        parents=[site_opts, workdir_opts],
        help="Step 1: export this site's clinical data and baseline counts (v3 stack)",
    )

    p = sub.add_parser(
        "transform",
        parents=[workdir_opts],
        help="Step 2: transform the export to v4 ingest JSON and write the migration report",
    )
    p.add_argument("--program-metadata", metavar="CSV", help="filled-in program metadata file")

    p = sub.add_parser("signoff", parents=[workdir_opts], help="Step 2: record sign-off of the report")
    p.add_argument("--by", required=True, metavar="NAME", help="name of the person signing off")

    p = sub.add_parser(
        "upgrade",
        parents=[site_opts, workdir_opts],
        help="Step 3: upgrade the stack to v4 with an empty katsu database (destructive; run on the server)",
    )
    _add_candigv2_repo(p)

    p = sub.add_parser(
        "ingest",
        parents=[site_opts, workdir_opts],
        help="Step 4: ingest the transformed data, then run katsu's integration tests (v4 stack)",
    )
    _add_candigv2_repo(p)
    p.add_argument(
        "--programs",
        nargs="+",
        metavar="PROGRAM_ID",
        help="re-submit only these programs",
    )

    sub.add_parser("status", parents=[workdir_opts], help="show which steps are done and their result")
    return parser


def _run_step(args: argparse.Namespace) -> None:
    module, needs_site = STEP_COMMANDS[args.command]
    settings = resolve(
        workdir=args.workdir,
        url=getattr(args, "url", None),
        token=getattr(args, "token", None),
        candigv2_repo=getattr(args, "candigv2_repo", None),
        config=args.config,
        needs_site=needs_site,
    )

    not_available = getattr(module, "NOT_AVAILABLE", None)
    if not_available:
        raise MigrationError(not_available)

    if args.command == "export":
        settings.workdir.mkdir(parents=True, exist_ok=True)
    elif not settings.workdir.is_dir():
        raise MigrationError(
            f"Working folder {settings.workdir} does not exist. Run `candig-migrate export` first."
        )
    wd.require_prerequisites(settings.workdir, args.command)

    capture = getattr(module, "CAPTURE_LOGGERS", ())
    with command_log(settings.workdir, args.command, capture=capture) as log:
        module.run(settings, args, log)


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "status":
            status.run(resolve(workdir=args.workdir, config=args.config))
        else:
            _run_step(args)
    except MigrationError as e:
        if not e.logged:
            print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

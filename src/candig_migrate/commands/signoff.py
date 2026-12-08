"""`candig-migrate signoff` (runbook Step 2).

Records who signed off the migration report (written by transform) and when, in migration_report.json. Refused while any program fails.
"""

from __future__ import annotations

import argparse
import logging

from candig_migrate.settings import Settings

NOT_AVAILABLE = "`signoff` is not implemented yet."


def run(settings: Settings, args: argparse.Namespace, log: logging.Logger) -> None:
    raise NotImplementedError

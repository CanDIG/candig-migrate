"""`candig-migrate ingest` (runbook Step 4).

Submits clinical_data_map.json in one POST /ingest (or only --programs), polls the queue and writes ingest_log.json. Refuses unless the report is signed off. Never deletes data.

Once every program has ingested successfully, runs CanDIGv2's
`make test-integration-prod ARGS='-k TestKatsu'` in the CanDIGv2 checkout
(`candigv2-repo`), with the token in the environment, as `upgrade` does for the
other tests (see upgrade.run_integration_tests). TestKatsu needs katsu to hold
programs and donors, so it cannot run at the end of `upgrade`.
"""

from __future__ import annotations

import argparse
import logging

from candig_migrate.settings import Settings

NOT_AVAILABLE = "`ingest` is not implemented yet."


def run(settings: Settings, args: argparse.Namespace, log: logging.Logger) -> None:
    raise NotImplementedError

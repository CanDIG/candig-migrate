"""`candig-migrate transform` (runbook Step 2).

Turns the v3 export into v4 ingest JSON and writes the migration report:

1. Checks the installed clinical_ETL is the v4 release.
2. Removes any earlier migration_report.json, which also clears any sign-off.
3. Adds the program metadata file, if given, as the program sheet.
4. Runs clinical_ETL's CSVConvert with the v3-to-v4 mapping, writing
   clinical_data_map.json. Fails if no output is produced.
5. Builds the migration report (migration_report.json and a readable report)
   from the baseline, the export and the output, with a pass, warning or fail
   status per program.

Failing programs do not make transform fail: they are shown in the report, and
`signoff` refuses while any program fails. Waiting on the clinical_ETL v4
release.
"""

from __future__ import annotations

import argparse
import logging

from candig_migrate.settings import Settings

NOT_AVAILABLE = (
    "`transform` is not available yet: it needs the clinical_ETL v4 release and its "
    "v3-to-v4 mapping, which have not been released. Your export in the working "
    "folder is kept; run `transform` once a candig-migrate release supports it."
)


def run(settings: Settings, args: argparse.Namespace, log: logging.Logger) -> None:
    raise NotImplementedError

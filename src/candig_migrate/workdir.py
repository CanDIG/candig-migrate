"""The working folder: fixed file names, step results and order checks.

Every command reads its inputs from and writes its outputs to one folder, which
is the record of the migration. A step's result is the last ``RESULT:`` line in
its log file (see ``logs.py``); its outputs must also still be present.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from candig_migrate.errors import MigrationError, OrderError

# From export
PROGRAMS = "programs.txt"
BASELINE_COUNTS = "baseline_counts.txt"
CLINICAL_DATA = "clinical_data"
PROGRAM_METADATA_TEMPLATE = "program_metadata_template.csv"
# From transform (signoff writes the sign-off into the report)
CLINICAL_DATA_MAP = "clinical_data_map.json"
MIGRATION_REPORT_JSON = "migration_report.json"
# From ingest
INGEST_LOG = "ingest_log.json"

# Commands that record a result, in the order they run.
STEPS = ("export", "transform", "signoff", "upgrade", "ingest")

OUTPUTS: dict[str, tuple[str, ...]] = {
    "export": (PROGRAMS, BASELINE_COUNTS, CLINICAL_DATA, PROGRAM_METADATA_TEMPLATE),
    "transform": (CLINICAL_DATA_MAP, MIGRATION_REPORT_JSON),
    "signoff": (MIGRATION_REPORT_JSON,),
    "upgrade": (),
    "ingest": (INGEST_LOG,),
}

# The steps that must have succeeded before each command may run. The sign-off
# itself is checked from migration_report.json, because re-running transform
# rewrites the report and so clears it (see require_signoff).
PREREQUISITES: dict[str, tuple[str, ...]] = {
    "export": (),
    "transform": ("export",),
    "signoff": ("export", "transform"),
    "upgrade": ("export", "transform"),
    "ingest": ("export", "transform", "upgrade"),
}

SUCCEEDED = "succeeded"
FAILED = "failed"

_RESULT_LINE = re.compile(
    r"^(?P<time>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \w+ RESULT: (?P<outcome>succeeded|failed)$"
)


def log_path(workdir: Path, command: str) -> Path:
    return workdir / f"{command}_log.txt"


@dataclass
class StepResult:
    step: str
    outcome: str | None = None  # SUCCEEDED, FAILED, or None if never run
    finished_at: str | None = None
    missing_outputs: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.outcome == SUCCEEDED and not self.missing_outputs


def last_result(workdir: Path, step: str) -> StepResult:
    """Read a step's most recent result from its log file."""
    result = StepResult(step)
    log = log_path(workdir, step)
    if not log.is_file():
        return result
    with log.open(encoding="utf-8") as f:
        for line in f:
            match = _RESULT_LINE.match(line.rstrip("\n"))
            if match:
                result.outcome = match["outcome"]
                result.finished_at = match["time"]
    if result.outcome == SUCCEEDED:
        result.missing_outputs = [name for name in OUTPUTS[step] if not (workdir / name).exists()]
    return result


def require_prerequisites(workdir: Path, command: str) -> None:
    """Refuse to run ``command`` unless every step it depends on succeeded."""
    for step in PREREQUISITES.get(command, ()):
        result = last_result(workdir, step)
        if result.outcome is None:
            raise OrderError(f"`{step}` has not been run in {workdir}. Run `candig-migrate {step}` first.")
        if result.outcome == FAILED:
            raise OrderError(
                f"The last `{step}` in {workdir} failed. See {log_path(workdir, step).name} "
                f"and re-run `candig-migrate {step}` first."
            )
        if result.missing_outputs:
            raise OrderError(
                f"`{step}` succeeded, but its outputs are missing from {workdir}: "
                f"{', '.join(result.missing_outputs)}. Re-run `candig-migrate {step}`."
            )


def read_programs(workdir: Path) -> list[str]:
    """Program IDs from programs.txt, one per line."""
    text = (workdir / PROGRAMS).read_text(encoding="utf-8")
    return [line.strip() for line in text.splitlines() if line.strip()]


# baseline_counts.txt is tab-separated, with a header line:
#   program_id<TAB>table<TAB>count
BASELINE_HEADER = ("program_id", "table", "count")


def read_baseline(workdir: Path) -> dict[str, dict[str, int]]:
    """Baseline record counts from baseline_counts.txt: {program_id: {table: count}}."""
    counts: dict[str, dict[str, int]] = {}
    lines = (workdir / BASELINE_COUNTS).read_text(encoding="utf-8").splitlines()
    if not lines or tuple(lines[0].split("\t")) != BASELINE_HEADER:
        raise MigrationError(f"{BASELINE_COUNTS} in {workdir} has an unexpected format. Re-run `export`.")
    for line in lines[1:]:
        if not line.strip():
            continue
        program_id, table, count = line.split("\t")
        counts.setdefault(program_id, {})[table] = int(count)
    return counts


def read_report(workdir: Path) -> dict:
    path = workdir / MIGRATION_REPORT_JSON
    try:
        with path.open(encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        raise OrderError(f"No {MIGRATION_REPORT_JSON} in {workdir}. Run `candig-migrate transform` first.")
    except json.JSONDecodeError as e:
        raise MigrationError(f"{path} is not valid JSON ({e}). Re-run `candig-migrate transform`.")


def read_signoff(workdir: Path) -> dict | None:
    """The sign-off recorded in migration_report.json, or None."""
    if not (workdir / MIGRATION_REPORT_JSON).is_file():
        return None
    signoff = read_report(workdir).get("signoff")
    return signoff or None


def require_signoff(workdir: Path) -> dict:
    signoff = read_signoff(workdir)
    if signoff is None:
        raise OrderError(
            f"The migration report in {workdir} has not been signed off. "
            "Review it, then run `candig-migrate signoff`."
        )
    return signoff

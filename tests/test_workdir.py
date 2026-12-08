import json

import pytest

from candig_migrate import workdir as wd
from candig_migrate.errors import MigrationError, OrderError
from candig_migrate.logs import command_log


def make_export_outputs(folder):
    for name in (wd.PROGRAMS, wd.BASELINE_COUNTS, wd.PROGRAM_METADATA_TEMPLATE):
        (folder / name).write_text("")
    (folder / wd.CLINICAL_DATA).mkdir()


def record(folder, step, ok=True):
    try:
        with command_log(folder, step):
            if not ok:
                raise MigrationError("boom")
    except MigrationError:
        pass


def test_never_run(tmp_path):
    result = wd.last_result(tmp_path, "export")
    assert result.outcome is None and not result.ok


def test_success_recorded(tmp_path):
    make_export_outputs(tmp_path)
    record(tmp_path, "export")
    result = wd.last_result(tmp_path, "export")
    assert result.outcome == wd.SUCCEEDED and result.ok and result.finished_at


def test_last_run_wins(tmp_path):
    make_export_outputs(tmp_path)
    record(tmp_path, "export")
    record(tmp_path, "export", ok=False)
    assert wd.last_result(tmp_path, "export").outcome == wd.FAILED
    record(tmp_path, "export")
    assert wd.last_result(tmp_path, "export").ok


def test_missing_outputs(tmp_path):
    record(tmp_path, "export")
    result = wd.last_result(tmp_path, "export")
    assert not result.ok
    assert wd.PROGRAMS in result.missing_outputs


def test_require_prerequisites(tmp_path):
    wd.require_prerequisites(tmp_path, "export")
    with pytest.raises(OrderError, match="has not been run"):
        wd.require_prerequisites(tmp_path, "transform")

    make_export_outputs(tmp_path)
    record(tmp_path, "export", ok=False)
    with pytest.raises(OrderError, match="failed"):
        wd.require_prerequisites(tmp_path, "transform")

    record(tmp_path, "export")
    wd.require_prerequisites(tmp_path, "transform")
    with pytest.raises(OrderError, match="transform"):
        wd.require_prerequisites(tmp_path, "signoff")


def test_signoff(tmp_path):
    assert wd.read_signoff(tmp_path) is None
    with pytest.raises(OrderError):
        wd.require_signoff(tmp_path)

    report = tmp_path / wd.MIGRATION_REPORT_JSON
    report.write_text(json.dumps({"signoff": None}))
    assert wd.read_signoff(tmp_path) is None

    report.write_text(json.dumps({"signoff": {"by": "A Person", "date": "2026-12-04"}}))
    assert wd.require_signoff(tmp_path)["by"] == "A Person"


def test_unexpected_error_recorded_as_failure(tmp_path):
    with pytest.raises(ValueError):
        with command_log(tmp_path, "export"):
            raise ValueError("bug")
    assert wd.last_result(tmp_path, "export").outcome == wd.FAILED
    assert "Traceback" in wd.log_path(tmp_path, "export").read_text()

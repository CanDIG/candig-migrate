import json

import pytest

from candig_migrate import __version__
from candig_migrate import workdir as wd
from candig_migrate.cli import main
from candig_migrate.settings import ENV_TOKEN, ENV_URL, ENV_WORKDIR


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in (ENV_URL, ENV_TOKEN, ENV_WORKDIR):
        monkeypatch.delenv(name, raising=False)


def test_version(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_command_required():
    with pytest.raises(SystemExit) as exc:
        main([])
    assert exc.value.code == 2


def test_status_empty_folder(tmp_path, capsys):
    assert main(["status", "--workdir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    for step in wd.STEPS:
        assert step in out
    assert "not run" in out
    assert "not signed off" in out
    assert list(tmp_path.iterdir()) == []  # status writes nothing


def test_status_shows_signoff(tmp_path, capsys):
    (tmp_path / wd.MIGRATION_REPORT_JSON).write_text(
        json.dumps({"signoff": {"by": "A Person", "date": "2026-12-04"}})
    )
    assert main(["status", "--workdir", str(tmp_path)]) == 0
    assert "signed off by A Person on 2026-12-04" in capsys.readouterr().out


def test_status_missing_folder(tmp_path, capsys):
    assert main(["status", "--workdir", str(tmp_path / "nope")]) == 1
    assert "does not exist" in capsys.readouterr().err


def test_workdir_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv(ENV_WORKDIR, str(tmp_path))
    assert main(["status"]) == 0


def test_export_needs_url_and_token(tmp_path, capsys):
    assert main(["export", "--workdir", str(tmp_path)]) == 1
    assert ENV_URL in capsys.readouterr().err


def test_transform_not_available(tmp_path, capsys):
    assert main(["transform", "--workdir", str(tmp_path)]) == 1
    assert "clinical_ETL v4" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []  # no log: it did not run


def test_signoff_needs_name(tmp_path):
    with pytest.raises(SystemExit) as exc:
        main(["signoff", "--workdir", str(tmp_path)])
    assert exc.value.code == 2

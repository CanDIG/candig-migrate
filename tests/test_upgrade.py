import json
import subprocess

import httpx
import pytest

from candig_migrate import workdir as wd
from candig_migrate.cli import main
from candig_migrate.commands import upgrade
from test_workdir import make_export_outputs, record

URL = "https://candig.example.org"
TOKEN = "secret-token"

COMPLETE_DUMP = (
    "--\n-- PostgreSQL database dump\n--\nCREATE TABLE x ();\n"
    "--\n-- PostgreSQL database dump complete\n--\n"
)


class FakeHost:
    """Stands in for docker, make and CanDIGv2's settings.py."""

    def __init__(self):
        self.calls = []
        self.envs = {}
        self.db_exists = True
        self.katsu_rows = "0|0"
        self.migrate_code = 0
        self.rebuild_code = 0
        self.tests_code = 0
        self.containers = {
            upgrade.POSTGRES_LABEL: ["candigv2_postgres-db_1"],
            upgrade.REDIS_LABEL: ["candigv2_redis_1"],
            upgrade.KATSU_LABEL: ["candigv2_katsu_1"],
        }

    def capture(self, args, *, cwd=None):
        args = list(args)
        self.calls.append(args)

        def done(out="", code=0, err=""):
            return subprocess.CompletedProcess(args, code, out, err)

        if args[:2] == ["python", "-c"]:
            return done(
                json.dumps(
                    {
                        "KATSU_DB": "clinical",
                        "BACKUP_LOCATION": "tmp/backups",
                        "DEFAULT_ADMIN_USER": "admin",
                        "TYK_KATSU_API_LISTEN_PATH": "katsu",
                    }
                )
            )
        if args[0] == "git":
            return done("v4.0.0\n")
        if args[:2] == ["docker", "ps"]:
            label = args[3].removeprefix("label=")
            return done("\n".join(self.containers.get(label, [])))
        if "psql" in args:
            sql = args[-1]
            if "pg_database" in sql:
                return done("1\n" if self.db_exists else "\n")
            return done(self.katsu_rows + "\n")
        if "dropdb" in args:
            self.db_exists = False
            return done()
        if any("FLUSHDB" in a for a in args):
            return done("OK\n")
        if any("migrate --check" in a for a in args):
            return done(code=self.migrate_code)
        raise AssertionError(f"unexpected command {args}")

    def stream(self, args, *, cwd, env=None):
        args = list(args)
        self.calls.append(args)
        self.envs[args[1]] = env
        if args[1] == "rebuild-keep-data":
            return self.rebuild_code
        if args[1] == "test-integration-prod":
            return self.tests_code
        raise AssertionError(f"unexpected command {args}")

    def ran(self, word):
        return any(word in " ".join(call) for call in self.calls)

    def index(self, word):
        return next(i for i, call in enumerate(self.calls) if word in " ".join(call))


@pytest.fixture
def site(tmp_path, monkeypatch):
    """A working folder ready for upgrade, a CanDIGv2 checkout and a fake host."""
    folder = tmp_path / "migration"
    folder.mkdir()
    make_export_outputs(folder)
    record(folder, "export")
    (folder / wd.CLINICAL_DATA_MAP).write_text("{}")
    (folder / wd.MIGRATION_REPORT_JSON).write_text(
        json.dumps({"signoff": {"by": "Ada", "date": "2026-12-07"}})
    )
    record(folder, "transform")

    repo = tmp_path / "CanDIGv2"
    (repo / "tmp" / "backups").mkdir(parents=True)
    for name in ("Makefile", ".env", "settings.py"):
        (repo / name).write_text("")
    (repo / "tmp" / "backups" / "clinical-backup.sql").write_text(COMPLETE_DUMP)

    host = FakeHost()
    answers = ["no", "clinical"]
    katsu_status = {"code": 200}

    monkeypatch.setattr(upgrade, "make_host", lambda log: host)
    monkeypatch.setattr(upgrade, "ask", lambda prompt: answers.pop(0) if answers else "")
    monkeypatch.setattr(upgrade, "sleep", lambda seconds: None)
    monkeypatch.setattr(
        upgrade,
        "make_client",
        lambda settings: httpx.Client(
            base_url=settings.url,
            transport=httpx.MockTransport(lambda request: httpx.Response(katsu_status["code"])),
        ),
    )

    class Site:
        pass

    s = Site()
    s.folder, s.repo, s.host, s.answers, s.katsu_status = folder, repo, host, answers, katsu_status
    s.run = lambda: main(
        [
            "upgrade",
            "--url", URL,
            "--token", TOKEN,
            "--workdir", str(folder),
            "--candigv2-repo", str(repo),
        ]
    )
    return s


def test_upgrade_success(site):
    assert site.run() == 0
    host = site.host
    assert host.index("dropdb") < host.index("FLUSHDB") < host.index("rebuild-keep-data")
    assert host.index("rebuild-keep-data") < host.index("migrate --check")
    assert host.index("migrate --check") < host.index("test-integration-prod")
    dropdb = next(call for call in host.calls if "dropdb" in call)
    assert dropdb[-2:] == ["--force", "clinical"]

    # The token reaches the tests through the environment, never the command line.
    assert host.envs["test-integration-prod"]["SITE_ADMIN_TOKEN"] == TOKEN
    assert not any(TOKEN in " ".join(call) for call in host.calls)
    assert 'ARGS=-k "not TestKatsu"' in host.calls[host.index("test-integration-prod")]

    assert wd.last_result(site.folder, "upgrade").ok
    assert TOKEN not in wd.log_path(site.folder, "upgrade").read_text()


def test_not_signed_off(site, capsys):
    (site.folder / wd.MIGRATION_REPORT_JSON).write_text("{}")
    assert site.run() == 1
    assert "signed off" in capsys.readouterr().err
    assert site.host.calls == []


def test_no_repo_given(site, capsys):
    code = main(["upgrade", "--url", URL, "--token", TOKEN, "--workdir", str(site.folder)])
    assert code == 1
    assert "--candigv2-repo" in capsys.readouterr().err


def test_not_a_candigv2_checkout(site, capsys):
    (site.repo / "Makefile").unlink()
    assert site.run() == 1
    assert "does not look like a CanDIGv2 checkout" in capsys.readouterr().err


def test_stack_not_running(site, capsys):
    site.host.containers[upgrade.POSTGRES_LABEL] = []
    assert site.run() == 1
    assert "Postgres container is not running" in capsys.readouterr().err
    assert not site.host.ran("dropdb")


def test_missing_backup(site, capsys):
    (site.repo / "tmp" / "backups" / "clinical-backup.sql").unlink()
    assert site.run() == 1
    assert "make backup-all-postgres" in capsys.readouterr().err
    assert not site.host.ran("dropdb")


def test_incomplete_backup(site, capsys):
    (site.repo / "tmp" / "backups" / "clinical-backup.sql").write_text(
        "--\n-- PostgreSQL database dump\n--\nCREATE TABLE"
    )
    assert site.run() == 1
    assert "incomplete" in capsys.readouterr().err
    assert not site.host.ran("dropdb")


def test_data_changed_stops(site, capsys):
    site.answers[:] = ["yes"]
    assert site.run() == 1
    assert "start again from Step 1" in capsys.readouterr().err
    assert not site.host.ran("dropdb")
    assert not site.host.ran("rebuild-keep-data")


def test_wrong_database_name_stops(site, capsys):
    site.answers[:] = ["no", "clinicl"]
    assert site.run() == 1
    assert "did not match" in capsys.readouterr().err
    assert not site.host.ran("dropdb")


def test_rerun_after_drop_skips_dropdb(site):
    site.host.db_exists = False
    assert site.run() == 0
    assert not site.host.ran("dropdb")
    assert site.host.ran("rebuild-keep-data")


def test_rebuild_fails(site, capsys):
    site.host.rebuild_code = 2
    assert site.run() == 1
    assert "rebuild-keep-data` failed" in capsys.readouterr().err
    assert not site.host.ran("test-integration-prod")
    assert wd.last_result(site.folder, "upgrade").outcome == wd.FAILED


def test_katsu_never_responds(site, capsys, monkeypatch):
    monkeypatch.setattr(upgrade, "KATSU_WAIT_SECONDS", 0)
    site.katsu_status["code"] = 502
    assert site.run() == 1
    assert "Katsu did not respond" in capsys.readouterr().err
    assert not site.host.ran("test-integration-prod")


def test_unapplied_migrations(site, capsys):
    site.host.migrate_code = 1
    assert site.run() == 1
    assert "unapplied migrations" in capsys.readouterr().err


def test_katsu_not_empty(site, capsys):
    site.host.katsu_rows = "2|10"
    assert site.run() == 1
    assert "not empty" in capsys.readouterr().err
    assert not site.host.ran("test-integration-prod")


def test_integration_tests_fail(site, capsys):
    site.host.tests_code = 1
    assert site.run() == 1
    assert "integration tests failed" in capsys.readouterr().err
    assert not wd.last_result(site.folder, "upgrade").ok

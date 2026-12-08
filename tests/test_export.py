import csv
import json

import httpx
import pytest

from candig_migrate import workdir as wd
from candig_migrate.cli import main
from candig_migrate.commands import export
from candig_migrate.model import CLINICAL_TABLES, PROGRAM_METADATA_COLUMNS

URL = "https://candig.example.org"
TOKEN = "secret-site-admin-token"


def make_site(donors_per_program):
    """Clinical records for a fake site: {program: {table: [records]}}."""
    site = {}
    for program, n in donors_per_program.items():
        tables = {table: [] for table in CLINICAL_TABLES}
        for i in range(n):
            donor = f"DONOR_{i}"
            tables["donors"].append(
                {"program_id": program, "submitter_donor_id": donor, "is_deceased": True}
            )
            tables["primary_diagnoses"].append(
                {"program_id": program, "submitter_donor_id": donor, "submitter_primary_diagnosis_id": f"PD_{i}"}
            )
            # A list value and a comma, to check CSV quoting survives counting.
            tables["treatments"].append(
                {"program_id": program, "submitter_donor_id": donor, "treatment_type": ["Surgery", "Radiation, external"]}
            )
        site[program] = tables
    return site


class FakeStack:
    """Answers the two endpoints export uses, like a v3 site would."""

    def __init__(self, site, programs=None):
        self.site = site
        self.programs = list(site) if programs is None else programs
        self.requests = []
        # Hooks to break things in individual tests.
        self.federated = False
        self.status = {}  # path -> HTTP status to return instead
        self.export_override = {}  # program -> tables returned by the full export
        self.extra_table = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path in self.status:
            return httpx.Response(self.status[path], json={"error": "Key not authorised"})
        if path == "/ingest/program":
            return httpx.Response(200, json=self.programs)
        if path == "/federation/v1/fanout":
            body = json.loads(request.content)
            payload = body["payload"]
            (program,) = payload["program_id"]
            tables = self.site.get(program, {t: [] for t in CLINICAL_TABLES})
            counts = {t: len(tables[t]) for t in CLINICAL_TABLES}
            if self.extra_table:
                counts["radiopharmaceutical_therapies"] = 0
            results = {"summary": {"message": "ok", "record_counts": counts}}
            if not payload.get("summary_only"):
                results["data"] = self.export_override.get(program, tables) if counts["donors"] else None
            if self.federated:
                return httpx.Response(200, json=[{"location": {"name": "SITE"}, "results": results, "status": 200}])
            return httpx.Response(200, json={"status": 200, "results": results, "service": "katsu"})
        return httpx.Response(404)


@pytest.fixture
def stack(monkeypatch):
    holder = {}

    def use(site, programs=None):
        fake = FakeStack(site, programs)
        holder["stack"] = fake
        monkeypatch.setattr(
            export,
            "make_client",
            lambda settings: httpx.Client(
                base_url=settings.url,
                headers={"Authorization": f"Bearer {settings.token}"},
                transport=httpx.MockTransport(fake),
            ),
        )
        return fake

    return use


def run_export(folder):
    return main(["export", "--url", URL, "--token", TOKEN, "--workdir", str(folder)])


def read_csv(path):
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def test_export_success(tmp_path, stack, capsys):
    fake = stack(make_site({"PROG_A": 3, "PROG_B": 2, "PROG_EMPTY": 0}))
    assert run_export(tmp_path) == 0

    assert wd.read_programs(tmp_path) == ["PROG_A", "PROG_B", "PROG_EMPTY"]

    baseline = wd.read_baseline(tmp_path)
    assert baseline["PROG_A"]["donors"] == 3
    assert baseline["PROG_B"]["treatments"] == 2
    assert baseline["PROG_EMPTY"] == {t: 0 for t in CLINICAL_TABLES}

    clinical = tmp_path / wd.CLINICAL_DATA
    donors = read_csv(clinical / "donors.csv")
    assert len(donors) == 5
    treatments = read_csv(clinical / "treatments.csv")
    assert json.loads(treatments[0]["treatment_type"]) == ["Surgery", "Radiation, external"]
    assert not (clinical / "exposures.csv").exists()  # empty tables have no file

    template = read_csv(tmp_path / wd.PROGRAM_METADATA_TEMPLATE)
    assert [r["program_id"] for r in template] == ["PROG_A", "PROG_B", "PROG_EMPTY"]
    assert tuple(template[0]) == PROGRAM_METADATA_COLUMNS
    assert all(v == "" for r in template for k, v in r.items() if k != "program_id")

    assert wd.last_result(tmp_path, "export").ok
    err = capsys.readouterr().err
    assert "PROG_EMPTY" in err and "no clinical data" in err

    # Every clinical request is local-only, authorised and filtered to one program.
    fanouts = [r for r in fake.requests if r.url.path == "/federation/v1/fanout"]
    assert len(fanouts) == 3 + 2  # a dry run per program, an export per non-empty program
    for r in fanouts:
        assert r.headers["Federation"] == "false"
        assert r.headers["Authorization"] == f"Bearer {TOKEN}"
        assert len(json.loads(r.content)["payload"]["program_id"]) == 1

    log = wd.log_path(tmp_path, "export").read_text()
    assert TOKEN not in log
    assert "Building clinical data request" in log  # the download client's messages are captured


def test_status_after_export(tmp_path, stack, capsys):
    stack(make_site({"PROG_A": 1}))
    assert run_export(tmp_path) == 0
    capsys.readouterr()
    assert main(["status", "--workdir", str(tmp_path)]) == 0
    assert "export     succeeded" in capsys.readouterr().out


def test_no_programs(tmp_path, stack, capsys):
    fake = stack({}, programs=[])
    assert run_export(tmp_path) == 1
    assert "no programs" in capsys.readouterr().err
    assert not any(r.url.path.startswith("/federation") for r in fake.requests)
    assert not (tmp_path / wd.CLINICAL_DATA).exists()
    assert wd.last_result(tmp_path, "export").outcome == wd.FAILED


def test_federated_response_refused(tmp_path, stack, capsys):
    fake = stack(make_site({"PROG_A": 1}))
    fake.federated = True
    assert run_export(tmp_path) == 1
    assert "other sites" in capsys.readouterr().err


def test_not_authorised(tmp_path, stack, capsys):
    fake = stack(make_site({"PROG_A": 1}))
    fake.status["/ingest/program"] = 403
    assert run_export(tmp_path) == 1
    assert "site admin" in capsys.readouterr().err


def test_count_mismatch(tmp_path, stack, capsys):
    site = make_site({"PROG_A": 3})
    fake = stack(site)
    short = {t: rows[:2] for t, rows in site["PROG_A"].items()}
    fake.export_override["PROG_A"] = short
    assert run_export(tmp_path) == 1
    err = capsys.readouterr().err
    assert "PROG_A donors: expected 3, exported 2" in err
    assert wd.last_result(tmp_path, "export").outcome == wd.FAILED


def test_records_from_other_program_refused(tmp_path, stack, capsys):
    site = make_site({"PROG_A": 1, "PROG_B": 1})
    fake = stack(site)
    mixed = {t: site["PROG_A"][t] + site["PROG_B"][t] for t in CLINICAL_TABLES}
    fake.export_override["PROG_A"] = mixed
    assert run_export(tmp_path) == 1
    assert "other programs: PROG_B" in capsys.readouterr().err


def test_v4_stack_refused(tmp_path, stack, capsys):
    fake = stack(make_site({"PROG_A": 1}))
    fake.extra_table = True
    assert run_export(tmp_path) == 1
    assert "v3 release" in capsys.readouterr().err


def test_rerun_keeps_filled_template_and_replaces_csvs(tmp_path, stack, capsys):
    site = make_site({"PROG_A": 2})
    site["PROG_A"]["exposures"] = [{"program_id": "PROG_A", "submitter_donor_id": "DONOR_0"}]
    stack(site)
    assert run_export(tmp_path) == 0
    assert (tmp_path / wd.CLINICAL_DATA / "exposures.csv").exists()

    template = tmp_path / wd.PROGRAM_METADATA_TEMPLATE
    template.write_text("program_id,program_name\nPROG_A,My program\n")

    site = make_site({"PROG_A": 2, "PROG_NEW": 1})
    stack(site)
    capsys.readouterr()
    assert run_export(tmp_path) == 0
    assert "My program" in template.read_text()
    err = capsys.readouterr().err
    assert "not overwritten" in err and "PROG_NEW" in err
    assert not (tmp_path / wd.CLINICAL_DATA / "exposures.csv").exists()  # stale file gone

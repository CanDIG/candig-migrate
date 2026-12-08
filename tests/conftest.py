import pytest

from candig_migrate.settings import ENV_CONFIG, ENV_TOKEN, ENV_URL, ENV_WORKDIR


@pytest.fixture(autouse=True)
def isolated(tmp_path_factory, monkeypatch):
    """Run every test from an empty folder, with no candig-migrate settings in the environment."""
    monkeypatch.chdir(tmp_path_factory.mktemp("cwd"))
    for name in (ENV_URL, ENV_TOKEN, ENV_WORKDIR, ENV_CONFIG):
        monkeypatch.delenv(name, raising=False)

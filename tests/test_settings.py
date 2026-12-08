from pathlib import Path

import pytest

from candig_migrate.errors import SettingsError
from candig_migrate.settings import ENV_TOKEN, ENV_URL, ENV_WORKDIR, resolve


def test_options_win_over_environment():
    env = {ENV_WORKDIR: "/env/dir", ENV_URL: "https://env.example", ENV_TOKEN: "env-token"}
    s = resolve(workdir="cli-dir", url="https://cli.example/", token="cli-token", needs_site=True, environ=env)
    assert s.workdir == Path("cli-dir")
    assert s.url == "https://cli.example"
    assert s.token == "cli-token"


def test_environment_fallback():
    env = {ENV_WORKDIR: "/env/dir", ENV_URL: "https://env.example", ENV_TOKEN: "env-token"}
    s = resolve(workdir=None, needs_site=True, environ=env)
    assert s == resolve(workdir="/env/dir", url="https://env.example", token="env-token", environ={})


def test_workdir_required():
    with pytest.raises(SettingsError, match=ENV_WORKDIR):
        resolve(workdir=None, environ={})


@pytest.mark.parametrize("missing", [ENV_URL, ENV_TOKEN])
def test_site_settings_required_when_needed(missing):
    env = {ENV_WORKDIR: "d", ENV_URL: "https://site.example", ENV_TOKEN: "t"}
    del env[missing]
    with pytest.raises(SettingsError, match=missing):
        resolve(workdir=None, needs_site=True, environ=env)
    resolve(workdir=None, needs_site=False, environ=env)


def test_url_must_have_scheme():
    with pytest.raises(SettingsError, match="http"):
        resolve(workdir="d", url="site.example", token="t", needs_site=True, environ={})


def test_token_not_in_repr():
    s = resolve(workdir="d", url="https://site.example", token="secret-token", needs_site=True, environ={})
    assert "secret-token" not in repr(s)

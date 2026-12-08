import os
from pathlib import Path

import pytest

from candig_migrate.cli import main
from candig_migrate.errors import SettingsError
from candig_migrate.settings import CONFIG_FILENAME, ENV_CONFIG, ENV_URL, resolve


def write_config(path: Path, text: str, mode: int = 0o600) -> Path:
    path.write_text(text)
    os.chmod(path, mode)
    return path


def test_default_config_in_current_folder(tmp_path):
    write_config(tmp_path / CONFIG_FILENAME, 'url = "https://site.example/"\ntoken = "t"\nworkdir = "migration"\n')
    s = resolve(workdir=None, needs_site=True, environ={}, cwd=tmp_path)
    assert s.url == "https://site.example"
    assert s.token == "t"
    assert s.workdir == tmp_path / "migration"


def test_no_config_is_fine(tmp_path):
    assert resolve(workdir="d", environ={}, cwd=tmp_path).workdir == Path("d")


def test_relative_workdir_is_relative_to_config_file(tmp_path):
    config = write_config(tmp_path / "conf.toml", 'workdir = "migration"\n')
    s = resolve(workdir=None, config=str(config), environ={}, cwd=Path("/"))
    assert s.workdir == tmp_path / "migration"


def test_config_from_environment(tmp_path):
    config = write_config(tmp_path / "conf.toml", 'workdir = "/abs/dir"\n')
    s = resolve(workdir=None, environ={ENV_CONFIG: str(config)}, cwd=tmp_path)
    assert s.workdir == Path("/abs/dir")


def test_options_and_environment_override_config(tmp_path):
    write_config(tmp_path / CONFIG_FILENAME, 'url = "https://file.example"\ntoken = "file"\nworkdir = "file"\n')
    s = resolve(
        workdir="cli",
        token="cli-token",
        needs_site=True,
        environ={ENV_URL: "https://env.example"},
        cwd=tmp_path,
    )
    assert (s.workdir, s.url, s.token) == (Path("cli"), "https://env.example", "cli-token")


def test_named_config_must_exist(tmp_path):
    with pytest.raises(SettingsError, match="does not exist"):
        resolve(workdir="d", config=str(tmp_path / "missing.toml"), environ={})


def test_unknown_key_rejected(tmp_path):
    write_config(tmp_path / CONFIG_FILENAME, 'work_dir = "x"\n')
    with pytest.raises(SettingsError, match="work_dir"):
        resolve(workdir="d", environ={}, cwd=tmp_path)


def test_non_string_rejected(tmp_path):
    write_config(tmp_path / CONFIG_FILENAME, "url = 5\n")
    with pytest.raises(SettingsError, match="quoted string"):
        resolve(workdir="d", environ={}, cwd=tmp_path)


def test_invalid_toml(tmp_path):
    write_config(tmp_path / CONFIG_FILENAME, "url = \n")
    with pytest.raises(SettingsError, match="not valid TOML"):
        resolve(workdir="d", environ={}, cwd=tmp_path)


@pytest.mark.skipif(os.name != "posix", reason="file permissions are POSIX only")
def test_readable_token_file_refused(tmp_path):
    write_config(tmp_path / CONFIG_FILENAME, 'token = "secret"\n', mode=0o644)
    with pytest.raises(SettingsError, match="chmod 600"):
        resolve(workdir="d", environ={}, cwd=tmp_path)


@pytest.mark.skipif(os.name != "posix", reason="file permissions are POSIX only")
def test_readable_file_without_token_allowed(tmp_path):
    write_config(tmp_path / CONFIG_FILENAME, 'workdir = "d"\n', mode=0o644)
    resolve(workdir=None, environ={}, cwd=tmp_path)


def test_cli_config_option(tmp_path, capsys):
    (tmp_path / "migration").mkdir()
    config = write_config(tmp_path / "conf.toml", 'workdir = "migration"\n')
    assert main(["status", "--config", str(config)]) == 0
    assert str(tmp_path / "migration") in capsys.readouterr().out


def test_candigv2_repo_from_config_relative_to_file(tmp_path):
    config = write_config(tmp_path / "conf.toml", 'workdir = "w"\ncandigv2-repo = "../CanDIGv2"\n')
    s = resolve(workdir=None, config=str(config), environ={}, cwd=Path("/"))
    assert s.candigv2_repo == tmp_path / "../CanDIGv2"


def test_candigv2_repo_option_and_env(tmp_path):
    from candig_migrate.settings import ENV_CANDIGV2_REPO

    write_config(tmp_path / CONFIG_FILENAME, 'candigv2-repo = "/from/file"\n')
    env = {ENV_CANDIGV2_REPO: "/from/env"}
    assert resolve(workdir="d", environ=env, cwd=tmp_path).candigv2_repo == Path("/from/env")
    assert resolve(workdir="d", candigv2_repo="/cli", environ=env, cwd=tmp_path).candigv2_repo == Path("/cli")
    assert resolve(workdir="d", environ={}, cwd=Path("/")).candigv2_repo is None

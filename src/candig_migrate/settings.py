"""Shared settings: site URL, site admin token, working folder, CanDIGv2 checkout.

Each can be given, highest priority first, as a command-line option, an
environment variable, or a key in a TOML config file:

    url = "https://candig.example.org"
    token = "..."
    workdir = "migration/"
    candigv2-repo = "/opt/CanDIGv2"

A relative path in the config file is taken relative to the file's folder.

The config file is the one named by --config or CANDIG_MIGRATE_CONFIG, or else
candig-migrate.toml in the current folder if there is one.
"""

from __future__ import annotations

import os
import stat
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

from candig_migrate.errors import SettingsError

ENV_URL = "CANDIG_MIGRATE_URL"
ENV_TOKEN = "CANDIG_MIGRATE_TOKEN"
ENV_WORKDIR = "CANDIG_MIGRATE_WORKDIR"
ENV_CANDIGV2_REPO = "CANDIG_MIGRATE_CANDIGV2_REPO"
ENV_CONFIG = "CANDIG_MIGRATE_CONFIG"
CONFIG_FILENAME = "candig-migrate.toml"
CONFIG_KEYS = ("url", "token", "workdir", "candigv2-repo")
# Config keys holding a path, resolved relative to the config file's folder.
PATH_KEYS = ("workdir", "candigv2-repo")


@dataclass(frozen=True)
class Settings:
    workdir: Path
    url: str | None = None
    # Kept out of repr so the token never ends up in a log or traceback.
    token: str | None = field(default=None, repr=False)
    # The site's CanDIGv2 checkout, for the Step 3 upgrade.
    candigv2_repo: Path | None = None


def _clean(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _check_token_permissions(path: Path) -> None:
    """Refuse a config file holding a token that other users can read."""
    if os.name != "posix":
        return
    mode = path.stat().st_mode
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise SettingsError(
            f"{path} contains a token but other users can read it. "
            f"Run `chmod 600 {path}`, or remove the token from it."
        )


def load_config(
    path: str | None,
    environ: Mapping[str, str],
    cwd: Path | None = None,
) -> dict[str, str]:
    """Read the config file, if any, and return its settings.

    A relative path (``workdir``, ``candigv2-repo``) is taken relative to the
    config file's folder, so the file works from wherever the command is run.
    """
    named = _clean(path) or _clean(environ.get(ENV_CONFIG))
    if named:
        config_path = Path(named).expanduser()
        if not config_path.is_file():
            raise SettingsError(f"Config file {config_path} does not exist.")
    else:
        config_path = (cwd or Path.cwd()) / CONFIG_FILENAME
        if not config_path.is_file():
            return {}

    try:
        with config_path.open("rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise SettingsError(f"Config file {config_path} is not valid TOML: {e}")

    unknown = sorted(set(data) - set(CONFIG_KEYS))
    if unknown:
        raise SettingsError(
            f"Config file {config_path} has unknown settings: {', '.join(unknown)}. "
            f"Allowed: {', '.join(CONFIG_KEYS)}."
        )
    for key, value in data.items():
        if not isinstance(value, str):
            raise SettingsError(f"In {config_path}, `{key}` must be a quoted string.")

    config = {key: value for key, value in data.items() if _clean(value)}
    if "token" in config:
        _check_token_permissions(config_path)
    for key in PATH_KEYS:
        if key in config:
            path = Path(config[key]).expanduser()
            if not path.is_absolute():
                path = config_path.parent / path
            config[key] = str(path)
    return config


def resolve(
    *,
    workdir: str | None,
    url: str | None = None,
    token: str | None = None,
    candigv2_repo: str | None = None,
    config: str | None = None,
    needs_site: bool = False,
    environ: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> Settings:
    """Combine options, environment variables and the config file into Settings.

    ``needs_site`` is true for commands that contact the stack (``export``,
    ``ingest``): they also need the URL and token.
    """
    environ = os.environ if environ is None else environ
    file_settings = load_config(config, environ, cwd)

    def pick(option: str | None, env_name: str, key: str) -> str | None:
        return _clean(option) or _clean(environ.get(env_name)) or _clean(file_settings.get(key))

    workdir_value = pick(workdir, ENV_WORKDIR, "workdir")
    if workdir_value is None:
        raise SettingsError(
            f"No working folder given. Use --workdir, set {ENV_WORKDIR}, or set `workdir` in the config file."
        )

    url_value = pick(url, ENV_URL, "url")
    token_value = pick(token, ENV_TOKEN, "token")
    repo_value = pick(candigv2_repo, ENV_CANDIGV2_REPO, "candigv2-repo")

    if needs_site:
        if url_value is None:
            raise SettingsError(
                f"No site URL given. Use --url, set {ENV_URL}, or set `url` in the config file."
            )
        if not url_value.startswith(("http://", "https://")):
            raise SettingsError(f"Site URL must start with http:// or https://, got {url_value!r}.")
        if token_value is None:
            raise SettingsError(
                f"No site admin token given. Use --token, set {ENV_TOKEN}, or set `token` in the config file."
            )

    return Settings(
        workdir=Path(workdir_value).expanduser(),
        url=url_value.rstrip("/") if url_value else None,
        token=token_value,
        candigv2_repo=Path(repo_value).expanduser() if repo_value else None,
    )

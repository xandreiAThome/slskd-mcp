"""Find, parse and validate the config file; secrets come from env first."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any, cast

from platformdirs import user_config_path
from pydantic import ValidationError

from slskd_mcp.config._models import APP_NAME, Config
from slskd_mcp.domain import Layout
from slskd_mcp.errors import ConfigError

CONFIG_ENV = "SLSKD_MCP_CONFIG"
SECRET_ENV = {
    ("slskd", "api_key"): "SLSKD_API_KEY",
    ("discogs", "token"): "DISCOGS_TOKEN",
    ("opensubsonic", "password"): "OPENSUBSONIC_PASSWORD",
    ("opensubsonic", "token"): "OPENSUBSONIC_TOKEN",
}
"""Secrets that may come from config or env; env wins."""
REQUIRED_SECRETS = (("slskd", "api_key"),)
"""Each is required on its own; OpenSubsonic needs a password or a token, checked below."""
SETUP_HINT = "run `slskd-mcp setup` to create one"


def default_config_path(flag: str | None) -> Path:
    """`--config` wins over SLSKD_MCP_CONFIG, which wins over the platform default."""
    if flag:
        return Path(flag)
    if env := os.environ.get(CONFIG_ENV):
        return Path(env)
    return user_config_path(APP_NAME, appauthor=False, roaming=True) / "config.toml"


def load(path: Path) -> Config | ConfigError:
    file = str(path)
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ConfigError(f"config file not found; {SETUP_HINT}", file=file)
    except OSError as e:
        return ConfigError(f"can't read the config file: {e.strerror}", file=file)
    except tomllib.TOMLDecodeError as e:
        return ConfigError(f"not valid TOML: {e}", file=file)

    _apply_env_secrets(raw)
    try:
        config = Config.model_validate(raw)
    except ValidationError as e:
        first = e.errors()[0]
        key = ".".join(str(part) for part in first["loc"])
        return ConfigError(_problem(first["type"], first["msg"]), file=file, key=key)

    for section, key in REQUIRED_SECRETS:
        env = SECRET_ENV[(section, key)]
        if not getattr(getattr(config, section), key):
            return ConfigError(
                f"not set; set it here or in {env}", file=file, key=f"{section}.{key}"
            )
    subsonic = config.opensubsonic
    if not (subsonic.password or subsonic.token):
        return ConfigError(
            "not set; set a password here or in OPENSUBSONIC_PASSWORD, "
            "or an API key as token here or in OPENSUBSONIC_TOKEN",
            file=file,
            key="opensubsonic.password",
        )
    if subsonic.password and not subsonic.token and not subsonic.user:
        return ConfigError(
            "a password needs the user it belongs to", file=file, key="opensubsonic.user"
        )
    return _check(config, file)


# Keys of the generated beets config that slskd-mcp owns. Anything genre-related is refused too.
# `match` sets where a weak match starts, which decides what is filed without asking.
_BEETS_OWNED = frozenset(
    {
        "library", "directory", "statefile", "paths", "plugins", "pluginpath",
        "per_disc_numbering", "match", "threaded", "create_backup_before_migrations",
    }
)  # fmt: skip
_BEETS_IMPORT_OWNED = frozenset(
    {
        "move", "copy", "link", "hardlink", "reflink", "delete", "write",
        "quiet", "quiet_fallback", "none_rec_action", "default_action", "timid",
        "autotag", "search_ids", "singletons", "group_albums", "set_fields",
        "duplicate_action", "duplicate_keys", "resume", "incremental", "pretend",
        "from_scratch", "flat",
    }
)  # fmt: skip


def _check(config: Config, file: str) -> Config | ConfigError:
    """Rules across keys, each reported at the key to change."""
    downloads, library = config.slskd_downloads, config.library
    if downloads.is_relative_to(library) or library.is_relative_to(downloads):
        return ConfigError(
            "paths.library and paths.slskd_downloads overlap; neither may be inside the other",
            file=file,
            key="paths",
        )
    if config.layout is Layout.CUSTOM and not (
        config.layout_custom and config.layout_custom.format
    ):
        return ConfigError(
            "layout = 'custom' needs a raw beets path format here",
            file=file,
            key="layout_custom.format",
        )
    if owned := _owned_beets_key(config.beets):
        hint = (
            "use layout = 'custom' with [layout_custom].format"
            if owned == "paths"
            else "slskd-mcp sets this itself"
        )
        return ConfigError(f"can't be passed to beets: {hint}", file=file, key=f"beets.{owned}")
    return config


def _owned_beets_key(table: dict[str, Any], prefix: str = "") -> str | None:
    for key, value in table.items():
        path = prefix + key
        if "genre" in key.lower():
            return path
        if not prefix and key in _BEETS_OWNED:
            return path
        if path == "import" and isinstance(value, dict):
            for import_key in cast(dict[str, Any], value):
                if import_key in _BEETS_IMPORT_OWNED:
                    return f"import.{import_key}"
        if isinstance(value, dict) and (
            found := _owned_beets_key(cast(dict[str, Any], value), path + ".")
        ):
            return found
    return None


def _apply_env_secrets(raw: dict[str, Any]) -> None:
    for (section, key), env in SECRET_ENV.items():
        value = os.environ.get(env)
        if value:
            table = raw.setdefault(section, {})
            if isinstance(table, dict):
                cast(dict[str, Any], table)[key] = value


def _problem(kind: str, message: str) -> str:
    # Pydantic messages never include the input value; keep it that way so secrets stay out.
    if kind == "extra_forbidden":
        return "unknown key"
    if kind == "missing":
        return "required key is missing"
    return message

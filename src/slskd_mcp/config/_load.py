"""Find, parse and validate the config file; secrets come from env first."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any, cast

from platformdirs import user_config_path
from pydantic import ValidationError

from slskd_mcp.config._models import Config
from slskd_mcp.errors import ConfigError

APP_NAME = "slskd-mcp"
CONFIG_ENV = "SLSKD_MCP_CONFIG"
SECRET_ENV = {("slskd", "api_key"): "SLSKD_API_KEY"}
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

    for (section, key), env in SECRET_ENV.items():
        if not getattr(getattr(config, section), key):
            return ConfigError(
                f"not set; set it here or in {env}", file=file, key=f"{section}.{key}"
            )
    return config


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

"""`check_setup`: checks that work even with a broken config. The data folder and slskd, for now.

They change nothing but the data folder, created if missing, and probe files they delete."""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, Protocol

from slskd_mcp.clients.slskd import Access
from slskd_mcp.config import Config
from slskd_mcp.errors import (
    AuthRejected,
    ConfigError,
    LearnedGenresTooNew,
    LearnedGenresUnreadable,
    ServiceUnavailable,
    StateTooNew,
)
from slskd_mcp.state import LearnedGenres, check_openable

Status = Literal["ok", "warn", "fail"]


@dataclass(frozen=True)
class Check:
    name: str
    status: Status
    reason: str
    fix: str | None = None


class SlskdHealthPort(Protocol):
    async def check_access(self) -> Access: ...
    async def probe_file_visible(self, subdirectory: str, filename: str) -> bool: ...


async def check_setup(
    config: Config | ConfigError, slskd: Callable[[Config], SlskdHealthPort]
) -> list[Check]:
    if isinstance(config, ConfigError):
        where = " ".join(p for p in (config.file, config.key) if p)
        return [
            Check(
                "config",
                "fail",
                f"{where}: {config.problem}" if where else config.problem,
                "fix the config file, or run `slskd-mcp setup`",
            )
        ]
    checks = [
        Check("config", "ok", "loaded"),
        _check_data_folder(config),
        _check_state_db(config),
        _check_learned_genres(config),
    ]
    checks.append(Check("slskd.api_key", "ok", "set"))
    checks.extend(await _check_slskd(config, slskd(config)))
    return checks


def _check_data_folder(config: Config) -> Check:
    """Create the data folder if missing, and write and delete a file in it."""
    folder = config.data_folder
    probe = folder / f".slskd-mcp-write-test-{secrets.token_hex(6)}"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe.write_text("slskd-mcp write test\n")
        probe.unlink()
    except OSError as e:
        return Check(
            "data.folder",
            "fail",
            f"can't write to the data folder {folder}: {e.strerror or e}",
            "set data_dir to a writable folder",
        )
    return Check("data.folder", "ok", f"{folder} is writable")


def _check_state_db(config: Config) -> Check:
    try:
        check_openable(config.state_db)
    except StateTooNew as e:
        return Check(
            "data.state_db",
            "fail",
            str(e),
            f"upgrade slskd-mcp, or restore a state.db.bak-* backup in {config.data_folder}",
        )
    except ConfigError as e:
        return Check(
            "data.state_db",
            "fail",
            e.problem,
            f"restore a state.db.bak-* backup in {config.data_folder}, or move state.db aside",
        )
    if not config.state_db.exists():
        return Check("data.state_db", "ok", f"{config.state_db}: created when the server starts")
    return Check("data.state_db", "ok", f"{config.state_db}: at a revision this build knows")


def _check_learned_genres(config: Config) -> Check:
    learned = LearnedGenres.in_folder(config.data_folder)
    try:
        mappings = learned.read()
    except LearnedGenresTooNew as e:
        return Check(
            "data.learned_genres",
            "fail",
            str(e),
            f"upgrade slskd-mcp, or move {learned.path} aside",
        )
    except LearnedGenresUnreadable as e:
        return Check(
            "data.learned_genres",
            "fail",
            f"{e}; the learned mappings are not used, and the file is left alone",
            f"fix or move {learned.path} aside",
        )
    return Check("data.learned_genres", "ok", f"{len(mappings)} learned genre mapping(s)")


async def _check_slskd(config: Config, slskd: SlskdHealthPort) -> list[Check]:
    try:
        access = await slskd.check_access()
    except ServiceUnavailable as e:
        return [Check("slskd.reachable", "fail", e.detail, f"check slskd.url ({config.slskd.url})")]
    except AuthRejected as e:
        return [
            Check("slskd.reachable", "ok", config.slskd.url),
            Check("slskd.key_role", "fail", e.detail, "check slskd.api_key or SLSKD_API_KEY"),
        ]
    checks = [Check("slskd.reachable", "ok", config.slskd.url)]
    if access is Access.READ_ONLY:
        checks.append(
            Check(
                "slskd.key_role",
                "fail",
                "the API key is read-only; searching and downloading need ReadWrite",
                "give the key the ReadWrite or Administrator role in slskd's config",
            )
        )
        return checks
    checks.append(Check("slskd.key_role", "ok", "ReadWrite"))
    checks.append(await _probe(config, slskd))
    return checks


async def _probe(config: Config, slskd: SlskdHealthPort) -> Check:
    """Write a file into Staging here and ask slskd whether it sees it in its downloads."""
    downloads = config.slskd_downloads
    fix = "set paths.slskd_downloads to slskd's downloads directory as mounted on this machine"
    if not downloads.is_dir():
        return Check("slskd.probe_file", "fail", f"{downloads} doesn't exist on this machine", fix)
    name = f".slskd-mcp-probe-{secrets.token_hex(6)}"
    probe = config.staging / name
    try:
        config.staging.mkdir(parents=True, exist_ok=True)
        probe.write_text("slskd-mcp probe\n")
    except OSError as e:
        return Check("slskd.probe_file", "fail", f"can't write to {config.staging}: {e.strerror}")
    try:
        visible = await slskd.probe_file_visible(config.paths.staging_subdir, name)
    except (ServiceUnavailable, AuthRejected) as e:
        return Check("slskd.probe_file", "fail", f"slskd's Files API failed: {e.detail}")
    finally:
        probe.unlink(missing_ok=True)
    if visible:
        return Check("slskd.probe_file", "ok", f"slskd sees files written to {config.staging}")
    return Check(
        "slskd.probe_file",
        "fail",
        f"wrote a file to {config.staging}, but slskd doesn't see it in its downloads",
        fix,
    )

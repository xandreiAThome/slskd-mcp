"""Interactive `slskd-mcp setup` wizard."""

from __future__ import annotations

import contextlib
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import tomlkit
import tomlkit.items
from tomlkit.exceptions import ParseError
from tomlkit.items import Table

from slskd_mcp.clients.slskd import Access, Slskd
from slskd_mcp.clients.subsonic import ServerInfo, Subsonic
from slskd_mcp.config import Config, load
from slskd_mcp.domain import (
    IndexCapabilities,
    QualityTier,
    SystemClock,
)
from slskd_mcp.errors import AuthRejected, ConfigError, ServiceUnavailable
from slskd_mcp.setup._clients import ClientRegistrar, default_register_clients
from slskd_mcp.setup._io import ConsoleIO, SetupIO, atomic_write_0600

SLSKD_API_KEY_DOCS = "https://github.com/slskd/slskd/blob/master/docs/config.md#api-keys"

QUALITY_PRESETS: tuple[tuple[str, tuple[QualityTier, ...]], ...] = (
    (
        "Best available",
        (QualityTier.FLAC_24, QualityTier.FLAC, QualityTier.MP3_320, QualityTier.MP3_V0),
    ),
    (
        "CD-quality lossless first (default)",
        (QualityTier.FLAC, QualityTier.FLAC_24, QualityTier.MP3_320, QualityTier.MP3_V0),
    ),
    ("Lossless only", (QualityTier.FLAC, QualityTier.FLAC_24)),
    ("Space-saving", (QualityTier.MP3_320, QualityTier.MP3_V0, QualityTier.AAC_256)),
)


class SlskdSetupPort(Protocol):
    async def check_access(self) -> Access: ...

    async def probe_file_visible(self, subdirectory: str, filename: str) -> bool: ...

    async def downloads_directory(self) -> str | None: ...


class SubsonicSetupPort(Protocol):
    async def server_info(self) -> ServerInfo: ...

    async def probe(self) -> IndexCapabilities: ...


@dataclass
class _Draft:
    slskd_url: str = "http://localhost:5030"
    slskd_api_key: str = ""
    downloads: Path | None = None
    staging_subdir: str = "slskd-mcp"
    ready: Path | None = None
    subsonic_url: str = "http://localhost:4533"
    subsonic_user: str = ""
    subsonic_password: str = ""
    subsonic_token: str = ""
    quality: tuple[QualityTier, ...] = QUALITY_PRESETS[1][1]
    auto_download: bool = False
    discogs_token: str = ""
    musicbrainz_contact: str = ""
    secrets_via_env: bool = False


def _default_slskd_factory(url: str, api_key: str) -> SlskdSetupPort:
    return Slskd.create(url=url, api_key=api_key, clock=SystemClock())


def _default_subsonic_factory(url: str, user: str, password: str, token: str) -> SubsonicSetupPort:
    return Subsonic.create(url=url, user=user, password=password, token=token)


def _draft_from_config(cfg: Config) -> _Draft:
    return _Draft(
        slskd_url=cfg.slskd.url,
        slskd_api_key=cfg.slskd.api_key,
        downloads=Path(cfg.paths.slskd_downloads),
        staging_subdir=cfg.paths.staging_subdir,
        ready=Path(cfg.paths.ready) if cfg.paths.ready else None,
        subsonic_url=cfg.opensubsonic.url,
        subsonic_user=cfg.opensubsonic.user,
        subsonic_password=cfg.opensubsonic.password or "",
        subsonic_token=cfg.opensubsonic.token or "",
        quality=cfg.download.quality,
        auto_download=cfg.auto_download,
        discogs_token=cfg.discogs.token or "",
        musicbrainz_contact=cfg.musicbrainz.contact or "",
    )


def _load_existing(config_path: Path) -> tuple[_Draft, tomlkit.TOMLDocument | None]:
    draft = _Draft()
    existing_doc: tomlkit.TOMLDocument | None = None
    if config_path.exists():
        loaded = load(config_path)
        if not isinstance(loaded, ConfigError):
            draft = _draft_from_config(loaded)
        try:
            existing_doc = tomlkit.parse(config_path.read_text(encoding="utf-8"))
        except (OSError, ParseError):
            existing_doc = None
    return draft, existing_doc


def _expand_dir(raw: str) -> tuple[Path, bool]:
    candidate = Path(raw).expanduser()
    return candidate, candidate.is_dir()


_SECTION_SLSKD = "1/5 slskd"
_SECTION_PATHS = "2/5 Paths"
_SECTION_SUBSONIC = "3/5 OpenSubsonic"
_SECTION_DOWNLOADS = "4/5 Downloads"
_SECTION_CLIENTS = "5/5 MCP clients"

_ALL_SECTIONS = (
    _SECTION_SLSKD,
    _SECTION_PATHS,
    _SECTION_SUBSONIC,
    _SECTION_DOWNLOADS,
    _SECTION_CLIENTS,
)

_AUTH_PASSWORD = "Username + password"
_AUTH_TOKEN = "API token"

_SUMMARY_SAVE = "Save and finish"
_SUMMARY_OPTIONAL = "Configure optional settings"
_SUMMARY_EDIT = "Edit a setting above"
_SUMMARY_CANCEL = "Cancel without saving"

_CANCELLED_MSG = "Setup cancelled; no files were changed."
_CANCELLED_WITH_CLIENTS_MSG = (
    "Setup cancelled; config was not saved (MCP client changes already applied remain)."
)


def _section_header(io: SetupIO, title: str) -> None:
    io.say(f"\n=== {title} ===")


async def _run_section(
    section: str,
    *,
    io: SetupIO,
    draft: _Draft,
    slskd: SlskdSetupPort | None,
    make_slskd: Callable[[str, str], SlskdSetupPort],
    make_subsonic: Callable[[str, str, str, str], SubsonicSetupPort],
    registrar: ClientRegistrar,
    config_path: Path,
    is_default_config: bool,
    registered: list[str],
) -> SlskdSetupPort | None:
    _section_header(io, section)
    if section == _SECTION_SLSKD:
        return await _step_slskd(io, draft, make_slskd)
    if section == _SECTION_PATHS:
        assert slskd is not None
        await _step_downloads(io, draft, slskd)
        await _step_staging_subdir(io, draft, slskd)
        await _step_ready(io, draft)
    elif section == _SECTION_SUBSONIC:
        await _step_subsonic(io, draft, make_subsonic)
    elif section == _SECTION_DOWNLOADS:
        await _step_quality(io, draft)
        await _step_auto_download(io, draft)
    elif section == _SECTION_CLIENTS:
        applied = await registrar(
            config_path=config_path,
            is_default_config=is_default_config,
            io=io,
        )
        if applied:
            registered.extend(applied)
    return slskd


async def run_setup(
    config_path: Path,
    *,
    is_default_config: bool = True,
    io: SetupIO | None = None,
    slskd_factory: Callable[[str, str], SlskdSetupPort] | None = None,
    subsonic_factory: Callable[[str, str, str, str], SubsonicSetupPort] | None = None,
    register_clients: ClientRegistrar | None = None,
) -> int:
    """Run the interactive setup wizard and write `config_path` with mode 0600."""
    active_io: SetupIO = io if io is not None else ConsoleIO()
    make_slskd = slskd_factory or _default_slskd_factory
    make_subsonic = subsonic_factory or _default_subsonic_factory
    registrar = register_clients if register_clients is not None else default_register_clients

    draft, existing_doc = _load_existing(config_path)
    registered: list[str] = []
    slskd: SlskdSetupPort | None = None

    try:
        for section in _ALL_SECTIONS:
            slskd = await _run_section(
                section,
                io=active_io,
                draft=draft,
                slskd=slskd,
                make_slskd=make_slskd,
                make_subsonic=make_subsonic,
                registrar=registrar,
                config_path=config_path,
                is_default_config=is_default_config,
                registered=registered,
            )

        # Summary & 4-option menu
        while True:
            _print_summary(active_io, draft, config_path)
            action = await active_io.select(
                "What would you like to do?",
                [
                    _SUMMARY_SAVE,
                    _SUMMARY_OPTIONAL,
                    _SUMMARY_EDIT,
                    _SUMMARY_CANCEL,
                ],
                default=_SUMMARY_SAVE,
            )
            if action == _SUMMARY_SAVE:
                break
            if action == _SUMMARY_OPTIONAL:
                await _step_advanced(active_io, draft)
            elif action == _SUMMARY_EDIT:
                section = await active_io.select(
                    "Which section would you like to edit?",
                    list(_ALL_SECTIONS),
                )
                slskd = await _run_section(
                    section,
                    io=active_io,
                    draft=draft,
                    slskd=slskd,
                    make_slskd=make_slskd,
                    make_subsonic=make_subsonic,
                    registrar=registrar,
                    config_path=config_path,
                    is_default_config=is_default_config,
                    registered=registered,
                )
            elif action == _SUMMARY_CANCEL:
                active_io.say(_CANCELLED_WITH_CLIENTS_MSG if registered else _CANCELLED_MSG)
                return 130
    except KeyboardInterrupt:
        active_io.say(_CANCELLED_WITH_CLIENTS_MSG if registered else _CANCELLED_MSG)
        return 130

    _write_config(config_path, draft, existing_doc)
    active_io.say(f"Wrote {config_path} (mode 0600).")
    return 0


async def _step_slskd(
    io: SetupIO,
    draft: _Draft,
    make_slskd: Callable[[str, str], SlskdSetupPort],
) -> SlskdSetupPort:
    while True:
        url = await io.ask("slskd URL", default=draft.slskd_url)
        api_key = await io.ask(
            "slskd API key",
            default=draft.slskd_api_key or None,
            secret=True,
        )
        client = make_slskd(url, api_key)
        try:
            access = await client.check_access()
        except AuthRejected as e:
            msg = str(e)
            if "401" in msg:
                io.say(f"401: key not accepted — see {SLSKD_API_KEY_DOCS}")
            elif "403" in msg:
                io.say(f"403: needs ReadWrite — see {SLSKD_API_KEY_DOCS}")
            else:
                io.say(f"{msg} — see {SLSKD_API_KEY_DOCS}")
            continue
        except ServiceUnavailable as e:
            io.say(f"Can't reach slskd: {e}")
            continue

        if access is Access.READ_ONLY:
            io.say(f"403: needs ReadWrite — see {SLSKD_API_KEY_DOCS}")
            continue

        draft.slskd_url = url
        draft.slskd_api_key = api_key
        io.say("slskd: ok (ReadWrite)")
        return client


async def _step_downloads(io: SetupIO, draft: _Draft, slskd: SlskdSetupPort) -> None:
    reported = await slskd.downloads_directory()
    default_downloads: str | None = None
    if draft.downloads is not None:
        default_downloads = str(draft.downloads)
    elif reported is not None and _expand_dir(reported)[1]:
        default_downloads = reported

    io.say("Hint: slskd's downloads directory as seen from this machine.")
    while True:
        raw = await io.path("Downloads path", default=default_downloads, only_directories=True)
        candidate, exists = _expand_dir(raw)
        if not exists:
            io.say(f"Directory does not exist: {candidate}")
            continue
        if await _probe_downloads(candidate, draft.staging_subdir, slskd):
            draft.downloads = candidate
            io.say(f"Downloads path: ok ({candidate})")
            return
        io.say(
            f"Probe failed: slskd did not see a test file in {candidate / draft.staging_subdir}. "
            "Check that this path matches slskd's downloads directory."
        )


async def _probe_downloads(downloads: Path, staging_subdir: str, slskd: SlskdSetupPort) -> bool:
    staging = downloads / staging_subdir
    try:
        staging.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False
    probe_name = f".slskd-mcp-probe-{secrets.token_hex(6)}"
    probe_file = staging / probe_name
    try:
        probe_file.write_text("slskd-mcp setup probe\n", encoding="utf-8")
        return await slskd.probe_file_visible(staging_subdir, probe_name)
    except (OSError, ServiceUnavailable, AuthRejected):
        return False
    finally:
        with contextlib.suppress(OSError):
            probe_file.unlink()


async def _step_staging_subdir(io: SetupIO, draft: _Draft, slskd: SlskdSetupPort) -> None:
    assert draft.downloads is not None
    probed_subdir = draft.staging_subdir
    while True:
        raw = await io.ask("Staging subdirectory (inside downloads)", default=draft.staging_subdir)
        if not raw or Path(raw).is_absolute() or ".." in Path(raw).parts:
            io.say("staging_subdir must be a relative subfolder name without '..'.")
            continue
        if raw != probed_subdir:
            if not await _probe_downloads(draft.downloads, raw, slskd):
                io.say(
                    f"Probe failed: slskd did not see a test file in {draft.downloads / raw}. "
                    "Choose a subdirectory inside slskd's downloads directory."
                )
                continue
            io.say(f"Staging subdirectory: ok ({draft.downloads / raw})")
        draft.staging_subdir = raw
        return


def _paths_overlap(a: Path, b: Path) -> bool:
    ra, rb = a.resolve(), b.resolve()
    return ra == rb or ra in rb.parents or rb in ra.parents


async def _step_ready(io: SetupIO, draft: _Draft) -> None:
    assert draft.downloads is not None
    staging = draft.downloads / draft.staging_subdir
    default_ready = draft.ready if draft.ready is not None else draft.downloads / "ready"
    io.say("Hint: where tagged Releases wait for you to move into your Library.")
    while True:
        raw = await io.path(
            "Ready folder",
            default=str(default_ready),
            only_directories=True,
        )
        candidate, _ = _expand_dir(raw)
        if _paths_overlap(candidate, staging):
            io.say("Ready folder must not overlap with the Staging folder.")
            continue
        draft.ready = None if candidate == draft.downloads / "ready" else candidate
        return


async def _step_subsonic(
    io: SetupIO,
    draft: _Draft,
    make_subsonic: Callable[[str, str, str, str], SubsonicSetupPort],
) -> None:
    while True:
        url = await io.ask("OpenSubsonic URL", default=draft.subsonic_url)
        default_auth = (
            _AUTH_TOKEN if draft.subsonic_token and not draft.subsonic_password else _AUTH_PASSWORD
        )
        auth_method = await io.select(
            "OpenSubsonic authentication method",
            [_AUTH_PASSWORD, _AUTH_TOKEN],
            default=default_auth,
        )
        if auth_method == _AUTH_PASSWORD:
            user = await io.ask("OpenSubsonic username", default=draft.subsonic_user)
            password = await io.ask(
                "OpenSubsonic password",
                default=draft.subsonic_password or None,
                secret=True,
            )
            token = ""
        else:
            user = ""
            password = ""
            token = await io.ask(
                "OpenSubsonic API token",
                default=draft.subsonic_token or None,
                secret=True,
            )
        client = make_subsonic(url, user, password, token)
        try:
            info = await client.server_info()
            await client.probe()
        except AuthRejected as e:
            io.say(f"OpenSubsonic auth failed: {e}")
            continue
        except ServiceUnavailable as e:
            io.say(f"Can't reach OpenSubsonic: {e}")
            continue

        draft.subsonic_url = url
        draft.subsonic_user = user
        draft.subsonic_password = password
        draft.subsonic_token = token
        io.say(f"OpenSubsonic: ok ({info.server_type} {info.server_version})")
        return


async def _step_quality(io: SetupIO, draft: _Draft) -> None:
    choices: list[str] = []
    label_to_tiers: dict[str, tuple[QualityTier, ...]] = {}
    default_label: str | None = None
    for label, tiers in QUALITY_PRESETS:
        display = f"{label}: [{', '.join(t.value for t in tiers)}]"
        choices.append(display)
        label_to_tiers[display] = tiers
        if tiers == draft.quality:
            default_label = display
    picked = await io.select(
        "Quality preset",
        choices,
        default=default_label or choices[1],
    )
    draft.quality = label_to_tiers[picked]


async def _step_auto_download(io: SetupIO, draft: _Draft) -> None:
    io.say(
        "Hint: queue the top-ranked Candidate (and fallbacks on failure) "
        "without asking for confirmation."
    )
    draft.auto_download = await io.confirm(
        "Auto-download without confirmation?", default=draft.auto_download
    )


def _print_summary(io: SetupIO, draft: _Draft, config_path: Path) -> None:
    io.say("")
    io.say("Summary:")
    io.say(f"  Config file:  {config_path}")
    io.say(f"  slskd:        {draft.slskd_url}")
    io.say(f"  Downloads:    {draft.downloads} (staging: {draft.staging_subdir})")
    ready_display = (
        draft.ready
        if draft.ready is not None
        else (draft.downloads / "ready" if draft.downloads else "ready")
    )
    io.say(f"  Ready folder: {ready_display}")
    if draft.subsonic_token and not draft.subsonic_password:
        io.say(f"  OpenSubsonic: {draft.subsonic_url} (token)")
    else:
        io.say(f"  OpenSubsonic: {draft.subsonic_url} (user: {draft.subsonic_user})")
    io.say(f"  Quality:      [{', '.join(t.value for t in draft.quality)}]")
    io.say(f"  Auto-download: {'yes' if draft.auto_download else 'no'}")


async def _step_advanced(io: SetupIO, draft: _Draft) -> None:
    # Discogs token
    io.say("Hint: optional fallback genre source when MusicBrainz votes are thin.")
    draft.discogs_token = await io.ask(
        "Discogs personal access token (optional)",
        default=draft.discogs_token,
        secret=True,
    )

    # MusicBrainz contact
    io.say("Hint: optional email or URL appended to the MusicBrainz User-Agent.")
    draft.musicbrainz_contact = await io.ask(
        "MusicBrainz User-Agent contact (email or URL, optional)",
        default=draft.musicbrainz_contact,
    )

    # Secrets via env
    io.say("Hint: leave API keys/passwords empty in config.toml and supply them via env vars.")
    draft.secrets_via_env = await io.confirm(
        "Pass secrets by environment variables instead of storing them in the config file?",
        default=draft.secrets_via_env,
    )
    if draft.secrets_via_env:
        io.say(
            "Set SLSKD_API_KEY, OPENSUBSONIC_PASSWORD "
            "(and DISCOGS_TOKEN if used) in your environment."
        )


def _literal(value: str) -> tomlkit.items.String:
    if "'" in value or "\n" in value:
        return tomlkit.string(value)
    return tomlkit.string(value, literal=True)


def _ensure_table(doc: tomlkit.TOMLDocument, key: str) -> Table:
    if key not in doc or not isinstance(doc[key], Table):
        doc[key] = tomlkit.table()
    section = doc[key]
    assert isinstance(section, Table)
    return section


def _write_config(
    path: Path,
    draft: _Draft,
    existing_doc: tomlkit.TOMLDocument | None,
) -> None:
    doc = existing_doc if existing_doc is not None else tomlkit.document()

    doc["auto_download"] = draft.auto_download

    slskd_sec = _ensure_table(doc, "slskd")
    slskd_sec["url"] = draft.slskd_url
    slskd_sec["api_key"] = "" if draft.secrets_via_env else draft.slskd_api_key

    paths_sec = _ensure_table(doc, "paths")
    assert draft.downloads is not None
    paths_sec["slskd_downloads"] = _literal(str(draft.downloads))
    paths_sec["staging_subdir"] = _literal(draft.staging_subdir)
    if draft.ready is not None:
        paths_sec["ready"] = _literal(str(draft.ready))
    elif "ready" in paths_sec:
        del paths_sec["ready"]

    sub_sec = _ensure_table(doc, "opensubsonic")
    sub_sec["url"] = draft.subsonic_url
    use_token = bool(draft.subsonic_token and not draft.subsonic_password)
    if draft.secrets_via_env:
        if use_token:
            for key in ("user", "password"):
                if key in sub_sec:
                    del sub_sec[key]
            sub_sec["token"] = ""
        else:
            sub_sec["user"] = draft.subsonic_user
            sub_sec["password"] = ""
            if "token" in sub_sec:
                del sub_sec["token"]
    elif use_token:
        for key in ("user", "password"):
            if key in sub_sec:
                del sub_sec[key]
        sub_sec["token"] = draft.subsonic_token
    else:
        sub_sec["user"] = draft.subsonic_user
        sub_sec["password"] = draft.subsonic_password
        if "token" in sub_sec:
            del sub_sec["token"]

    dl_sec = _ensure_table(doc, "download")
    arr = tomlkit.array()
    for tier in draft.quality:
        arr.append(tier.value)  # pyright: ignore[reportUnknownMemberType]
    dl_sec["quality"] = arr

    if draft.discogs_token or "discogs" in doc:
        dc_sec = _ensure_table(doc, "discogs")
        dc_sec["token"] = "" if draft.secrets_via_env else draft.discogs_token

    if draft.musicbrainz_contact or "musicbrainz" in doc:
        mb_sec = _ensure_table(doc, "musicbrainz")
        mb_sec["contact"] = draft.musicbrainz_contact

    text = tomlkit.dumps(doc)  # pyright: ignore[reportUnknownMemberType]

    def _validate(temp: Path) -> None:
        loaded = load(temp)
        if isinstance(loaded, ConfigError):
            raise ConfigError(loaded.problem, file=str(path), key=loaded.key)

    atomic_write_0600(
        path,
        text,
        before_replace=None if draft.secrets_via_env else _validate,
    )

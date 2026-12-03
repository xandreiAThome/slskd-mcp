"""Interactive `slskd-mcp setup` wizard."""

from __future__ import annotations

import contextlib
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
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
    Layout,
    QualityTier,
    Release,
    SystemClock,
    TopLevelGenre,
    Track,
)
from slskd_mcp.errors import AuthRejected, ConfigError, ServiceUnavailable
from slskd_mcp.filing import example_paths, suggest_layout
from slskd_mcp.genres import DEFAULT_TABLE
from slskd_mcp.setup._clients import ClientRegistrar, default_register_clients
from slskd_mcp.setup._io import ConsoleIO, SetupIO, atomic_write_0600

SLSKD_API_KEY_DOCS = "https://github.com/slskd/slskd/blob/master/docs/config.md#api-keys"

_SAMPLE_RELEASE = Release(
    id="sample",
    title="OK Computer",
    artist="Radiohead",
    date="1997-05-21",
    country=None,
    release_group_id="sample",
    medium_count=1,
    tracks=(Track(1, 1, "Airbag", None, "sample"),),
    original_date="1997-05-21",
)
_SAMPLE_TOP_GENRE = TopLevelGenre("Rock")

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


def _empty_genres() -> dict[str, list[str]]:
    return {}


@dataclass
class _Draft:
    slskd_url: str = "http://localhost:5030"
    slskd_api_key: str = ""
    downloads: Path | None = None
    staging_subdir: str = "slskd-mcp"
    library: Path | None = None
    subsonic_url: str = "http://localhost:4533"
    subsonic_user: str = ""
    subsonic_password: str = ""
    subsonic_token: str = ""
    layout: Layout = Layout.GENRE_ARTIST_ALBUM_YEAR
    layout_custom_format: str = ""
    quality: tuple[QualityTier, ...] = QUALITY_PRESETS[1][1]
    auto_download: bool = False
    discogs_token: str = ""
    musicbrainz_contact: str = ""
    genres_extra: dict[str, list[str]] = field(default_factory=_empty_genres)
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
        library=Path(cfg.paths.library),
        subsonic_url=cfg.opensubsonic.url,
        subsonic_user=cfg.opensubsonic.user,
        subsonic_password=cfg.opensubsonic.password or "",
        subsonic_token=cfg.opensubsonic.token or "",
        layout=cfg.layout,
        layout_custom_format=cfg.layout_custom.format if cfg.layout_custom else "",
        quality=cfg.download.quality,
        auto_download=cfg.auto_download,
        discogs_token=cfg.discogs.token or "",
        musicbrainz_contact=cfg.musicbrainz.contact or "",
        genres_extra=dict(cfg.genres or {}),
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

    # 1. slskd URL and API key
    slskd = await _step_slskd(active_io, draft, make_slskd)

    # 2. Downloads path (pre-filled from slskd if it exists on this host) + probe
    await _step_downloads(active_io, draft, slskd)

    # 3. staging_subdir (re-probe if changed)
    await _step_staging_subdir(active_io, draft, slskd)

    # 4. Library path (overlap rule enforced)
    _step_library(active_io, draft)

    # 5. OpenSubsonic URL and credentials
    await _step_subsonic(active_io, draft, make_subsonic)

    # 6. Layout with preview of each preset
    await _step_layout(active_io, draft)

    # 7. Quality preset
    _step_quality(active_io, draft)

    # 8. Clients to install into
    registrar(config_path=config_path, is_default_config=is_default_config, io=active_io)

    # Summary & "Change anything?"
    _print_summary(active_io, draft, config_path)
    if active_io.confirm("Change anything?", default=False):
        _step_advanced(active_io, draft)

    _write_config(config_path, draft, existing_doc)
    active_io.say(f"Wrote {config_path} (mode 0600).")
    return 0


async def _step_slskd(
    io: SetupIO,
    draft: _Draft,
    make_slskd: Callable[[str, str], SlskdSetupPort],
) -> SlskdSetupPort:
    while True:
        url = io.ask("slskd URL", default=draft.slskd_url)
        api_key = io.ask(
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

    while True:
        raw = io.ask("Downloads path", default=default_downloads)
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
        raw = io.ask("Staging subdirectory (inside downloads)", default=draft.staging_subdir)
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


def _step_library(io: SetupIO, draft: _Draft) -> None:
    assert draft.downloads is not None
    default_lib = str(draft.library) if draft.library is not None else None
    while True:
        raw = io.ask("Library path", default=default_lib)
        candidate = Path(raw).expanduser()
        if _paths_overlap(candidate, draft.downloads):
            io.say("Library path must not overlap with the downloads path.")
            continue
        draft.library = candidate
        return


async def _step_subsonic(
    io: SetupIO,
    draft: _Draft,
    make_subsonic: Callable[[str, str, str, str], SubsonicSetupPort],
) -> None:
    while True:
        url = io.ask("OpenSubsonic URL", default=draft.subsonic_url)
        user = io.ask(
            "OpenSubsonic username (leave blank to use an API token)",
            default=draft.subsonic_user,
        )
        if user:
            password = io.ask(
                "OpenSubsonic password",
                default=draft.subsonic_password or None,
                secret=True,
            )
            token = ""
        else:
            password = ""
            token = io.ask(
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


async def _step_layout(io: SetupIO, draft: _Draft) -> None:
    presets = Layout.presets()
    io.say("Layout presets (example: Radiohead - OK Computer (1997), Rock):")
    for idx, layout in enumerate(presets, start=1):
        preview = example_paths(layout, _SAMPLE_RELEASE, _SAMPLE_TOP_GENRE)[0]
        io.say(f"  {idx}. {layout.value}: {preview}")
    io.say(f"  {len(presets) + 1}. custom")

    if draft.library is not None and draft.library.is_dir():
        suggestion = await suggest_layout(draft.library, set(DEFAULT_TABLE.keys()))
        if suggestion is not None:
            io.say(f"  Suggested from your Library: {suggestion.layout.value}")

    default_choice = (
        str(len(presets) + 1)
        if draft.layout is Layout.CUSTOM
        else str(presets.index(draft.layout) + 1)
    )
    while True:
        raw = io.ask("Choose layout (1-5)", default=default_choice)
        if raw.isdigit():
            num = int(raw)
            if 1 <= num <= len(presets):
                draft.layout = presets[num - 1]
                return
            if num == len(presets) + 1:
                while True:
                    fmt = io.ask(
                        "Custom beets path format",
                        default=draft.layout_custom_format or None,
                    )
                    try:
                        preview = example_paths(
                            Layout.CUSTOM, _SAMPLE_RELEASE, _SAMPLE_TOP_GENRE, custom_format=fmt
                        )[0]
                    except ValueError as e:
                        io.say(f"Invalid format: {e}")
                        continue
                    io.say(f"  Preview: {preview}")
                    draft.layout = Layout.CUSTOM
                    draft.layout_custom_format = fmt
                    return
        io.say("Enter a number from 1 to 5.")


def _step_quality(io: SetupIO, draft: _Draft) -> None:
    io.say("Quality presets:")
    default_idx = 2
    for idx, (label, tiers) in enumerate(QUALITY_PRESETS, start=1):
        io.say(f"  {idx}. {label}: [{', '.join(t.value for t in tiers)}]")
        if tiers == draft.quality:
            default_idx = idx
    while True:
        raw = io.ask("Choose quality preset (1-4)", default=str(default_idx))
        if raw.isdigit():
            num = int(raw)
            if 1 <= num <= len(QUALITY_PRESETS):
                draft.quality = QUALITY_PRESETS[num - 1][1]
                return
        io.say("Enter a number from 1 to 4.")


def _print_summary(io: SetupIO, draft: _Draft, config_path: Path) -> None:
    io.say("")
    io.say("Summary:")
    io.say(f"  Config file:  {config_path}")
    io.say(f"  slskd:        {draft.slskd_url}")
    io.say(f"  Downloads:    {draft.downloads} (staging: {draft.staging_subdir})")
    io.say(f"  Library:      {draft.library}")
    if draft.subsonic_token and not draft.subsonic_password:
        io.say(f"  OpenSubsonic: {draft.subsonic_url} (token)")
    else:
        io.say(f"  OpenSubsonic: {draft.subsonic_url} (user: {draft.subsonic_user})")
    io.say(f"  Layout:       {draft.layout.value}")
    io.say(f"  Quality:      [{', '.join(t.value for t in draft.quality)}]")


def _step_advanced(io: SetupIO, draft: _Draft) -> None:
    # Genres
    raw_genre = io.ask(
        "Extra genre mapping (e.g. 'shoegaze=Rock', blank to skip)",
        default="",
    )
    if raw_genre and "=" in raw_genre:
        sub, _, top = raw_genre.partition("=")
        if sub.strip() and top.strip():
            if not draft.genres_extra:
                draft.genres_extra = {k: list(v) for k, v in DEFAULT_TABLE.items()}
            subs = draft.genres_extra.setdefault(top.strip(), [])
            if sub.strip() not in subs:
                subs.append(sub.strip())

    # auto_download
    draft.auto_download = io.confirm("Auto-download clear winners?", default=draft.auto_download)

    # Discogs token
    draft.discogs_token = io.ask(
        "Discogs personal access token (optional)",
        default=draft.discogs_token,
        secret=True,
    )

    # MusicBrainz contact
    draft.musicbrainz_contact = io.ask(
        "MusicBrainz User-Agent contact (email or URL, optional)",
        default=draft.musicbrainz_contact,
    )

    # Secrets via env
    draft.secrets_via_env = io.confirm(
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

    doc["layout"] = _literal(draft.layout.value)
    doc["auto_download"] = draft.auto_download

    slskd_sec = _ensure_table(doc, "slskd")
    slskd_sec["url"] = draft.slskd_url
    slskd_sec["api_key"] = "" if draft.secrets_via_env else draft.slskd_api_key

    paths_sec = _ensure_table(doc, "paths")
    assert draft.downloads is not None
    assert draft.library is not None
    paths_sec["slskd_downloads"] = _literal(str(draft.downloads))
    paths_sec["staging_subdir"] = _literal(draft.staging_subdir)
    paths_sec["library"] = _literal(str(draft.library))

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

    if draft.layout is Layout.CUSTOM and draft.layout_custom_format:
        lc_sec = _ensure_table(doc, "layout_custom")
        lc_sec["format"] = _literal(draft.layout_custom_format)

    if draft.discogs_token or "discogs" in doc:
        dc_sec = _ensure_table(doc, "discogs")
        dc_sec["token"] = "" if draft.secrets_via_env else draft.discogs_token

    if draft.musicbrainz_contact or "musicbrainz" in doc:
        mb_sec = _ensure_table(doc, "musicbrainz")
        mb_sec["contact"] = draft.musicbrainz_contact

    if draft.genres_extra:
        g_sec = _ensure_table(doc, "genres")
        for k, v in draft.genres_extra.items():
            g_sec[k] = v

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

"""preview_layout: render each Layout, suggest one from the Library, and apply a choice."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import anyio

from slskd_mcp.config import Config, write_layout
from slskd_mcp.domain import Layout, Release, TopLevelGenre, Track
from slskd_mcp.errors import ConfigError, InvalidArguments, SlskdMcpError
from slskd_mcp.filing import beets_export, example_paths, suggest_layout
from slskd_mcp.flow._results import LayoutPreview, RenderedLayout, SuggestedLayout
from slskd_mcp.genres import DEFAULT_TABLE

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
"""What each Layout is rendered against: the spec's own example."""
_SAMPLE_TOP_GENRE = TopLevelGenre("Rock")


async def preview_layout(
    reload: Callable[[], Config],
    config_path: Path | None,
    *,
    preset: Layout | None = None,
    custom: str | None = None,
    apply: bool = False,
) -> LayoutPreview:
    """Render every preset (and `custom`, when given) against the sample Release, suggest a
    Layout from the Library's top two folder levels (and, for a genre-first Library, its
    Release folders), and export the beets config for the
    chosen Layout (or the current one when none is chosen).

    With `apply`, the choice is rendered first and written to the config at `config_path`
    only when it renders; `reload` then returns the config as it now is.
    """
    if preset is not None and custom is not None:
        raise InvalidArguments("pass a preset or a custom format, not both")
    chosen = None
    if preset is not None or custom is not None:
        try:
            chosen = _render(preset or Layout.CUSTOM, custom)
        except ValueError as e:
            raise InvalidArguments(f"custom: {e}") from e
    if apply:
        if chosen is None:
            raise InvalidArguments("apply needs a preset or a custom format")
        if config_path is None:
            raise SlskdMcpError("the config isn't a file here, so it can't be written")
        await anyio.to_thread.run_sync(
            write_layout, config_path, chosen.layout, chosen.custom_format
        )
    config = reload()
    current_format = config.layout_custom.format if config.layout_custom else None
    try:
        current = _render(config.layout, current_format)
    except ValueError as e:
        file = str(config_path) if config_path else None
        raise ConfigError(str(e), file=file, key="layout_custom.format") from e
    top_genres = config.genres if config.genres is not None else DEFAULT_TABLE
    suggested = await suggest_layout(config.library, top_genres)
    suggestion = None
    if suggested is not None:
        rendered = _render(suggested.layout, suggested.custom_format)
        suggestion = SuggestedLayout(
            rendered.layout, rendered.custom_format, rendered.example_paths, suggested.reason
        )
    exported = chosen or current
    return LayoutPreview(
        presets=tuple(_render(p) for p in Layout.presets()),
        custom=chosen if custom is not None else None,
        current=current,
        suggestion=suggestion,
        beets_config=beets_export(exported.layout, exported.custom_format),
        applied=apply,
    )


def _render(layout: Layout, custom_format: str | None = None) -> RenderedLayout:
    """Raises ValueError when a `custom` format doesn't render."""
    fmt = custom_format if layout is Layout.CUSTOM else None
    paths = example_paths(layout, _SAMPLE_RELEASE, _SAMPLE_TOP_GENRE, fmt)
    return RenderedLayout(layout, fmt, paths)

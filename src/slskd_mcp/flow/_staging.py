"""Staging-folder paths: whether a folder is there, best-effort removal, and its leftover note."""

from __future__ import annotations

import logging
import os
import shutil
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

from slskd_mcp.flow._results import FilingNote

_log = logging.getLogger(__name__)


def staging_dir_exists(folder: Path) -> bool:
    """Whether `folder` exists as a directory, revalidating its parent on NFS if it appears
    absent."""
    if folder.is_dir():
        return True
    # On NFS, an earlier lookup can cache a negative dentry for `folder` (often for
    # `acdirmin=30s`). Reading `folder.parent` triggers close-to-open revalidation so a
    # newly created subfolder becomes visible immediately.
    with suppress(OSError):
        os.listdir(folder.parent)
    return folder.is_dir()


def prune_empty_ancestors(folder: Path, staging_root: Path) -> None:
    """Remove empty parent directories of `folder` up to, but never including, `staging_root`."""
    root = Path(os.path.normpath(os.path.abspath(staging_root)))
    curr = Path(os.path.normpath(os.path.abspath(folder))).parent
    while curr != root and curr.is_relative_to(root):
        try:
            curr.rmdir()
        except OSError:
            break
        curr = curr.parent


def staging_leftover_notes(leftover: Path | None) -> tuple[FilingNote, ...]:
    if leftover is None:
        return ()
    return (
        FilingNote(
            "staging-leftover",
            f"Staging folder {leftover} could not be removed; delete it by hand.",
            (leftover,),
        ),
    )


def remove_staging_dir(folder: Path, *, staging_root: Path) -> tuple[Path | None, Path | None]:
    """Best-effort removal of `folder` (revalidating on NFS) plus empty ancestor pruning.
    Never raises `OSError`. Returns `(deleted, leftover)`."""
    if not staging_dir_exists(folder):
        prune_empty_ancestors(folder, staging_root)
        return None, None
    root_missing = False
    failed = False

    def _on_error(_func: Callable[..., object], path: str, exc: BaseException) -> None:
        nonlocal root_missing, failed
        if isinstance(exc, FileNotFoundError):
            if Path(path) == folder:
                root_missing = True
            return
        if isinstance(exc, OSError):
            failed = True
            _log.warning("could not remove staging path %s: %s", path, exc)
            return
        raise exc

    try:
        shutil.rmtree(folder, onexc=_on_error)
    except OSError as exc:
        failed = True
        _log.warning("could not remove staging folder %s: %s", folder, exc)

    if failed:
        return None, folder
    prune_empty_ancestors(folder, staging_root)
    return (None, None) if root_missing else (folder, None)

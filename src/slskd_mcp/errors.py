"""The error hierarchy. One subclass per case that callers handle differently."""

from __future__ import annotations

from pathlib import Path


class SlskdMcpError(Exception):
    """Base for every error slskd-mcp raises on purpose."""


class ConfigError(SlskdMcpError):
    def __init__(self, problem: str, *, file: str | None = None, key: str | None = None) -> None:
        super().__init__(problem)
        self.problem = problem
        self.file = file
        self.key = key


class ServiceUnavailable(SlskdMcpError):
    """A service could not be reached, or kept answering 'busy'."""

    def __init__(self, service: str, detail: str) -> None:
        super().__init__(f"{service}: {detail}")
        self.service = service
        self.detail = detail


class AuthRejected(SlskdMcpError):
    """A service refused our credentials, or they lack a needed role."""

    def __init__(self, service: str, detail: str) -> None:
        super().__init__(f"{service}: {detail}")
        self.service = service
        self.detail = detail


class InvalidArguments(SlskdMcpError):
    """A tool's arguments don't fit together, or ask for something the tool doesn't do."""


class NotFound(SlskdMcpError):
    """Something the caller can't continue without doesn't exist."""


class FilingFailed(SlskdMcpError):
    """beets could not copy or tag a Download's files into the Library.

    The import is undone, so the Staging folder can be filed again. `leftovers` lists what the
    undo itself could not remove; while any are left, filing again would collide with them.
    """

    def __init__(self, message: str, *, leftovers: tuple[Path, ...] = ()) -> None:
        super().__init__(message)
        self.leftovers = leftovers


class LearnedGenresUnreadable(SlskdMcpError):
    """The learned-mappings file can't be read; its mappings are not used, and it is left
    alone."""


class LearnedGenresTooNew(LearnedGenresUnreadable):
    """The learned-mappings file has a `version` this build doesn't know: a newer slskd-mcp
    wrote it."""

    def __init__(self, version: object) -> None:
        super().__init__(
            f"the learned genre mappings were written by a newer slskd-mcp (version {version}); "
            "they are not used, and the file is left alone"
        )
        self.version = version


class StateTooNew(SlskdMcpError):
    """state.db is at an Alembic revision this build doesn't know: a newer slskd-mcp wrote it."""

    def __init__(self, revision: str) -> None:
        super().__init__(
            f"state.db was written by a newer slskd-mcp (revision {revision}); "
            "upgrade, or restore a backup"
        )
        self.revision = revision

"""The error hierarchy. One subclass per case that callers handle differently."""

from __future__ import annotations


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


class NotFound(SlskdMcpError):
    """Something the caller can't continue without doesn't exist."""


class FilingFailed(SlskdMcpError):
    """beets could not move or tag a Download's files into the Library."""

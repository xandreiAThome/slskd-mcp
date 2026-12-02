"""Shared httpx setup: User-Agent, timeouts, a request throttle and 503 backoff."""

from __future__ import annotations

import anyio
import httpx

from slskd_mcp.domain import Clock

PROJECT_URL = "https://github.com/xandreiAThome/slskd-mcp"
TIMEOUT = httpx.Timeout(30.0, connect=10.0)


def version() -> str:
    from importlib.metadata import PackageNotFoundError
    from importlib.metadata import version as package_version

    try:
        return package_version("slskd-mcp")
    except PackageNotFoundError:
        return "0.0.0"


def user_agent(contact: str = "") -> str:
    agent = f"slskd-mcp/{version()} ( {PROJECT_URL} )"
    return f"{agent} {contact}" if contact else agent


def async_client(
    base_url: str,
    *,
    headers: dict[str, str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=base_url,
        headers={"User-Agent": user_agent(), **(headers or {})},
        timeout=TIMEOUT,
        transport=transport,
    )


class Throttle:
    """Serializes requests and keeps at least `interval` seconds between their starts."""

    def __init__(self, clock: Clock, interval: float) -> None:
        self._clock = clock
        self._interval = interval
        self._lock = anyio.Lock()
        self._last: float | None = None

    async def wait_turn(self, extra_delay: float = 0.0) -> None:
        """Wait until this caller may send. Call while holding `lock`."""
        if self._last is not None:
            ready_at = self._last + max(self._interval, extra_delay)
            delay = ready_at - self._clock.monotonic()
            if delay > 0:
                await self._clock.sleep(delay)
        self._last = self._clock.monotonic()

    @property
    def lock(self) -> anyio.Lock:
        return self._lock


def backoff_delays(first: float, attempts: int) -> list[float]:
    """Exponential delays between retries: first, 2*first, 4*first…"""
    return [first * 2**i for i in range(attempts)]

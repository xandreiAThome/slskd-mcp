"""A settable clock: `sleep` advances time instantly."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta


class FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self.t = 1000.0
        self.start = start or datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
        self.sleeps: list[float] = []
        self._due: list[tuple[float, Callable[[], None]]] = []

    def monotonic(self) -> float:
        return self.t

    def now(self) -> datetime:
        return self.start + timedelta(seconds=self.t - 1000.0)

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.advance(max(seconds, 0.0))

    def advance(self, seconds: float) -> None:
        self.t += seconds
        for when, action in [(w, a) for w, a in self._due if w <= self.t]:
            self._due.remove((when, action))
            action()

    def at(self, monotonic: float, action: Callable[[], None]) -> None:
        """Run `action` once time reaches `monotonic`, as something outside would happen."""
        self._due.append((monotonic, action))

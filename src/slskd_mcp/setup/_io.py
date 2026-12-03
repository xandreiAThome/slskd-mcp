"""Interactive console I/O protocol for `slskd-mcp setup`."""

from __future__ import annotations

import getpass
from typing import Protocol


class SetupIO(Protocol):
    def ask(self, prompt: str, *, default: str | None = None, secret: bool = False) -> str: ...

    def confirm(self, prompt: str, *, default: bool = False) -> bool: ...

    def say(self, text: str) -> None: ...


class ConsoleIO:
    """Default stdin/stdout + getpass implementation of `SetupIO`."""

    def ask(self, prompt: str, *, default: str | None = None, secret: bool = False) -> str:
        if default is not None and not secret:
            label = f"{prompt} [{default}]: "
        elif default is not None and secret:
            label = f"{prompt} [keep current]: "
        else:
            label = f"{prompt}: "
        raw = getpass.getpass(label) if secret else input(label)
        stripped = raw.strip()
        if not stripped and default is not None:
            return default
        return stripped

    def confirm(self, prompt: str, *, default: bool = False) -> bool:
        hint = "Y/n" if default else "y/N"
        while True:
            raw = input(f"{prompt} [{hint}]: ").strip().lower()
            if not raw:
                return default
            if raw in {"y", "yes"}:
                return True
            if raw in {"n", "no"}:
                return False
            self.say("Please answer y or n.")

    def say(self, text: str) -> None:
        print(text)

"""Interactive console I/O protocol for `slskd-mcp setup`."""

from __future__ import annotations

import contextlib
import getpass
import os
import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol, cast

import questionary


def _read_line(prompt: str) -> str:
    return input(prompt)


def _label(prompt: str) -> str:
    return prompt if prompt.endswith((":", "?")) else f"{prompt}:"


async def _ask_questionary(question: questionary.Question) -> Any:
    result: Any = await question.unsafe_ask_async()
    if result is None:
        raise KeyboardInterrupt
    return result


class SetupIO(Protocol):
    async def ask(
        self, prompt: str, *, default: str | None = None, secret: bool = False
    ) -> str: ...

    async def confirm(self, prompt: str, *, default: bool = False) -> bool: ...

    async def select(
        self, prompt: str, choices: Sequence[str], *, default: str | None = None
    ) -> str: ...

    async def checkbox(
        self,
        prompt: str,
        choices: Sequence[str],
        *,
        default: Sequence[str] = (),
    ) -> list[str]: ...

    async def path(
        self,
        prompt: str,
        *,
        default: str | None = None,
        only_directories: bool = True,
    ) -> str: ...

    def say(self, text: str) -> None: ...


class ConsoleIO:
    """Interactive `questionary` (TTY) + plain stdin/stdout fallback implementation of `SetupIO`."""

    def __init__(self, *, interactive: bool | None = None) -> None:
        self._interactive = interactive

    def _is_interactive(self) -> bool:
        if self._interactive is not None:
            return self._interactive
        return bool(sys.stdin.isatty() and sys.stdout.isatty())

    async def ask(self, prompt: str, *, default: str | None = None, secret: bool = False) -> str:
        if self._is_interactive():
            if secret:
                label = f"{prompt} (leave blank to keep current)" if default else prompt
                raw_q = cast(str, await _ask_questionary(questionary.password(_label(label))))
            else:
                raw_q = cast(
                    str,
                    await _ask_questionary(questionary.text(_label(prompt), default=default or "")),
                )
            stripped = raw_q.strip()
            if not stripped and default is not None:
                return default
            return stripped

        if default is not None and not secret:
            label = f"{prompt} [{default}]: "
        elif default is not None and secret:
            label = f"{prompt} [keep current]: "
        else:
            label = f"{prompt}: "
        raw = getpass.getpass(label) if secret else _read_line(label)
        stripped = raw.strip()
        if not stripped and default is not None:
            return default
        return stripped

    async def confirm(self, prompt: str, *, default: bool = False) -> bool:
        if self._is_interactive():
            return cast(bool, await _ask_questionary(questionary.confirm(prompt, default=default)))

        hint = "Y/n" if default else "y/N"
        while True:
            raw = _read_line(f"{prompt} [{hint}]: ").strip().lower()
            if not raw:
                return default
            if raw in {"y", "yes"}:
                return True
            if raw in {"n", "no"}:
                return False
            self.say("Please answer y or n.")

    async def select(
        self, prompt: str, choices: Sequence[str], *, default: str | None = None
    ) -> str:
        items = list(choices)
        if not items:
            raise ValueError("select() requires at least one choice")

        if self._is_interactive():
            q_default = default if default in items else items[0]
            return cast(
                str,
                await _ask_questionary(
                    questionary.select(_label(prompt), choices=items, default=q_default)
                ),
            )

        self.say(prompt)
        default_idx = items.index(default) + 1 if default in items else 1
        for idx, choice in enumerate(items, start=1):
            self.say(f"  {idx}. {choice}")
        while True:
            raw = _read_line(f"Choose (1-{len(items)}) [{default_idx}]: ").strip()
            if not raw:
                return items[default_idx - 1]
            if raw.isdigit():
                num = int(raw)
                if 1 <= num <= len(items):
                    return items[num - 1]
            if raw in items:
                return raw
            self.say(f"Enter a number from 1 to {len(items)}.")

    async def checkbox(
        self,
        prompt: str,
        choices: Sequence[str],
        *,
        default: Sequence[str] = (),
    ) -> list[str]:
        items = list(choices)
        if not items:
            return []
        default_set = set(default)

        if self._is_interactive():
            q_choices = [
                questionary.Choice(title=item, value=item, checked=item in default_set)
                for item in items
            ]
            return cast(
                list[str],
                await _ask_questionary(questionary.checkbox(_label(prompt), choices=q_choices)),
            )

        self.say(prompt)
        for idx, choice in enumerate(items, start=1):
            mark = "x" if choice in default_set else " "
            self.say(f"  {idx}. [{mark}] {choice}")
        while True:
            raw = _read_line(
                "Enter comma-separated numbers (Enter to keep checked, 'none' for none): "
            ).strip()
            if not raw:
                return [c for c in items if c in default_set]
            if raw.lower() == "none":
                return []
            parts = [p.strip() for p in raw.split(",") if p.strip()]
            if parts and all(p.isdigit() and 1 <= int(p) <= len(items) for p in parts):
                seen: set[int] = set()
                selected: list[str] = []
                for p in parts:
                    idx = int(p)
                    if idx not in seen:
                        seen.add(idx)
                        selected.append(items[idx - 1])
                return selected
            self.say(f"Enter numbers between 1 and {len(items)}, separated by commas.")

    async def path(
        self,
        prompt: str,
        *,
        default: str | None = None,
        only_directories: bool = True,
    ) -> str:
        if self._is_interactive():
            result = cast(
                str,
                await _ask_questionary(
                    questionary.path(
                        _label(prompt),
                        default=default or "",
                        only_directories=only_directories,
                    )
                ),
            )
            stripped = result.strip()
            if not stripped and default is not None:
                return default
            return stripped

        return await self.ask(prompt, default=default)

    def say(self, text: str) -> None:
        print(text)


def atomic_write_0600(
    path: Path,
    text: str,
    *,
    before_replace: Callable[[Path], None] | None = None,
) -> None:
    """Atomically write `text` to `path` with mode 0600, running optional validation first."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(text)
        os.chmod(temp, 0o600)
        if before_replace is not None:
            before_replace(temp)
        os.replace(temp, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            temp.unlink()

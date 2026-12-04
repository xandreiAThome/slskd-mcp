"""In-memory `SetupIO` fake for `slskd-mcp setup` tests."""

from __future__ import annotations

from collections.abc import Sequence


class FakeSetupIO:
    """Scripted answers and captured output for `slskd_mcp.setup` tests."""

    def __init__(
        self,
        answers: list[str] | None = None,
        confirms: list[bool] | None = None,
        *,
        selects: list[str] | None = None,
        checkboxes: list[list[str]] | None = None,
        paths: list[str] | None = None,
        cancel_at: int | None = None,
    ) -> None:
        self._answers = list(answers or [])
        self._confirms = list(confirms or [])
        self._selects = list(selects or [])
        self._checkboxes = [list(c) for c in (checkboxes or [])]
        self._paths = list(paths) if paths is not None else None
        self._cancel_at = cancel_at
        self.prompts: list[str] = []
        self.lines: list[str] = []

    def _record_prompt(self, prompt: str) -> None:
        self.prompts.append(prompt)
        if self._cancel_at is not None and len(self.prompts) == self._cancel_at:
            raise KeyboardInterrupt

    async def ask(self, prompt: str, *, default: str | None = None, secret: bool = False) -> str:
        del secret
        self._record_prompt(prompt)
        if not self._answers:
            if default is not None:
                return default
            raise AssertionError(f"No scripted answer left for prompt: {prompt!r}")
        raw = self._answers.pop(0)
        if raw == "" and default is not None:
            return default
        return raw

    async def confirm(self, prompt: str, *, default: bool = False) -> bool:
        self._record_prompt(prompt)
        if not self._confirms:
            return default
        return self._confirms.pop(0)

    async def select(
        self, prompt: str, choices: Sequence[str], *, default: str | None = None
    ) -> str:
        self._record_prompt(prompt)
        if not self._selects:
            if default is not None:
                return default
            return choices[0]
        raw = self._selects.pop(0)
        if raw == "" and default is not None:
            return default
        if raw in choices:
            return raw
        # Allow matching by prefix or substring for convenience in tests? Better exact match!
        raise AssertionError(f"Scripted select {raw!r} not in choices {list(choices)!r}")

    async def checkbox(
        self,
        prompt: str,
        choices: Sequence[str],
        *,
        default: Sequence[str] = (),
    ) -> list[str]:
        self._record_prompt(prompt)
        if not self._checkboxes:
            return list(default)
        picked = self._checkboxes.pop(0)
        for item in picked:
            if item not in choices:
                raise AssertionError(
                    f"Scripted checkbox item {item!r} not in choices {list(choices)!r}"
                )
        return picked

    async def path(
        self,
        prompt: str,
        *,
        default: str | None = None,
        only_directories: bool = True,
    ) -> str:
        del only_directories
        if self._paths is None:
            return await self.ask(prompt, default=default)
        self._record_prompt(prompt)
        if not self._paths:
            if default is not None:
                return default
            raise AssertionError(f"No scripted path left for prompt: {prompt!r}")
        raw = self._paths.pop(0)
        if raw == "" and default is not None:
            return default
        return raw

    def say(self, text: str) -> None:
        self.lines.append(text)

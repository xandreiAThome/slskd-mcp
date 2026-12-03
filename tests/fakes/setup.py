"""In-memory `SetupIO` fake for `slskd-mcp setup` tests."""

from __future__ import annotations


class FakeSetupIO:
    """Scripted answers and captured output for `slskd_mcp.setup` tests."""

    def __init__(
        self,
        answers: list[str] | None = None,
        confirms: list[bool] | None = None,
    ) -> None:
        self._answers = list(answers or [])
        self._confirms = list(confirms or [])
        self.prompts: list[str] = []
        self.lines: list[str] = []

    def ask(self, prompt: str, *, default: str | None = None, secret: bool = False) -> str:
        del secret
        self.prompts.append(prompt)
        if not self._answers:
            if default is not None:
                return default
            raise AssertionError(f"No scripted answer left for prompt: {prompt!r}")
        raw = self._answers.pop(0)
        if raw == "" and default is not None:
            return default
        return raw

    def confirm(self, prompt: str, *, default: bool = False) -> bool:
        self.prompts.append(prompt)
        if not self._confirms:
            return default
        return self._confirms.pop(0)

    def say(self, text: str) -> None:
        self.lines.append(text)

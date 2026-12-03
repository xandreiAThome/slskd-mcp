from __future__ import annotations

import pytest

from tests.fakes.config import CONFIG_ENV


@pytest.fixture(autouse=True)
def no_config_env(monkeypatch: pytest.MonkeyPatch):
    """Secrets or a config path in the developer's env must not reach a test's config."""
    for env in CONFIG_ENV:
        monkeypatch.delenv(env, raising=False)

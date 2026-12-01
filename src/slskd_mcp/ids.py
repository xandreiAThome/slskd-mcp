"""Short prefixed IDs: `dl-` Downloads, `fl-` Flags, `un-` Unavailables, `c-` choices."""

from __future__ import annotations

import secrets
from typing import Literal

Prefix = Literal["dl", "fl", "un", "c"]

_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"  # no 0/o, 1/l


def new_id(prefix: Prefix) -> str:
    return f"{prefix}-" + "".join(secrets.choice(_ALPHABET) for _ in range(6))

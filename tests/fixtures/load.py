from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent


def fixture(service: str, name: str) -> Any:
    return json.loads((ROOT / service / f"{name}.json").read_text())

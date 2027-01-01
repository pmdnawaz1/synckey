"""Bundled default catalog data (providers, models/tiers/prices, protocols).

Python modules load defaults from these JSON files instead of hardcoding
provider lists, quirks, model regexes, prices, or protocol constants.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

_CATALOG_DIR = Path(__file__).parent


def _read_json(name: str) -> Any:
    path = _CATALOG_DIR / name
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def load_providers_seed() -> list[dict[str, Any]]:
    data = _read_json("providers.json")
    return list(data.get("providers", []))


@lru_cache(maxsize=1)
def load_models_seed() -> dict[str, Any]:
    return dict(_read_json("models.json"))


@lru_cache(maxsize=1)
def load_protocols_seed() -> dict[str, Any]:
    return dict(_read_json("protocols.json"))

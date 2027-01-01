"""Model tier catalog, pricing, and tier-floored fallback logic.

Tiers:
    FRONTIER (4)  best quality, most expensive (Opus, GPT-5, o3)
    HIGH     (3)  capable, premium (Sonnet, GPT-4o, o1)
    MID      (2)  fast, affordable (Haiku, GPT-4o-mini, Flash, 70b)
    LOW      (1)  budget, high-volume (8b, Gemma, Qwen)

A request for a frontier model will never fall back below FRONTIER unless the
caller explicitly sets X-Quality-Floor: high (or lower). This is the Opus ->
GPT-5 guarantee, never Opus -> oss-llama.
"""

from __future__ import annotations

import re

from .catalog import load_models_seed

FRONTIER = 4
HIGH     = 3
MID      = 2
LOW      = 1

TIER_NAMES = {FRONTIER: "frontier", HIGH: "high", MID: "mid", LOW: "low"}
TIER_BY_NAME = {v: k for k, v in TIER_NAMES.items()}

_MODELS_SEED = load_models_seed()

# Loaded from catalog/models.json (checked in order; more-specific patterns first).
_PATTERNS: list[tuple[re.Pattern, int]] = [
    (re.compile(pattern, re.I), TIER_BY_NAME[tier_name])
    for pattern, tier_name in _MODELS_SEED.get("tiers", [])
    if tier_name in TIER_BY_NAME
]

# Loaded from catalog/models.json (input $/M tokens, output $/M tokens).
_PRICES: list[tuple[re.Pattern, tuple[float, float]]] = [
    (re.compile(pattern, re.I), (float(pair[0]), float(pair[1])))
    for pattern, pair in _MODELS_SEED.get("prices", [])
    if isinstance(pair, list) and len(pair) == 2
]

# User-configurable overrides; set by load_overrides().
_tier_overrides: dict[str, int] = {}
_price_overrides: dict[str, tuple[float, float]] = {}


def load_overrides(tiers: dict[str, str], prices: dict[str, list]) -> None:
    """Load user-defined tier and price overrides from config."""
    next_tiers = {}
    next_prices = {}
    for model, tier_name in tiers.items():
        t = TIER_BY_NAME.get(tier_name.lower())
        if t is not None:
            next_tiers[model.lower()] = t
    for model, pair in prices.items():
        if len(pair) == 2:
            next_prices[model.lower()] = (float(pair[0]), float(pair[1]))
    _tier_overrides.clear()
    _tier_overrides.update(next_tiers)
    _price_overrides.clear()
    _price_overrides.update(next_prices)


_catalog = {}
_derived = {}


def load_catalog(prices, derive=False):
    _catalog.clear()
    _derived.clear()
    for model, pair in prices.items():
        _catalog[model.lower()] = tuple(pair)
        if derive:
            output = pair[1]
            _derived[model.lower()] = FRONTIER if output >= 15 else HIGH if output >= 4 else MID if output >= 1 else LOW


def exact_price(model):
    key = model.lower()
    return _price_overrides.get(key) or _catalog.get(key)


def model_tier(model: str) -> int | None:
    """Return the capability tier for a model name, or None if unknown."""
    tier, _ = model_tier_info(model)
    return tier


def model_tier_info(model: str) -> tuple[int | None, str]:
    """Return (tier, source) where source is manual | catalog | auto | unknown."""
    key = model.lower()
    if key in _tier_overrides:
        return _tier_overrides[key], "manual"
    if key in _derived:
        return _derived[key], "catalog"
    for rx, tier in _PATTERNS:
        if rx.search(model):
            return tier, "auto"
    return None, "unknown"


def model_price(model: str) -> tuple[float, float] | None:
    """Return (input, output) price in $/M tokens, or None if unknown."""
    price, _ = model_price_info(model)
    return price


def model_price_info(model: str) -> tuple[tuple[float, float] | None, str]:
    """Return ((input, output), source) where source is manual | catalog | auto | unknown."""
    key = model.lower()
    if key in _price_overrides:
        return _price_overrides[key], "manual"
    if key in _catalog:
        return _catalog[key], "catalog"
    for rx, price in _PRICES:
        if rx.search(model):
            return price, "auto"
    return None, "unknown"


def cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float | None:
    """Compute cost in USD for a completed request, or None if price unknown."""
    price = model_price(model)
    if price is None:
        return None
    return (prompt_tokens * price[0] + completion_tokens * price[1]) / 1_000_000

"""Optional pricing discovery and provider ordering using local observations."""

import logging
import math
import time

import httpx

from .catalog import load_protocols_seed
from .tiers import load_catalog, model_price

CATALOG_URL = str(load_protocols_seed().get("sources", {}).get("openrouter_catalog", "https://openrouter.ai/api/v1/models"))


def parse_catalog(payload):
    prices = {}
    for row in payload.get("data", []):
        try:
            model = row["id"]
            pair = [float(row["pricing"][field]) * 1_000_000 for field in ("prompt", "completion")]
            if isinstance(model, str) and model and all(math.isfinite(x) and x >= 0 for x in pair):
                prices[model.lower()] = pair
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    if not prices:
        raise ValueError("No usable catalog prices")
    return prices


async def update_catalog(ctx):
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.get(CATALOG_URL)
            response.raise_for_status()
            prices = parse_catalog(response.json())
        ctx.db.set_json("catalog", {"ts": time.time(), "prices": prices})
        load_catalog(prices, ctx.settings.price_tiers)
        ctx.router._rebuild_tier_index()
        return len(prices)
    except (ValueError, TypeError, AttributeError, httpx.HTTPError) as exc:
        logging.getLogger(__name__).warning("Keeping cached prices (%s)", type(exc).__name__)
        return 0


def provider_stats(db):
    rows = db.conn.execute(
        "SELECT provider, count(*) requests, avg(latency_ms) latency, "
        "avg(CASE WHEN status_code>=400 OR error IS NOT NULL THEN 1.0 ELSE 0 END) error_rate "
        "FROM (SELECT * FROM usage ORDER BY id DESC LIMIT 1000) GROUP BY provider"
    )
    return {r["provider"]: dict(r) for r in rows}


def ordered(ctx, model, providers):
    strategy = ctx.settings.strategy
    if strategy == "priority" or len(providers) < 2:
        return providers
    stats = provider_stats(ctx.db) if strategy != "cost" else {}

    def score(provider):
        if strategy == "cost":
            pair = provider_price(model, provider)
            return sum(pair) if pair else math.inf
        row = stats.get(provider)
        if not row:
            return math.inf
        if strategy == "latency":
            return row["latency"] or math.inf
        return row["error_rate"]

    return sorted(providers, key=score)


def provider_price(model, provider):
    from .tiers import exact_price
    return exact_price(f"{provider}/{model}") or model_price(model)


def charge(model, provider, prompt, completion):
    pair = provider_price(model, provider)
    return None if not pair else (pair[0] * prompt + pair[1] * completion) / 1_000_000

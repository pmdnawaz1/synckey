"""Watch local routing preferences independently of upstream model discovery."""

import asyncio
import logging
import time
from dataclasses import replace

from .config import Settings
from .tiers import TIER_BY_NAME, load_overrides

log = logging.getLogger(__name__)
POLL_SECONDS = 2
REFRESH_SECONDS = 45 * 60

# Keep transport, authentication and worker configuration fixed until restart.
LIVE_FIELDS = (
    "provider_priority", "cross_provider_fallback", "max_retries", "default_cooldown",
    "tier_fallback_enabled", "deep_cooling_threshold", "tier_overrides", "price_overrides",
)


class Refresh:
    def __init__(self, ctx):
        self.ctx = ctx
        self.keys = self.key_ids()
        self.applied = None
        self.error = None
        self.task = None
        self.next_refresh = time.monotonic() + max(0, REFRESH_SECONDS - ctx.router.index_age())

    def key_ids(self):
        return tuple(row[0] for row in self.ctx.db.conn.execute(
            "SELECT id FROM keys WHERE enabled=1 ORDER BY id"
        ))

    def apply(self, settings):
        ctx = self.ctx
        router = ctx.router
        fields = {name: getattr(settings, name) for name in LIVE_FIELDS}
        overrides = ctx.prefs.tier_overrides()
        snapshot = (fields, overrides, ctx.prefs.aliases(), ctx.prefs.global_default(),
                    ctx.prefs.provider_defaults())
        if snapshot == self.applied:
            return
        updated = replace(ctx.settings, **fields)
        if not isinstance(updated.provider_priority, list) or not all(
            isinstance(p, str) for p in updated.provider_priority
        ):
            raise ValueError("Invalid provider priority")
        if type(updated.max_retries) is not int or updated.max_retries < 0:
            raise ValueError("Invalid retry count")
        for name in ("default_cooldown", "deep_cooling_threshold"):
            value = getattr(updated, name)
            if type(value) not in (int, float) or not 0 <= value < float("inf"):
                raise ValueError("Invalid cooldown")
        if any(type(v) is not bool for v in (updated.cross_provider_fallback, updated.tier_fallback_enabled)):
            raise ValueError("Invalid fallback setting")
        # Validate the whole snapshot before publishing it in one event-loop turn.
        aliases, default, defaults = snapshot[2:]
        for mapping in (aliases, defaults):
            if not all(isinstance(v, str) for v in mapping.values()):
                raise ValueError("Invalid routing preference")
        tiers = {**updated.tier_overrides, **overrides}
        if any(name.lower() not in TIER_BY_NAME for name in tiers.values()):
            raise ValueError("Invalid model tier")
        for prices in updated.price_overrides.values():
            if not isinstance(prices, list) or len(prices) != 2 or not all(
                type(price) in (int, float) and 0 <= price < float("inf") for price in prices
            ):
                raise ValueError("Invalid model price")
        load_overrides(tiers, updated.price_overrides)
        router.set_preferences(aliases, default, defaults)
        ctx.settings = router.settings = updated
        ctx.pool.default_cooldown = updated.default_cooldown
        router._rebuild_tier_index()
        self.applied = snapshot

    async def poll(self):
        ctx = self.ctx
        try:
            self.apply(await asyncio.to_thread(Settings.load))
            self.error = None
        except Exception as exc:
            if not self.error:
                log.warning("Routing reload failed (%s), retaining last settings", type(exc).__name__)
            self.error = "Invalid routing settings. Check config.toml and preferences."
        if self.task and not self.task.done():
            return
        if self.task:
            try:
                self.task.result()
            except Exception as exc:
                log.warning("Model refresh failed (%s)", type(exc).__name__)
                ctx.router.refresh_errors = ["gateway"]
            self.task = None
        ctx.router.reload_cached_index()
        keys = self.key_ids()
        if keys != self.keys or (keys and time.monotonic() >= self.next_refresh):
            self.keys = keys
            self.next_refresh = time.monotonic() + REFRESH_SECONDS
            self.task = asyncio.create_task(ctx.router.refresh_index(ctx.discovery_keys))

    async def run(self):
        try:
            while True:
                await asyncio.sleep(POLL_SECONDS)
                try:
                    await self.poll()
                except Exception as exc:
                    log.warning("Refresh check failed (%s)", type(exc).__name__)
        finally:
            if self.task:
                self.task.cancel()
                await asyncio.gather(self.task, return_exceptions=True)

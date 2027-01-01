"""Watch local routing preferences independently of upstream model discovery."""

import asyncio
import logging
import time
from dataclasses import replace

from .config import Settings, home
from .context import merged_providers
from .logs import prune_old_logs
from .tiers import TIER_BY_NAME, load_overrides

log = logging.getLogger(__name__)
POLL_SECONDS = 2
REFRESH_SECONDS = 45 * 60

# Keep transport, authentication and worker configuration fixed until restart.
LIVE_FIELDS = (
    "strategy", "provider_priority", "cross_provider_fallback", "max_retries", "default_cooldown",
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
        self.next_log_prune = time.monotonic() + 3600

    def key_ids(self):
        return tuple(row[0] for row in self.ctx.db.conn.execute(
            "SELECT id FROM keys WHERE enabled=1 ORDER BY id"
        ))

    def apply(self, settings):
        ctx = self.ctx
        router = ctx.router
        fields = {name: getattr(settings, name) for name in LIVE_FIELDS}
        overrides = ctx.prefs.tier_overrides()
        price_ov = ctx.prefs.price_overrides()
        prov_stamp = ctx.db.custom_providers_stamp()
        snapshot = (
            fields,
            overrides,
            price_ov,
            ctx.prefs.aliases(),
            ctx.prefs.global_default(),
            ctx.prefs.provider_defaults(),
            settings.custom_providers,
            prov_stamp,
        )
        if snapshot == self.applied:
            return
        updated = replace(ctx.settings, **fields, custom_providers=settings.custom_providers)
        # Validate the whole snapshot before publishing it in one event-loop turn.
        aliases, default, defaults = snapshot[3:6]
        for mapping in (aliases, defaults):
            if not all(isinstance(v, str) for v in mapping.values()):
                raise ValueError("Invalid routing preference")
        tiers = {**updated.tier_overrides, **overrides}
        if any(name.lower() not in TIER_BY_NAME for name in tiers.values()):
            raise ValueError("Invalid model tier")
        prices = {**updated.price_overrides, **price_ov}
        load_overrides(tiers, prices)
        next_providers = merged_providers(updated, ctx.db)
        ctx.providers = router.providers = next_providers
        router._known_ids = set(next_providers)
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
        if time.monotonic() >= self.next_log_prune:
            self.next_log_prune = time.monotonic() + 3600
            await asyncio.to_thread(prune_old_logs, home(), int(ctx.settings.log_retention_days))
        if keys != self.keys or (keys and time.monotonic() >= self.next_refresh):
            self.keys = keys
            self.next_refresh = time.monotonic() + REFRESH_SECONDS
            self.task = asyncio.create_task(ctx.router.refresh_index(ctx.discovery_keys))

    async def prices(self):
        from .policy import update_catalog
        while True:
            cached = self.ctx.db.get_json("catalog", {})
            delay = cached.get("ts", 0) + 86400 - time.time()
            if delay > 0:
                await asyncio.sleep(delay)
            if not await update_catalog(self.ctx):
                await asyncio.sleep(900)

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

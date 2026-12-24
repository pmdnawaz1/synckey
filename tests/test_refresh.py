from synckey.config import Settings, config_path
from synckey.db import Database
from synckey.prefs import Prefs
from synckey.refresh import Refresh
from synckey.router import Router
from synckey.tiers import FRONTIER, model_tier


async def test_external_changes_and_rollback(ctx):
    watcher = Refresh(ctx)
    other = Database(ctx.db.path)
    try:
        prefs = Prefs(other)
        prefs.set_alias("quick", "shared")
        prefs.set_global_default("quick")
        prefs.set_tier_override("shared", "frontier")
        remote = Router(other, ctx.providers, ctx.settings)
        remote.merge_provider_models("groq", ["shared"])
        remote.merge_provider_models("cerebras", ["shared"])
        Settings(provider_priority=["groq"], port=9000).save()
        await watcher.poll()
        resolution = ctx.router.resolve_full(None, None, None)
        assert resolution.providers == ["groq", "cerebras"]
        assert resolution.tier == FRONTIER
        assert ctx.settings.port == 8787
        config_path().write_text("[routing]\npriority = 17")
        await watcher.poll()
        assert watcher.error
        assert ctx.settings.provider_priority == ["groq"]
        assert model_tier("shared") == FRONTIER
        Settings(provider_priority=["cerebras"]).save()
        await watcher.poll()
        assert not watcher.error
        assert ctx.router.resolve("shared").providers[0] == "cerebras"
    finally:
        other.close()


async def test_refresh_key_change_timer_and_outage(ctx, monkeypatch):
    watcher = Refresh(ctx)
    ctx.db.add_key("groq", "key", ctx.box.seal("secret"))
    ctx.router.merge_provider_models("groq", ["old"])

    async def fetch(client, provider, key):
        return ["new"]

    monkeypatch.setattr(ctx.router, "_fetch_models", fetch)
    await watcher.poll()
    await watcher.task
    assert ctx.router.index == {"new": {"groq"}}
    stamp = ctx.router._index_built_at
    await watcher.poll()
    assert watcher.task is None

    async def fail(*args):
        raise RuntimeError("outage")

    monkeypatch.setattr(ctx.router, "_fetch_models", fail)
    watcher.next_refresh = 0
    await watcher.poll()
    await watcher.task
    assert ctx.router.index == {"new": {"groq"}}
    assert ctx.router._index_built_at == stamp
    assert ctx.router.refresh_errors == ["groq"]


async def test_partial_outage(ctx, monkeypatch):
    for provider in ("groq", "cerebras"):
        ctx.db.add_key(provider, "key", ctx.box.seal("secret"))
        ctx.router.merge_provider_models(provider, ["old"])

    async def fetch(client, provider, key):
        return [] if provider == "groq" else ["new"]

    monkeypatch.setattr(ctx.router, "_fetch_models", fetch)
    await ctx.router.refresh_index(ctx.first_secret)
    assert ctx.router.index == {"new": {"cerebras"}, "old": {"groq"}}

import multiprocessing
import time
from contextlib import closing

from synckey.context import Context
from synckey.state import Health

from .helpers import add_key


def reserve(barrier, result, kid):
    with closing(Context()) as ctx:
        ctx.pool.shared = True
        ctx.pool.candidates("groq")
        barrier.wait(timeout=15)
        result.put((ctx.pool.reserve(kid, 20), ctx.db.set_deferred_running("job", 60, 0)))


def test_competing_processes_share_capacity_and_claim_once(ctx):
    kid = add_key(ctx, rpm_limit=1)
    ctx.db.create_deferred(id="job", path="/completions", model="x", body="{}",
                           floor=None, provider_hint=None, eta=None)
    mp = multiprocessing.get_context("spawn")
    barrier, result = mp.Barrier(2), mp.Queue()
    workers = [mp.Process(target=reserve, args=(barrier, result, kid)) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(20)
        assert worker.exitcode == 0
    reservations, claims = zip(result.get(timeout=2), result.get(timeout=2))
    assert sum(reservations) == sum(claims) == 1
    assert ctx.db.reset_running_deferred() == 0


def test_cli_reenable_and_new_cooldown_propagate(ctx):
    kid = add_key(ctx)
    ctx.pool.on_dead(kid, "expired")
    with closing(Context()) as cli:
        cli.states.set_live(kid)
        assert ctx.pool.candidates("groq")[0].ready
        cli.states.set_cooling(kid, time.time()+60)
        ctx.pool.on_success(kid)
        assert ctx.states.get(kid).health == Health.COOLING


def test_future_jobs_do_not_starve_ready_requests(ctx):
    for i in range(21):
        ctx.db.create_deferred(id=str(i), path="/completions", model="x", body="{}",
                               floor=None, provider_hint=None, eta=time.time()+600 if i<20 else None)
    assert [row["id"] for row in ctx.db.queued_deferred(20)] == ["20"]


async def test_discovery_combines_models_from_each_enabled_key(ctx, monkeypatch):
    for name in ("first", "second"):
        ctx.db.add_key("groq", name, ctx.box.seal(name))

    async def fetch(client, provider, secret):
        return [secret, "common"]

    monkeypatch.setattr(ctx.router, "_fetch_models", fetch)
    await ctx.router.refresh_index(ctx.discovery_keys)
    assert set(ctx.router.index) == {"first", "second", "common"}
    from synckey.server import plan_attempts
    route = ctx.router.resolve("second")
    assert plan_attempts(ctx, route, None)[0].secret == "second"


def test_expired_claim_cannot_overwrite_a_new_result(ctx):
    db = ctx.db
    db.create_deferred(id="job", path="/completions", model="m", body="{}",
                       provider_hint=None, floor=None, eta=None)
    assert db.set_deferred_running("job", 0, 0)
    assert db.reset_running_deferred() == 1
    assert db.set_deferred_running("job", 60, 1)
    db.complete_deferred("job", 200, b"new", 2)
    db.requeue_deferred("job", time.time(), 1)
    db.complete_deferred("job", 200, b"stale", 1)
    row = db.get_deferred("job")
    assert row["status"] == "done" and row["response"] == b"new"

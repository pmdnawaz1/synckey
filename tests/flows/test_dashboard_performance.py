"""Guard against event-loop blocking and large unindexed dashboard sorts."""

import asyncio
import threading

import httpx
import pytest

from synckey.db import Database
from synckey.server import create_app

from .helpers import AUTH


@pytest.mark.parametrize("method,path", [("usage_totals","/v1/usage"), ("key_stats","/v1/status")])
async def test_slow_history_query_allows_health_checks(ctx, monkeypatch, method, path):
    original = getattr(Database, method)
    entered = threading.Event()
    release = threading.Event()

    def slow_read(db):
        entered.set()
        assert release.wait(5), "history query blocked the event loop"
        return original(db)

    monkeypatch.setattr(Database, method, slow_read)
    app = create_app(ctx)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local", headers=AUTH,
    ) as client:
        pending = asyncio.create_task(client.get(path))
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            assert (await asyncio.wait_for(client.get("/healthz"), 2)).status_code == 200
        finally:
            release.set()
        assert (await pending).status_code == 200


def test_recent_history_uses_ordered_index_at_scale(ctx):
    with ctx.db.conn:
        ctx.db.conn.execute(
            "WITH RECURSIVE n(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM n WHERE i<300000) "
            "INSERT INTO routing_chains(ts,provider,model,chain) SELECT i,'demo','m','ok' FROM n"
        )
    plan = ctx.db.conn.execute(
        "EXPLAIN QUERY PLAN SELECT * FROM routing_chains ORDER BY ts DESC LIMIT 15"
    ).fetchall()
    assert not any("TEMP B-TREE" in row[3] for row in plan)
    assert [r["ts"] for r in ctx.db.recent_routing_chains(15)] == list(range(300000,299985,-1))

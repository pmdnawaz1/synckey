import time

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from synckey.router import Resolution
from synckey.server import create_app

from .helpers import AUTH, BODY, CHAT, URL, add_key


@pytest.fixture(params=["provider-cooldown", "local-limit"])
def busy_gateway(ctx, request):
    kid = add_key(ctx, rpm_limit=1)
    ctx.pool.candidates("groq")
    if request.param == "local-limit":
        ctx.pool.consume(kid)
    else:
        ctx.states.set_cooling(kid, time.time() + 120)
    with TestClient(create_app(ctx), headers=AUTH) as client:
        yield client


@pytest.mark.parametrize(("headers", "stream"), [
    pytest.param({}, False, id="default"),
    pytest.param({"X-Synckey-Defer": "false"}, False, id="explicit-opt-out"),
    pytest.param({"Prefer": "return=minimal"}, False, id="unrelated-preference"),
    pytest.param({"Prefer": "respond-async"}, True, id="stream-prefer"),
    pytest.param({"X-Synckey-Defer": "true"}, True, id="stream-defer"),
])
def test_busy_interactive_request_returns_429_without_queueing(ctx, busy_gateway, headers, stream):
    response = busy_gateway.post(CHAT, headers=headers, json={**BODY, "stream": stream})

    assert response.status_code == 429
    assert int(response.headers["Retry-After"]) > 0
    assert ctx.db.count_deferred() == 0


@pytest.mark.parametrize("headers", [
    pytest.param({"Prefer": "return=minimal, respond-async"}, id="prefer"),
    pytest.param({"X-Synckey-Defer": "true"}, id="defer"),
])
def test_busy_opt_in_returns_pollable_job(ctx, busy_gateway, headers):
    response = busy_gateway.post(CHAT, headers=headers, json=BODY)

    assert response.status_code == 202
    job = response.json()
    assert job["status"] == "queued"
    assert job["id"].startswith("defer_")
    assert int(response.headers["Retry-After"]) == job["retry_after"] >= 1
    assert job["result_url"] == f"/v1/requests/{job['id']}"
    assert busy_gateway.get(job["result_url"]).status_code == 202
    assert ctx.db.count_deferred("queued") == 1


def test_full_queue_rejects_opt_in_without_creating_another_job(ctx, busy_gateway):
    ctx.settings.deferred_max_queue = 1
    headers = {"Prefer": "respond-async"}
    assert busy_gateway.post(CHAT, headers=headers, json=BODY).status_code == 202
    rejected = busy_gateway.post(CHAT, headers=headers, json=BODY)

    assert rejected.status_code == 429
    assert rejected.json()["error"]["type"] == "queue_full"
    assert int(rejected.headers["Retry-After"]) > 0
    assert ctx.db.count_deferred() == 1


@respx.mock
def test_opt_in_dispatches_immediately_when_capacity_exists(ctx):
    add_key(ctx)
    upstream = respx.post(URL).respond(200, json={"choices": []})
    with TestClient(create_app(ctx), headers=AUTH) as client:
        response = client.post(CHAT, headers={"Prefer": "respond-async"}, json=BODY)

    assert response.status_code == 200
    assert upstream.call_count == 1
    assert ctx.db.count_deferred() == 0


@respx.mock
def test_short_cooldown_dispatches_without_queueing(ctx):
    kid = add_key(ctx)
    respx.post(URL).respond(200, json={"choices": []})
    with TestClient(create_app(ctx)) as client:
        ctx.states.set_cooling(kid, time.time() + 0.1)
        r = client.post(CHAT, headers=AUTH, json=BODY)
        assert ctx.states.get(kid).is_available()
        assert r.status_code == 200
        assert ctx.db.count_deferred() == 0


def test_retry_after_respects_slower_local_bucket(ctx):
    kid = add_key(ctx)
    ctx.settings.capacity_wait = 0
    with TestClient(create_app(ctx)) as client:
        ctx.pool.on_rate_limit(kid, retry_after=15)
        r = client.post(CHAT, headers=AUTH, json=BODY)
    assert r.status_code == 429
    assert 21 <= int(r.headers["Retry-After"]) <= 22


async def test_waiter_disconnect(ctx):
    from unittest.mock import AsyncMock, Mock
    from synckey.server import run_request

    kid = add_key(ctx)
    ctx.states.set_cooling(kid, time.time() + 2)
    request = AsyncMock()
    request.is_disconnected.return_value = True
    response = await run_request(
        ctx, AsyncMock(), Mock(), CHAT, BODY.copy(), Resolution("shared", ["groq"], "index"),
        allow_stream=True, request=request,
    )
    assert response.status_code == 499
    assert ctx.pool.rpm(kid) == 0


async def test_waiters_share_one_refill(ctx):
    import asyncio
    from unittest.mock import AsyncMock, Mock
    from synckey.server import run_request

    kid = add_key(ctx, rpm_limit=1)
    ctx.states.set_cooling(kid, time.time() + 0.1)
    upstream = AsyncMock()
    upstream.post.return_value = httpx.Response(200, json={"choices": []})

    async def send():
        return await run_request(
            ctx, upstream, Mock(), CHAT, BODY.copy(), Resolution("shared", ["groq"], "index"),
            allow_stream=True,
        )

    results = await asyncio.gather(send(), send())
    assert sorted(r.status_code for r in results) == [200, 429]
    upstream.post.assert_awaited_once()

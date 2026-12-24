import json
import os
import sys
import time

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from synckey import dashboard
from synckey.router import Resolution
from synckey.server import create_app
from synckey.state import Health

AUTH = {"Authorization": "Bearer sk-synckey-test"}
CHAT = "/v1/chat/completions"
BODY = {"model": "groq/llama-3.3-70b-versatile", "messages": []}
URL = "https://api.groq.com/openai/v1/chat/completions"


def add(ctx, provider="groq", **kwargs):
    return ctx.db.add_key(provider, "private-label", ctx.box.seal("private-secret"), **kwargs)


def test_live_dashboard(ctx):
    kid = add(ctx)
    with TestClient(create_app(ctx)) as client:
        assert client.get("/v1/status").status_code == 401
        client.headers.update(AUTH)
        first = dashboard.snapshot(client)
        assert first["keys"][0]["rpm"] == 0
        ctx.pool.consume(kid)
        ctx.pool.on_rate_limit(kid, 60)
        second = dashboard.snapshot(client)
        assert second["keys"][0]["rpm"] == 1
        assert second["keys"][0]["health"] == "COOLING"
        assert second["keys"][0]["cooldown"] > 0
        assert "private-" not in json.dumps(second)
        assert not ctx.pool._cursor


@pytest.mark.skipif(os.name == "nt", reason="POSIX terminal")
def test_terminal_restored(monkeypatch):
    import pty
    import termios

    master, slave = pty.openpty()
    with os.fdopen(master, "wb", buffering=0) as output, os.fdopen(slave) as terminal:
        monkeypatch.setattr(sys, "stdin", terminal)
        before = termios.tcgetattr(slave)
        with pytest.raises(KeyboardInterrupt), dashboard.keyboard():
            output.write(b"1234PRQ")
            assert "".join(dashboard._read_key(1) for _ in range(7)) == "1234prq"
            raise KeyboardInterrupt
        assert termios.tcgetattr(slave) == before


@pytest.mark.parametrize("status", [403, 404])
@pytest.mark.parametrize("stream", [False, True])
@respx.mock
def test_provider_fallback(ctx, monkeypatch, status, stream):
    kid = add(ctx)
    add(ctx, "cerebras")
    resolution = Resolution("shared", ["groq", "cerebras"], "index")
    monkeypatch.setattr(ctx.router, "resolve_full", lambda *args: resolution)
    first = respx.post(URL).respond(status, json={"error": "model unavailable"})
    second = respx.post("https://api.cerebras.ai/v1/chat/completions").respond(
        200, content=b"data: [DONE]\n\n" if stream else b'{"choices":[]}'
    )
    msg = {"role": "assistant", "reasoning_content": "preserve"}
    with TestClient(create_app(ctx)) as client:
        r = client.post(CHAT, headers=AUTH, json={"model": "shared", "messages": [msg], "stream": stream})
    assert r.status_code == 200
    assert r.headers["X-Synckey-Model"] == "shared"
    assert "reasoning_content" not in json.loads(first.calls[0].request.content)["messages"][0]
    assert json.loads(second.calls[0].request.content)["messages"] == [msg]
    assert ctx.states.get(kid).health == Health.LIVE
    assert (("groq", "shared") in ctx.router.unavailable) == (status == 404)


@respx.mock
def test_partial_stream_not_retried(ctx):
    kid = add(ctx)
    add(ctx)
    route = respx.post(URL).respond(200, content=b'data: {"choices":[]}\n\n')
    with TestClient(create_app(ctx)) as client:
        response = client.post(CHAT, headers=AUTH, json={**BODY, "stream": True})
    assert b"choices" in response.content
    assert b"upstream_stream_error" in response.content
    assert route.call_count == 1
    assert ctx.states.get(kid).health == Health.COOLING
    assert [row["status_code"] for row in ctx.db.recent_usage()] == [502]


@respx.mock
def test_rotation(ctx):
    one, two = add(ctx), add(ctx)
    respx.post(URL).respond(200, json={"choices": []})
    with TestClient(create_app(ctx)) as client:
        for _ in range(2):
            assert client.post(CHAT, headers=AUTH, json=BODY).status_code == 200
    assert {row["key_id"] for row in ctx.db.recent_usage()} == {one, two}


@pytest.mark.parametrize("local", [False, True])
def test_wait_or_opt_in(ctx, local):
    kid = add(ctx, rpm_limit=1)
    ctx.pool.candidates("groq")
    if local:
        ctx.pool.consume(kid)
    else:
        ctx.states.set_cooling(kid, time.time() + 120)
    headers = {**AUTH, "Prefer": "respond-async"}
    with TestClient(create_app(ctx)) as client:
        for auth, stream in [(AUTH, False), (headers, True)]:
            r = client.post(CHAT, headers=auth, json={**BODY, "stream": stream})
            assert r.status_code == 429
            assert int(r.headers["Retry-After"]) > 0
            assert ctx.db.count_deferred() == 0
        assert client.post(CHAT, headers=headers, json=BODY).status_code == 202
        ctx.settings.deferred_max_queue = 1
        assert client.post(CHAT, headers=headers, json=BODY).status_code == 429


@respx.mock
def test_short_wait(ctx):
    kid = add(ctx)
    respx.post(URL).respond(200, json={"choices": []})
    with TestClient(create_app(ctx)) as client:
        ctx.states.set_cooling(kid, time.time() + 0.1)
        r = client.post(CHAT, headers=AUTH, json=BODY)
        assert ctx.states.get(kid).is_available()
        assert r.status_code == 200
        assert ctx.db.count_deferred() == 0


def test_retry_after_respects_slower_local_bucket(ctx):
    kid = add(ctx)
    ctx.settings.capacity_wait = 0
    with TestClient(create_app(ctx)) as client:
        ctx.pool.on_rate_limit(kid, retry_after=15)
        r = client.post(CHAT, headers=AUTH, json=BODY)
    assert r.status_code == 429
    assert 21 <= int(r.headers["Retry-After"]) <= 22


@respx.mock
def test_empty_stream_retries_before_commit(ctx):
    add(ctx)
    add(ctx)
    route = respx.post(URL).mock(side_effect=[
        httpx.Response(200, content=b""),
        httpx.Response(200, content=b"data: [DONE]\n\n"),
    ])
    with TestClient(create_app(ctx)) as client:
        response = client.post(CHAT, headers=AUTH, json={**BODY, "stream": True})
    assert response.content == b"data: [DONE]\n\n"
    assert route.call_count == 2
    assert sorted(row["status_code"] for row in ctx.db.recent_usage()) == [200, 502]


async def test_waiter_disconnect(ctx):
    from unittest.mock import AsyncMock, Mock
    from synckey.server import run_request

    kid = add(ctx)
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

    kid = add(ctx, rpm_limit=1)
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


async def test_cancelled_stream_does_not_cool_key(ctx):
    from unittest.mock import Mock
    from synckey.server import run_request

    kid = add(ctx)
    writer = Mock()
    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=b"data: {}\n\ndata: [DONE]\n\n"))
    async with httpx.AsyncClient(transport=transport) as upstream:
        response = await run_request(
            ctx, upstream, writer, CHAT, {**BODY, "stream": True},
            Resolution("shared", ["groq"], "index"), allow_stream=True,
        )
        await anext(response.body_iterator)
        await response.body_iterator.aclose()
    writer.record.assert_called_once()
    assert writer.record.call_args.kwargs["status_code"] == 499
    assert ctx.states.get(kid).health == Health.LIVE

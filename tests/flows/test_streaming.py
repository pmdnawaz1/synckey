import httpx
import respx
from fastapi.testclient import TestClient

from synckey.router import Resolution
from synckey.server import create_app
from synckey.state import Health

from .helpers import AUTH, BODY, CHAT, URL, add_key


@respx.mock
def test_partial_stream_not_retried(ctx):
    kid = add_key(ctx)
    add_key(ctx)
    route = respx.post(URL).respond(200, content=b'data: {"choices":[]}\n\n')
    with TestClient(create_app(ctx)) as client:
        response = client.post(CHAT, headers=AUTH, json={**BODY, "stream": True})
    assert b"choices" in response.content
    assert b"upstream_stream_error" in response.content
    assert route.call_count == 1
    assert ctx.states.get(kid).health == Health.COOLING
    assert [row["status_code"] for row in ctx.db.recent_usage()] == [502]


@respx.mock
def test_empty_stream_retries_before_commit(ctx):
    add_key(ctx)
    add_key(ctx)
    route = respx.post(URL).mock(side_effect=[
        httpx.Response(200, content=b""),
        httpx.Response(200, content=b"data: [DONE]\n\n"),
    ])
    with TestClient(create_app(ctx)) as client:
        response = client.post(CHAT, headers=AUTH, json={**BODY, "stream": True})
    assert response.content == b"data: [DONE]\n\n"
    assert route.call_count == 2
    assert sorted(row["status_code"] for row in ctx.db.recent_usage()) == [200, 502]


async def test_cancelled_stream_does_not_cool_key(ctx):
    from unittest.mock import Mock
    from synckey.server import run_request

    kid = add_key(ctx)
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

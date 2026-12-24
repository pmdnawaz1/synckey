import json

import pytest
import respx
from fastapi.testclient import TestClient

from synckey.server import create_app
from synckey.state import Health

from .helpers import AUTH, BODY, CHAT, URL, add_key


@pytest.mark.parametrize("status", [403, 404])
@pytest.mark.parametrize("stream", [False, True], ids=["json", "stream"])
@respx.mock
def test_model_access_error_falls_back_with_original_messages(ctx, status, stream):
    kid = add_key(ctx)
    add_key(ctx, "cerebras")
    ctx.settings.provider_priority = ["groq", "cerebras"]
    for provider in ctx.settings.provider_priority:
        ctx.router.merge_provider_models(provider, ["shared"])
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
def test_routing_history_preserves_round_robin_order(ctx):
    one, two = add_key(ctx), add_key(ctx)
    respx.post(URL).respond(200, json={"choices": []})
    with TestClient(create_app(ctx)) as client:
        for _ in range(2):
            assert client.post(CHAT, headers=AUTH, json=BODY).status_code == 200
    assert {row["key_id"] for row in ctx.db.recent_usage()} == {one, two}

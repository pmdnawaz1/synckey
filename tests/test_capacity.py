import time

import httpx
import respx
from fastapi.testclient import TestClient

from synckey.config import Settings
from synckey.context import Context, merged_providers
from synckey.server import create_app, estimate_tokens


@respx.mock
def test_image_payload_preserved_and_tools_counted(ctx):
    ctx.db.add_key("groq", "test", ctx.box.seal("key"))
    url = "data:image/png;base64," + "A" * 100_000
    part = {"type": "image_url", "image_url": {"url": url}}
    body = {"model": "groq/llama-3.3-70b-versatile", "messages": [{"role": "user", "content": [part]}]}
    assert 1024 <= estimate_tokens(body) < 1100
    route = respx.post("https://api.groq.com/openai/v1/chat/completions").respond(200, json={"choices": []})
    with TestClient(create_app(ctx)) as client:
        headers = {"Authorization": "Bearer sk-synckey-test"}
        assert client.post("/v1/chat/completions", headers=headers, json=body).status_code == 200
        assert url.encode() in route.calls[0].request.content
        body["tools"] = [{"description": "a" * 40000}]
        assert client.post("/v1/chat/completions", headers=headers, json=body).status_code == 413
    assert route.call_count == 1


def test_custom_request_options():
    spec = dict(id="demo", base_url="https://example.test", max_request_tokens=700,
                strip_assistant_reasoning=True, request_limit_note="trial")
    provider = merged_providers(Settings(custom_providers=[spec]))["demo"]
    assert provider.max_request_tokens == 700
    assert provider.strip_assistant_reasoning
    assert provider.request_limit_note == "trial"


def test_restore_and_expire_learned_limit(ctx):
    kid = ctx.db.add_key("groq", "test", ctx.box.seal("key"), rpm_limit=90)
    ctx.pool.on_rate_limit(kid, 30, 50)
    reopened = Context()
    try:
        candidate = reopened.pool.candidates("groq")[0]
        assert candidate.cooling
        assert candidate.bucket.rpm_cap == 40
        for _ in range(100):
            candidate.bucket.on_success()
        assert candidate.bucket.rpm_cap == 50
        candidate.bucket.sync_observation(50, time.time() - 86401)
        assert candidate.bucket.rpm_cap == 90
    finally:
        reopened.close()

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from synckey.adapters import sign_aws_v4
from synckey.providers import BUILTIN
from synckey.server import create_app

AUTH = {"Authorization": "Bearer sk-synckey-test"}


def test_all_new_providers_registered():
    expected = (
        "fireworks", "deepinfra", "nebius", "huggingface", "cloudflare", "bedrock",
        "minimax", "alibaba", "moonshot", "zai", "novita", "hyperbolic", "baseten",
        "friendli", "siliconflow", "elevenlabs", "deepgram", "cartesia", "fal",
        "replicate", "perplexity",
    )
    for pid in expected:
        assert pid in BUILTIN


def test_specialist_auth_headers_and_aws_sigv4():
    assert BUILTIN["elevenlabs"].auth_headers("el-key") == {"xi-api-key": "el-key"}
    assert BUILTIN["deepgram"].auth_headers("dg-key") == {"Authorization": "Token dg-key"}
    assert BUILTIN["fal"].auth_headers("fal-key") == {"Authorization": "Key fal-key"}
    assert BUILTIN["cartesia"].auth_headers("ct-key") == {
        "X-API-Key": "ct-key",
        "Cartesia-Version": "2024-11-13",
    }
    sig = sign_aws_v4(
        "POST",
        "https://bedrock-runtime.us-east-1.amazonaws.com/model/amazon.nova-lite-v1:0/converse",
        "AKIAIOSFODNN7EXAMPLE:wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        service="bedrock-runtime",
        region="us-east-1",
        body=b"{}",
        content_type="application/json",
    )
    assert sig["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/")
    assert "x-amz-date" in sig and "x-amz-content-sha256" in sig


@pytest.mark.parametrize(("provider", "model", "url"), [
    ("fireworks", "accounts/fireworks/models/llama-v3p3-70b-instruct", "https://api.fireworks.ai/inference/v1/chat/completions"),
    ("deepinfra", "deepinfra/meta-llama/Llama-3.3-70B-Instruct", "https://api.deepinfra.com/v1/openai/chat/completions"),
    ("nebius", "nebius/deepseek-ai/DeepSeek-V3", "https://api.studio.nebius.com/v1/chat/completions"),
    ("huggingface", "huggingface/meta-llama/Llama-3.3-70B-Instruct", "https://router.huggingface.co/v1/chat/completions"),
    ("minimax", "MiniMax-Text-01", "https://api.minimax.io/v1/chat/completions"),
    ("alibaba", "qwen-max", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions"),
    ("moonshot", "moonshot-v1-32k", "https://api.moonshot.ai/v1/chat/completions"),
    ("zai", "glm-4.5", "https://api.z.ai/api/paas/v4/chat/completions"),
    ("novita", "novita/deepseek/deepseek-v3-0324", "https://api.novita.ai/v3/openai/chat/completions"),
    ("hyperbolic", "hyperbolic/Qwen/Qwen2.5-72B-Instruct", "https://api.hyperbolic.xyz/v1/chat/completions"),
    ("baseten", "baseten/deepseek-ai/DeepSeek-R1", "https://inference.baseten.co/v1/chat/completions"),
    ("friendli", "friendli/meta-llama-3.3-70b-instruct", "https://api.friendli.ai/serverless/v1/chat/completions"),
    ("siliconflow", "siliconflow/deepseek-ai/DeepSeek-V3", "https://api.siliconflow.com/v1/chat/completions"),
    ("perplexity", "sonar-pro", "https://api.perplexity.ai/chat/completions"),
])
@respx.mock
def test_openai_compatible_and_perplexity_chat_routing(ctx, provider, model, url):
    ctx.db.add_key(provider, "k1", ctx.box.seal("test-secret"))
    route = respx.post(url).mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "chat-1",
                "model": model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
            },
        )
    )
    with TestClient(create_app(ctx)) as client:
        r = client.post("/v1/chat/completions", headers=AUTH, json={"model": model, "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200 and route.call_count == 1
    assert route.calls[0].request.headers["authorization"] == "Bearer test-secret"


def test_perplexity_does_not_claim_tool_calling():
    pplx = BUILTIN["perplexity"]
    assert pplx.matches_capability("chat", "sonar-pro")
    assert pplx.matches_capability("reasoning", "sonar-reasoning-pro")
    assert not pplx.matches_capability("tool_calling", "sonar-pro")


@respx.mock
def test_cloudflare_account_resolution_and_paginated_discovery(ctx, monkeypatch):
    ctx.db.add_key("cloudflare", "cf", ctx.box.seal("cf-token"))
    with TestClient(create_app(ctx)) as client:
        missing = client.post(
            "/v1/chat/completions",
            headers=AUTH,
            json={"model": "@cf/meta/llama-3.3-70b-instruct-fp8-fast", "messages": [{"role": "user", "content": "hi"}]},
        )
    assert missing.status_code == 400

    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct-123")
    page1 = respx.get("https://api.cloudflare.com/client/v4/accounts/acct-123/ai/models/search", params={"page": "1", "per_page": "100"}).mock(
        return_value=httpx.Response(200, json={
            "result": [{"name": "@cf/meta/llama-3.3-70b-instruct-fp8-fast", "task": {"name": "Text Generation"}}],
            "result_info": {"total_pages": 2},
        })
    )
    page2 = respx.get("https://api.cloudflare.com/client/v4/accounts/acct-123/ai/models/search", params={"page": "2", "per_page": "100"}).mock(
        return_value=httpx.Response(200, json={
            "result": [{"name": "@cf/baai/bge-base-en-v1.5", "task": {"name": "Text Embeddings"}}],
            "result_info": {"total_pages": 2},
        })
    )
    chat = respx.post("https://api.cloudflare.com/client/v4/accounts/acct-123/ai/v1/chat/completions").mock(
        return_value=httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "cf ok"}}]})
    )

    import asyncio
    discovered = asyncio.run(ctx.router.refresh_index(ctx.first_secret))
    assert page1.call_count == 1 and page2.call_count == 1
    assert "@cf/baai/bge-base-en-v1.5" in discovered["cloudflare"]
    assert ctx.router.supports_capability("cloudflare", "@cf/baai/bge-base-en-v1.5", "embedding")

    with TestClient(create_app(ctx)) as client:
        ok = client.post(
            "/v1/chat/completions",
            headers=AUTH,
            json={"model": "@cf/meta/llama-3.3-70b-instruct-fp8-fast", "messages": [{"role": "user", "content": "hi"}]},
        )
    assert ok.status_code == 200 and chat.call_count == 1


@respx.mock
def test_bedrock_converse_adapter_and_discovery(ctx, monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-west-2")
    ctx.db.add_key("bedrock", "aws", ctx.box.seal("AKIA1:SECRET1"))
    disc = respx.get("https://bedrock.us-west-2.amazonaws.com/foundation-models").mock(
        return_value=httpx.Response(200, json={
            "modelSummaries": [{"modelId": "amazon.nova-lite-v1:0", "inputModalities": ["TEXT", "IMAGE"], "outputModalities": ["TEXT"]}]
        })
    )
    conv = respx.post("https://bedrock-runtime.us-west-2.amazonaws.com/model/amazon.nova-lite-v1:0/converse").mock(
        return_value=httpx.Response(200, json={
            "output": {"message": {"role": "assistant", "content": [{"text": "bedrock reply"}]}},
            "stopReason": "end_turn",
            "usage": {"inputTokens": 10, "outputTokens": 4, "totalTokens": 14},
        })
    )

    import asyncio
    discovered = asyncio.run(ctx.router.refresh_index(ctx.first_secret))
    assert disc.call_count == 1
    assert "amazon.nova-lite-v1:0" in discovered["bedrock"]
    assert ctx.router.supports_capability("bedrock", "amazon.nova-lite-v1:0", "vision")

    with TestClient(create_app(ctx)) as client:
        r = client.post(
            "/v1/chat/completions",
            headers=AUTH,
            json={"model": "amazon.nova-lite-v1:0", "messages": [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}]},
        )
    assert r.status_code == 200 and conv.call_count == 1
    data = r.json()
    assert data["choices"][0]["message"]["content"] == "bedrock reply"
    assert data["usage"]["total_tokens"] == 14
    assert "AWS4-HMAC-SHA256" in conv.calls[0].request.headers["authorization"]


@respx.mock
def test_specialist_audio_providers_elevenlabs_deepgram_cartesia(ctx):
    ctx.db.add_key("elevenlabs", "el", ctx.box.seal("el-secret"))
    ctx.db.add_key("deepgram", "dg", ctx.box.seal("dg-secret"))
    ctx.db.add_key("cartesia", "ct", ctx.box.seal("ct-secret"))

    el_tts = respx.post("https://api.elevenlabs.io/v1/text-to-speech/voice123").mock(
        return_value=httpx.Response(200, content=b"el-audio", headers={"content-type": "audio/mpeg"})
    )
    el_stt = respx.post("https://api.elevenlabs.io/v1/speech-to-text").mock(
        return_value=httpx.Response(200, json={"text": "from elevenlabs"})
    )
    dg_stt = respx.post("https://api.deepgram.com/v1/listen").mock(
        return_value=httpx.Response(200, json={
            "metadata": {"duration": 4.2},
            "results": {"channels": [{"alternatives": [{"transcript": "from deepgram"}]}]},
        })
    )
    dg_tts = respx.post("https://api.deepgram.com/v1/speak").mock(
        return_value=httpx.Response(200, content=b"dg-audio", headers={"content-type": "audio/mpeg"})
    )
    ct_tts = respx.post("https://api.cartesia.ai/tts/bytes").mock(
        return_value=httpx.Response(200, content=b"ct-audio", headers={"content-type": "audio/mpeg"})
    )

    with TestClient(create_app(ctx)) as client:
        r1 = client.post("/v1/audio/speech", headers=AUTH, json={"model": "eleven_flash_v2_5", "input": "hello", "voice": "voice123"})
        r2 = client.post("/v1/audio/transcriptions", headers=AUTH, data={"model": "scribe_v1"}, files={"file": ("a.wav", b"RIFFdata", "audio/wav")})
        r3 = client.post("/v1/audio/transcriptions", headers=AUTH, data={"model": "nova-3"}, files={"file": ("a.wav", b"RIFFdata", "audio/wav")})
        r4 = client.post("/v1/audio/speech", headers=AUTH, json={"model": "aura-asteria-en", "input": "hi"})
        r5 = client.post("/v1/audio/speech", headers=AUTH, json={"model": "sonic-3.6", "input": "hey"})

    assert r1.status_code == 200 and r1.content == b"el-audio" and el_tts.calls[0].request.headers["xi-api-key"] == "el-secret"
    assert r2.status_code == 200 and r2.json()["text"] == "from elevenlabs" and el_stt.call_count == 1
    assert r3.status_code == 200 and r3.json()["text"] == "from deepgram" and dg_stt.calls[0].request.headers["authorization"] == "Token dg-secret"
    assert r4.status_code == 200 and r4.content == b"dg-audio" and dg_tts.call_count == 1
    assert r5.status_code == 200 and r5.content == b"ct-audio" and ct_tts.calls[0].request.headers["cartesia-version"] == "2024-11-13"


@respx.mock
def test_fal_and_replicate_async_polling_and_single_usage_record(ctx):
    ctx.db.add_key("fal", "f1", ctx.box.seal("fal-secret"))
    ctx.db.add_key("replicate", "r1", ctx.box.seal("rep-secret"))

    respx.post("https://queue.fal.run/fal-ai/flux/schnell").mock(
        return_value=httpx.Response(200, json={
            "request_id": "req-1",
            "status_url": "https://queue.fal.run/fal-ai/flux/requests/req-1/status",
            "response_url": "https://queue.fal.run/fal-ai/flux/requests/req-1",
        })
    )
    respx.get("https://queue.fal.run/fal-ai/flux/requests/req-1/status").mock(
        side_effect=[
            httpx.Response(200, json={"status": "IN_PROGRESS"}),
            httpx.Response(200, json={"status": "COMPLETED"}),
        ]
    )
    respx.get("https://queue.fal.run/fal-ai/flux/requests/req-1").mock(
        return_value=httpx.Response(200, json={"images": [{"url": "https://fal.media/1.png"}]})
    )

    respx.post("https://api.replicate.com/v1/models/black-forest-labs/flux-schnell/predictions").mock(
        return_value=httpx.Response(201, json={
            "status": "processing",
            "urls": {"get": "https://api.replicate.com/v1/predictions/p1"},
        })
    )
    respx.get("https://api.replicate.com/v1/predictions/p1").mock(
        return_value=httpx.Response(200, json={"status": "succeeded", "output": ["https://replicate.delivery/1.png", "https://replicate.delivery/2.png"]})
    )

    with TestClient(create_app(ctx)) as client:
        fal_resp = client.post("/v1/images/generations", headers=AUTH, json={"model": "fal-ai/flux/schnell", "prompt": "cat"})
        rep_resp = client.post("/v1/images/generations", headers=AUTH, json={"model": "black-forest-labs/flux-schnell", "prompt": "dog"})

    assert fal_resp.status_code == 200 and fal_resp.json()["data"] == [{"url": "https://fal.media/1.png"}]
    assert rep_resp.status_code == 200 and len(rep_resp.json()["data"]) == 2
    rows = ctx.db.recent_usage()
    assert len(rows) == 2
    assert rows[0]["provider"] == "replicate" and rows[0]["images"] == 2
    assert rows[1]["provider"] == "fal" and rows[1]["images"] == 1


@respx.mock
def test_failed_refresh_preserves_previous_models_and_replicate_pagination(ctx):
    ctx.db.add_key("replicate", "r1", ctx.box.seal("rep-secret"))
    ctx.router.merge_provider_models("groq", ["llama-3.3-70b-versatile"])
    ctx.db.add_key("groq", "g1", ctx.box.seal("groq-secret"))

    respx.get("https://api.groq.com/openai/v1/models").mock(return_value=httpx.Response(500))
    respx.get("https://api.replicate.com/v1/models").mock(
        side_effect=[
            httpx.Response(200, json={
                "results": [{"owner": "black-forest-labs", "name": "flux-schnell"}],
                "next": "https://api.replicate.com/v1/models?cursor=c2",
            }),
            httpx.Response(200, json={
                "results": [{"owner": "black-forest-labs", "name": "flux-dev"}],
                "next": None,
            }),
        ]
    )

    import asyncio
    discovered = asyncio.run(ctx.router.refresh_index(ctx.first_secret))
    assert "llama-3.3-70b-versatile" in discovered["groq"]
    assert "black-forest-labs/flux-schnell" in discovered["replicate"]
    assert "black-forest-labs/flux-dev" in discovered["replicate"]

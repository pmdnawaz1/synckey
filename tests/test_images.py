import base64

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from synckey.server import create_app

AUTH = {"Authorization": "Bearer sk-synckey-test"}
PNG_B64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfake-png").decode("ascii")
PNG_BYTES = b"\x89PNG\r\n\x1a\nfake-png-bytes"


@respx.mock
def test_image_understand_routes_to_vision_chat_and_normalizes(ctx):
    ctx.db.add_key("openai", "k1", ctx.box.seal("oai-secret"))
    route = respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "chatcmpl-1",
                "model": "gpt-4o",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "A cat."}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 5, "total_tokens": 125},
            },
        )
    )
    with TestClient(create_app(ctx)) as client:
        r = client.post(
            "/v1/images/understand",
            headers=AUTH,
            json={
                "model": "gpt-4o",
                "prompt": "What is in this image?",
                "image": PNG_B64,
                "mime_type": "image/png",
            },
        )
    assert r.status_code == 200
    data = r.json()
    assert data["object"] == "image.understanding"
    assert data["text"] == "A cat."
    assert data["provider"] == "openai"
    assert route.call_count == 1
    rows = ctx.db.recent_usage()
    assert rows[0]["capability"] == "vision"
    assert rows[0]["total_tokens"] == 125


@pytest.mark.parametrize("bad_url", [
    "http://127.0.0.1/secret.png",
    "http://localhost:8080/img.png",
    "http://169.254.169.254/latest/meta-data/",
    "http://10.0.0.1/internal.png",
    "http://[::ffff:127.0.0.1]/secret.png",
    "http://[::ffff:169.254.169.254]/meta",
    "http://user:pass@example.com/a.png",
    "file:///etc/passwd",
    "data:text/html;base64,PGh0bWw+",
    "data:image/png;base64,not-valid-b64!",
])
def test_image_understand_blocks_ssrf_and_invalid_urls(ctx, bad_url):
    ctx.db.add_key("openai", "k1", ctx.box.seal("oai-secret"))
    with TestClient(create_app(ctx)) as client:
        r = client.post(
            "/v1/images/understand",
            headers=AUTH,
            json={"model": "gpt-4o", "prompt": "describe", "image_url": bad_url},
        )
    assert r.status_code == 400


def test_image_understand_rejects_non_vision_chat_model(ctx):
    ctx.db.add_key("openai", "k1", ctx.box.seal("oai-secret"))
    with TestClient(create_app(ctx)) as client:
        r1 = client.post(
            "/v1/images/understand",
            headers=AUTH,
            json={"model": "gpt-3.5-turbo", "prompt": "describe", "image_url": "https://example.com/a.png"},
        )
        r2 = client.post(
            "/v1/images/understand",
            headers=AUTH,
            json={"model": "openai/gpt-3.5-turbo", "prompt": "describe", "image_url": "https://example.com/a.png"},
        )
    assert r1.status_code == 404
    assert r2.status_code == 400


@respx.mock
def test_image_generations_and_usage_tracking(ctx):
    ctx.db.add_key("openai", "k1", ctx.box.seal("oai-secret"))
    ctx.db.add_key("xai", "k2", ctx.box.seal("xai-secret"))
    oai = respx.post("https://api.openai.com/v1/images/generations").mock(
        return_value=httpx.Response(200, json={"created": 1, "data": [{"url": "https://cdn.test/1.png"}, {"url": "https://cdn.test/2.png"}]})
    )
    xai = respx.post("https://api.x.ai/v1/images/generations").mock(
        return_value=httpx.Response(200, json={"created": 2, "data": [{"b64_json": "abc"}]})
    )
    with TestClient(create_app(ctx)) as client:
        r1 = client.post("/v1/images/generations", headers=AUTH, json={"model": "dall-e-3", "prompt": "sunset", "n": 2})
        r2 = client.post("/v1/images/generations", headers=AUTH, json={"model": "grok-2-image", "prompt": "sunset"})
    assert r1.status_code == 200 and oai.call_count == 1
    assert r2.status_code == 200 and xai.call_count == 1
    rows = ctx.db.recent_usage()
    assert rows[0]["capability"] == "image_generation" and rows[0]["images"] == 1
    assert rows[1]["capability"] == "image_generation" and rows[1]["images"] == 2


@respx.mock
def test_image_edits_multipart_and_model_filtering(ctx):
    ctx.db.add_key("openai", "k1", ctx.box.seal("oai-secret"))
    route = respx.post("https://api.openai.com/v1/images/edits").mock(
        return_value=httpx.Response(200, json={"created": 1, "data": [{"url": "https://cdn.test/edit.png"}]})
    )
    with TestClient(create_app(ctx)) as client:
        r = client.post(
            "/v1/images/edits",
            headers=AUTH,
            data={"model": "openai/gpt-image-1", "prompt": "add a hat"},
            files={"image": ("pic.png", PNG_BYTES, "image/png")},
        )
        # dall-e-3 does not support editing
        bad = client.post(
            "/v1/images/edits",
            headers=AUTH,
            data={"model": "dall-e-3", "prompt": "add a hat"},
            files={"image": ("pic.png", PNG_BYTES, "image/png")},
        )
    assert r.status_code == 200
    assert b"gpt-image-1" in route.calls[0].request.content
    assert b"openai/gpt-image-1" not in route.calls[0].request.content
    assert bad.status_code == 404
    rows = ctx.db.recent_usage()
    assert rows[0]["capability"] == "image_editing" and rows[0]["images"] == 1


@respx.mock
def test_rerank_and_moderations_endpoints(ctx):
    ctx.db.add_key("cohere", "c1", ctx.box.seal("cohere-secret"))
    ctx.db.add_key("nvidia", "n1", ctx.box.seal("nv-secret"))
    ctx.db.add_key("openai", "o1", ctx.box.seal("oai-secret"))

    cohere_rerank = respx.post("https://api.cohere.ai/compatibility/v1/rerank").mock(
        return_value=httpx.Response(200, json={"results": [{"index": 0, "relevance_score": 0.9}]})
    )
    nv_rerank = respx.post("https://integrate.api.nvidia.com/v1/ranking").mock(
        return_value=httpx.Response(200, json={"rankings": [{"index": 0, "logit": 1.2}]})
    )
    oai_mod = respx.post("https://api.openai.com/v1/moderations").mock(
        return_value=httpx.Response(200, json={"id": "modr-1", "results": [{"flagged": False}]})
    )

    with TestClient(create_app(ctx)) as client:
        rr1 = client.post(
            "/v1/rerank",
            headers=AUTH,
            json={"model": "rerank-v3.5", "query": "cats", "documents": ["doc1", "doc2"]},
        )
        rr2 = client.post(
            "/v1/rerank",
            headers=AUTH,
            json={"model": "nvidia/nv-rerankqa-mistral-4b-v3", "query": "cats", "documents": ["doc1"]},
        )
        mod = client.post(
            "/v1/moderations",
            headers=AUTH,
            json={"model": "omni-moderation-latest", "input": "hello world"},
        )
    assert rr1.status_code == 200 and cohere_rerank.call_count == 1
    assert rr2.status_code == 200 and nv_rerank.call_count == 1
    assert mod.status_code == 200 and oai_mod.call_count == 1
    rows = ctx.db.recent_usage()
    assert rows[0]["capability"] == "moderation" and rows[0]["documents"] == 1
    assert rows[1]["capability"] == "rerank" and rows[1]["documents"] == 1
    assert rows[2]["capability"] == "rerank" and rows[2]["documents"] == 2


@pytest.mark.parametrize(("path", "kwargs"), [
    ("/v1/audio/translations", {"data": {"model": "whisper-1"}, "files": {"file": ("a.wav", b"123", "audio/wav")}}),
    ("/v1/audio/speech", {"json": {"model": "tts-1", "input": "hi"}}),
    ("/v1/images/understand", {"json": {"model": "gpt-4o", "prompt": "hi", "image": PNG_B64}}),
    ("/v1/images/generations", {"json": {"model": "dall-e-3", "prompt": "hi"}}),
    ("/v1/images/edits", {"data": {"model": "gpt-image-1", "prompt": "hi"}, "files": {"image": ("a.png", PNG_BYTES, "image/png")}}),
    ("/v1/rerank", {"json": {"model": "rerank-v3.5", "query": "q", "documents": ["d"]}}),
    ("/v1/moderations", {"json": {"model": "omni-moderation-latest", "input": "hi"}}),
])
def test_all_new_endpoints_require_auth(ctx, path, kwargs):
    with TestClient(create_app(ctx)) as client:
        r = client.post(path, **kwargs)
    assert r.status_code == 401


@respx.mock
def test_image_edits_rejects_text_plain_and_oversized_upload(ctx, monkeypatch):
    ctx.db.add_key("openai", "k1", ctx.box.seal("oai-secret"))
    with TestClient(create_app(ctx)) as client:
        bad_mime = client.post(
            "/v1/images/edits",
            headers=AUTH,
            data={"model": "gpt-image-1", "prompt": "edit"},
            files={"image": ("pic.txt", b"not-an-image", "text/plain")},
        )
        assert bad_mime.status_code == 400

        monkeypatch.setattr("synckey.images.MAX_BYTES", 10)
        too_big = client.post(
            "/v1/images/edits",
            headers=AUTH,
            data={"model": "gpt-image-1", "prompt": "edit"},
            files={"image": ("pic.png", PNG_BYTES, "image/png")},
        )
        assert too_big.status_code == 413


@respx.mock
def test_timeout_and_upstream_error_masking_on_image_generations(ctx):
    ctx.db.add_key("openai", "k1", ctx.box.seal("s1"))
    ctx.db.add_key("openai", "k2", ctx.box.seal("s2"))
    route = respx.post("https://api.openai.com/v1/images/generations").mock(
        side_effect=[
            httpx.ReadTimeout("timed out"),
            httpx.Response(503, text="secret-upstream-stacktrace"),
        ]
    )
    with TestClient(create_app(ctx)) as client:
        r = client.post(
            "/v1/images/generations",
            headers=AUTH,
            json={"model": "dall-e-3", "prompt": "sunset"},
        )
    assert r.status_code == 503
    assert route.call_count == 2
    assert "secret-upstream-stacktrace" not in r.text
    assert ctx.db.recent_usage()[0]["error"] == "HTTP 503 from openai."


def test_db_migrates_legacy_usage_table_cleanly(tmp_path):
    import sqlite3
    from synckey.db import Database

    db_file = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_file)
    conn.execute(
        "CREATE TABLE usage (id INTEGER PRIMARY KEY, ts REAL NOT NULL, provider TEXT NOT NULL, "
        "model TEXT NOT NULL, key_id INTEGER, prompt_tokens INTEGER NOT NULL DEFAULT 0, "
        "completion_tokens INTEGER NOT NULL DEFAULT 0, total_tokens INTEGER NOT NULL DEFAULT 0, "
        "cost_usd REAL, status_code INTEGER NOT NULL DEFAULT 0, latency_ms INTEGER NOT NULL DEFAULT 0, "
        "stream INTEGER NOT NULL DEFAULT 0, tier INTEGER, error TEXT)"
    )
    conn.execute(
        "INSERT INTO usage (ts, provider, model, total_tokens) VALUES (1.0, 'openai', 'gpt-4o', 10)"
    )
    conn.commit()
    conn.close()

    db = Database(db_file)
    cols = {r["name"] for r in db.conn.execute("PRAGMA table_info(usage)").fetchall()}
    for expected in ("audio_seconds", "capability", "reasoning_tokens", "characters", "images", "documents"):
        assert expected in cols
    assert db.usage_totals()["total_tokens"] == 10
    db.close()


@respx.mock
def test_per_capability_model_priority_and_fallback(ctx):
    ctx.db.add_key("gemini", "g1", ctx.box.seal("gem-secret"))
    ctx.db.add_key("nvidia", "n1", ctx.box.seal("nv-secret"))
    ctx.prefs.set_capability_models("vision", ["gemini-3.5-flash-lite", "nvidia/nemotron-3.5-super-vl-120b-a12b"])
    ctx.router.reload_prefs()

    gem = respx.post("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions").mock(
        return_value=httpx.Response(429, headers={"Retry-After": "10"}, json={"error": "rate limit"})
    )
    nv = respx.post("https://integrate.api.nvidia.com/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "chat-nv",
                "model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "Red"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
            },
        )
    )

    with TestClient(create_app(ctx)) as client:
        # Model omitted -> uses vision capability priority list and falls back from Gemini 429 to NVIDIA
        r = client.post(
            "/v1/images/understand",
            headers=AUTH,
            json={"prompt": "What color?", "image": PNG_B64},
        )
    assert r.status_code == 200
    data = r.json()
    assert data["provider"] == "nvidia"
    assert data["text"] == "Red"
    assert gem.call_count == 1 and nv.call_count == 1
    rows = ctx.db.recent_usage()
    assert rows[0]["provider"] == "nvidia" and rows[0]["model"] == "nvidia/nemotron-3.5-super-vl-120b-a12b"

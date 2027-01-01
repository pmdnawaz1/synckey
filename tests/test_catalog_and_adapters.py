"""Tests for bundled catalog JSON, first-run SQLite seeding, adapters, probe, and models.dev."""

from __future__ import annotations

import json
import re
from pathlib import Path

from synckey.adapters import (
    SUPPORTED_PROTOCOLS,
    AdapterError,
    dry_run_custom_spec,
    find_text_candidates,
    find_token_candidates,
    normalize_response,
    prepare_request,
    validate_custom_spec,
)
from synckey.catalog import load_models_seed, load_protocols_seed, load_providers_seed
from synckey.config import Settings
from synckey.context import merged_providers
from synckey.db import Database
from synckey.models_dev import parse_selection, slim_catalog
from synckey.probe import detect_protocol_from_models_dev
from synckey.providers import BUILTIN, Provider


def test_catalog_providers_json_integrity():
    provs = load_providers_seed()
    assert len(provs) >= 15
    ids = [p["id"] for p in provs]
    assert len(ids) == len(set(ids))
    for p in provs:
        assert p["base_url"].startswith(("http://", "https://"))
        assert p["protocol"] in SUPPORTED_PROTOCOLS
        for rx in p.get("patterns", ()):
            re.compile(rx)
        for rx in p.get("transcription_models", ()):
            re.compile(rx)
    assert BUILTIN["groq"].strip_assistant_reasoning is True
    assert BUILTIN["groq"].max_request_tokens == 8000
    assert BUILTIN["groq"].request_limit_note == "on_demand"
    assert BUILTIN["groq"].transcription_path == "/audio/transcriptions"
    assert BUILTIN["groq"].matches_transcription("whisper-large-v3-turbo")
    assert BUILTIN["github"].models_path == "/catalog/models"
    assert BUILTIN["anthropic"].auth == "x-api-key"


def test_catalog_models_and_protocols_integrity():
    models = load_models_seed()
    assert models["tiers"] and models["prices"]
    for pat, tier in models["tiers"]:
        re.compile(pat)
        assert tier in {"frontier", "high", "mid", "low"}
    for pat, pair in models["prices"]:
        re.compile(pat)
        assert isinstance(pair, list) and len(pair) == 2
        assert all(isinstance(v, (int, float)) and v >= 0 for v in pair)

    proto = load_protocols_seed()
    assert proto["anthropic_version"]
    for url in proto["sources"].values():
        assert url.startswith("https://")
    assert proto["unsupported_npm"]
    assert proto["text_key_priority"] and proto["demoted_keys"] and proto["token_keywords"]


def test_sqlite_seed_once_preserves_deletes_and_edits(tmp_path: Path):
    db_file = tmp_path / "synckey.db"
    db = Database(db_file)
    assert db.get_meta("catalog_seeded_v1") == "1"
    seeded_count = len(db.list_custom_providers())
    assert seeded_count == len(load_providers_seed())

    groq = db.get_custom_provider("groq")
    assert groq is not None
    assert groq["source"] == "seed"
    assert groq["options"]["strip_assistant_reasoning"] is True
    assert groq["options"]["max_request_tokens"] == 8000
    assert groq["options"]["transcription_path"] == "/audio/transcriptions"

    nvidia = db.get_custom_provider("nvidia")
    assert nvidia is not None
    nvidia["name"] = "Custom NVIDIA"
    nvidia["source"] = "manual"
    db.upsert_custom_provider(nvidia)

    assert db.delete_custom_provider("xai") is True
    db.close()

    # Re-opening must NOT re-seed deleted xai or overwrite edited nvidia.
    db2 = Database(db_file)
    assert db2.get_custom_provider("xai") is None
    assert db2.get_custom_provider("nvidia")["name"] == "Custom NVIDIA"
    assert len(db2.list_custom_providers()) == seeded_count - 1

    # force=True restores deleted seeds without overwriting user edits.
    restored = db2.seed_default_providers(force=True)
    assert restored == 1
    assert db2.get_custom_provider("xai") is not None
    assert db2.get_custom_provider("nvidia")["name"] == "Custom NVIDIA"
    db2.close()

    ro = Database(db_file, read_only=True)
    assert len(ro.list_custom_providers()) == seeded_count
    ro.close()


def test_merged_providers_preserves_empty_chat_path_and_notes(tmp_path: Path):
    db_file = tmp_path / "synckey.db"
    db = Database(db_file)
    db.upsert_custom_provider({
        "id": "myanth",
        "name": "My Anthropic",
        "base_url": "https://api.example.invalid/v1",
        "protocol": "anthropic",
        "auth": "x-api-key",
        "chat_path": "",
        "source": "manual",
    })
    assert db.get_custom_provider("myanth")["chat_path"] == ""

    settings = Settings()
    settings.custom_providers = [{"id": "groq", "base_url": "https://override.example/v1"}]
    mp = merged_providers(settings, db)
    assert mp["myanth"].effective_chat_path() == "/messages"
    assert "org-namespaced" in mp["nvidia"].notes
    assert mp["groq"].base_url == "https://override.example/v1"
    assert mp["groq"].strip_assistant_reasoning is True
    db.close()


def test_detect_protocol_from_models_dev():
    assert detect_protocol_from_models_dev("@ai-sdk/openai-compatible", "") == ("openai", "bearer", "OpenAI-compatible")
    assert detect_protocol_from_models_dev("@ai-sdk/anthropic", "") == ("anthropic", "x-api-key", "Anthropic Messages API")
    assert detect_protocol_from_models_dev("@ai-sdk/google", "") == ("gemini", "x-goog-api-key", "Google Gemini native API")
    proto, _auth, note = detect_protocol_from_models_dev("@ai-sdk/amazon-bedrock", "")
    assert proto is None and "Bedrock" in note


def test_custom_adapter_candidates_validation_and_errors():
    cands = find_text_candidates({"id": "abc-123", "status": "ok", "result": {"answer": "Hello world"}})
    assert cands[0][0] == "result.answer"

    tcands = find_token_candidates({"usage_info": {"prompt_tokens": 10, "output_tokens": 5}, "latency_ms": 200})
    tpaths = [p for p, _ in tcands]
    assert "usage_info.prompt_tokens" in tpaths and "usage_info.output_tokens" in tpaths
    assert "latency_ms" not in tpaths

    bad_errs = validate_custom_spec({"chat_path": "/x", "res_text_path": "a.b", "req_template": {"p": "{{eval}}"}})
    assert bad_errs and "eval" in bad_errs[0]

    spec = {
        "chat_path": "/chat",
        "res_text_path": "result.answer",
        "res_in_tokens_path": "usage.in",
        "res_out_tokens_path": "usage.out",
        "res_error_path": "error.msg",
        "req_template": {"version": 2, "prompt": "{{prompt}}", "model": "{{model}}"},
    }
    text, tokens = dry_run_custom_spec(spec, {"result": {"answer": "ok"}, "usage": {"in": 4, "out": 6}})
    assert text == "ok" and tokens == (4, 6, 10)

    prov = Provider(id="cust", name="Cust", base_url="https://example.invalid", protocol="custom", custom_spec=spec)
    req = prepare_request(prov, "k", "/chat/completions", {"model": "m1", "messages": [{"role": "user", "content": "hi"}]}, stream=False)
    assert req.body == {"version": 2, "prompt": "hi", "model": "m1"}

    try:
        normalize_response(prov, "m1", json.dumps({"error": {"msg": "boom"}}).encode())
        raise AssertionError("expected AdapterError on HTTP-200 error payload")
    except AdapterError as exc:
        assert "boom" in str(exc)

    try:
        normalize_response(prov, "m1", json.dumps({"status": "ok"}).encode())
        raise AssertionError("expected AdapterError on missing res_text_path")
    except AdapterError:
        pass


def test_models_dev_slim_and_selection():
    slim = slim_catalog({
        "good": {
            "id": "good",
            "name": "Good",
            "api": "https://api.good.example/v1",
            "npm": "@ai-sdk/openai-compatible",
            "env": ["GOOD_KEY"],
            "models": {
                "m1": {"id": "m1", "cost": {"input": 1.0, "output": 2.0}},
                "m2": {"id": "m2", "cost": {"input": -1.0, "output": float("nan")}},
            },
        },
        "bad": {"id": "bad", "name": "Bad", "api": "javascript:alert(1)", "models": {}},
    })
    assert slim["bad"]["api"] == ""
    assert slim["good"]["models"][0]["in"] == 1.0
    assert slim["good"]["models"][0]["out"] == 2.0
    assert "in" not in slim["good"]["models"][1]
    assert parse_selection("1,3-4", 5) == [0, 2, 3]

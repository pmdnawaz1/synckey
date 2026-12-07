from synckey.providers import BUILTIN, match_by_pattern, split_provider_prefix


def test_known_providers_present():
    for pid in ("gemini", "groq", "cerebras", "nvidia", "github", "cohere", "anthropic"):
        assert pid in BUILTIN


def test_explicit_prefix_splits_known_provider():
    pid, bare = split_provider_prefix("groq/llama-3.3-70b-versatile", set(BUILTIN))
    assert pid == "groq"
    assert bare == "llama-3.3-70b-versatile"


def test_org_namespace_is_not_a_provider_prefix():
    # "meta" is an org, not a registered provider -> model passes through intact.
    pid, bare = split_provider_prefix("meta/llama-3.3-70b-instruct", set(BUILTIN))
    assert pid is None
    assert bare == "meta/llama-3.3-70b-instruct"


def test_pattern_detection_unambiguous_names():
    assert match_by_pattern("gemini-2.0-flash", BUILTIN) == "gemini"
    assert match_by_pattern("command-r-plus", BUILTIN) == "cohere"
    assert match_by_pattern("gpt-4o", BUILTIN) == "openai"
    assert match_by_pattern("grok-2", BUILTIN) == "xai"
    assert match_by_pattern("claude-sonnet-4-6", BUILTIN) == "anthropic"


def test_auth_headers():
    assert BUILTIN["groq"].auth_headers("abc") == {"Authorization": "Bearer abc"}
    assert BUILTIN["anthropic"].auth_headers("abc") == {"x-api-key": "abc"}


def test_groq_strips_assistant_reasoning_only():
    body = {
        "messages": [
            {"role": "user", "content": "hi", "reasoning_content": "keep me"},
            {
                "role": "assistant",
                "content": "ok",
                "reasoning_content": "drop me",
                "reasoning": "drop me too",
            },
            {"role": "tool", "content": "done", "reasoning_content": "keep me"},
        ]
    }
    BUILTIN["groq"].sanitize_messages(body)
    assert "reasoning_content" in body["messages"][0]
    assert "reasoning_content" not in body["messages"][1]
    assert "reasoning" not in body["messages"][1]
    assert "reasoning_content" in body["messages"][2]


def test_providers_without_flag_keep_reasoning():
    body = {
        "messages": [
            {
                "role": "assistant",
                "content": "ok",
                "reasoning_content": "keep me",
                "reasoning": "keep me",
            }
        ]
    }
    BUILTIN["openai"].sanitize_messages(body)
    assert body["messages"][0]["reasoning_content"] == "keep me"
    assert body["messages"][0]["reasoning"] == "keep me"


def test_capability_classification_and_negative_cases():
    openai = BUILTIN["openai"]
    assert openai.matches_capability("chat", "gpt-4o")
    assert openai.matches_capability("vision", "gpt-4o")
    assert openai.matches_capability("tool_calling", "gpt-4o")
    assert not openai.matches_capability("reasoning", "gpt-4o")
    assert not openai.matches_capability("vision", "gpt-3.5-turbo")

    assert openai.matches_capability("reasoning", "o3")
    assert openai.matches_capability("planning", "o3")
    assert openai.matches_capability("image_generation", "dall-e-3")
    assert not openai.matches_capability("image_editing", "dall-e-3")
    assert openai.matches_capability("image_editing", "gpt-image-1")
    assert openai.matches_capability("translation", "whisper-1")
    assert not openai.matches_capability("translation", "gpt-4o-transcribe")
    assert openai.matches_capability("speech", "tts-1-hd")
    assert openai.matches_capability("moderation", "omni-moderation-latest")

    groq = BUILTIN["groq"]
    assert groq.matches_capability("transcription", "whisper-large-v3-turbo")
    assert groq.matches_capability("translation", "whisper-large-v3")
    assert not groq.matches_capability("translation", "whisper-large-v3-turbo")

    cohere = BUILTIN["cohere"]
    assert cohere.matches_capability("rerank", "rerank-v3.5")
    assert cohere.capability_path("rerank") == "/rerank"
    assert BUILTIN["nvidia"].capability_path("rerank") == "/ranking"


def test_custom_provider_capabilities(synckey_home):
    from synckey.config import Settings
    from synckey.context import merged_providers

    s = Settings(custom_providers=[{
        "id": "myimg",
        "base_url": "https://img.example.com/v1",
        "capabilities": {
            "image_generation": {"path": "/gen", "models": ["flux-custom"]},
        },
    }])
    provs = merged_providers(s)
    assert provs["myimg"].matches_capability("image_generation", "flux-custom")
    assert provs["myimg"].capability_path("image_generation") == "/gen"

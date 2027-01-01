"""Built-in provider registry.

Every provider exposes an OpenAI-compatible REST surface, so one adapter (base
URL plus a bearer key) reaches all of them. Patterns are compiled once at
construction and only used as a fallback when prefix and live-index routing miss.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Pattern

from .catalog import load_providers_seed


@dataclass
class Provider:
    id: str
    name: str
    base_url: str
    models_path: str = "/models"
    env: tuple[str, ...] = ()
    patterns: tuple[str, ...] = ()
    auth: str = "bearer"  # "bearer" | "x-api-key" | "query:<param>" | "none"
    signup: str = ""
    notes: str = ""
    strip_assistant_reasoning: bool = False
    max_request_tokens: int | None = None
    request_limit_note: str = ""
    transcription_path: str | None = None
    transcription_models: tuple[str, ...] = ()
    protocol: str = "openai"  # "openai" | "anthropic" | "gemini" | "custom"
    chat_path: str = ""       # empty -> protocol default
    extra_headers: dict[str, str] = field(default_factory=dict)
    custom_spec: dict | None = None
    source: str = "seed"      # "seed" | "toml" | "models.dev" | "probe" | "import" | "manual"
    last_verified_at: float | None = None
    last_latency_ms: int | None = None
    caps: dict = field(default_factory=dict)
    _rx: list[Pattern[str]] = field(default_factory=list, init=False, repr=False, compare=False)
    _transcription_rx: list[Pattern[str]] = field(default_factory=list, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self._rx = [re.compile(p, re.IGNORECASE) for p in self.patterns]
        self._transcription_rx = [re.compile(p, re.IGNORECASE) for p in self.transcription_models]

    def matches(self, model: str) -> bool:
        return any(rx.search(model) for rx in self._rx)

    def matches_transcription(self, model: str) -> bool:
        return bool(self.transcription_path) and any(rx.fullmatch(model) for rx in self._transcription_rx)

    def effective_chat_path(self) -> str:
        if self.chat_path:
            return self.chat_path if self.chat_path.startswith("/") else "/" + self.chat_path
        if self.protocol == "anthropic":
            return "/messages"
        if self.protocol == "gemini":
            return "/models/{model}:generateContent"
        if self.protocol == "custom" and isinstance(self.custom_spec, dict):
            cp = str(self.custom_spec.get("chat_path") or "/chat/completions")
            return cp if cp.startswith("/") else "/" + cp
        return "/chat/completions"

    def auth_headers(self, secret: str) -> dict[str, str]:
        headers = dict(self.extra_headers)
        if self.protocol == "custom" and isinstance(self.custom_spec, dict):
            custom_hdr = str(self.custom_spec.get("auth_header") or "").strip()
            if custom_hdr:
                prefix = str(self.custom_spec.get("auth_prefix", ""))
                if secret:
                    headers[custom_hdr] = f"{prefix}{secret}"
                return headers
        if self.auth == "none" or not secret:
            return headers
        if self.auth == "bearer":
            headers["Authorization"] = f"Bearer {secret}"
        elif self.auth == "x-api-key":
            headers["x-api-key"] = secret
        elif self.auth == "x-goog-api-key":
            headers["x-goog-api-key"] = secret
        return headers

    def auth_params(self, secret: str) -> dict[str, str]:
        if self.auth == "none" or not secret:
            return {}
        if self.auth.startswith("query:"):
            return {self.auth.split(":", 1)[1]: secret}
        return {}

    def sanitize_messages(self, body: dict) -> None:
        """Drop reasoning fields from assistant messages when upstream rejects them.

        Groq returns HTTP 400 for `reasoning_content`/`reasoning` on input, which
        breaks clients that replay a model's reasoning on the next tool turn.
        Providers that accept reasoning leave the request untouched.
        """
        if not self.strip_assistant_reasoning:
            return
        messages = body.get("messages")
        if not isinstance(messages, list):
            return
        for message in messages:
            if isinstance(message, dict) and message.get("role") == "assistant":
                message.pop("reasoning_content", None)
                message.pop("reasoning", None)


def provider_from_spec(spec: dict, previous: Provider | None = None, default_source: str = "seed") -> Provider:
    opts = spec.get("options") if isinstance(spec.get("options"), dict) else {}
    caps = dict(spec.get("caps") or {})
    return Provider(
        id=str(spec["id"]).strip().lower(),
        name=spec.get("name", spec["id"]),
        base_url=str(spec["base_url"]).rstrip("/"),
        models_path=spec.get("models_path", "/models"),
        env=tuple(spec.get("env", ())),
        patterns=tuple(spec.get("patterns", opts.get("patterns", ()))),
        auth=spec.get("auth", "bearer"),
        signup=spec.get("signup", ""),
        notes=str(spec.get("notes") or caps.get("notes") or ""),
        strip_assistant_reasoning=spec.get(
            "strip_assistant_reasoning",
            opts.get(
                "strip_assistant_reasoning",
                previous.strip_assistant_reasoning if previous else False,
            ),
        ),
        max_request_tokens=spec.get(
            "max_request_tokens",
            opts.get("max_request_tokens", previous.max_request_tokens if previous else None),
        ),
        request_limit_note=spec.get(
            "request_limit_note",
            opts.get("request_limit_note", previous.request_limit_note if previous else ""),
        ),
        transcription_path=spec.get(
            "transcription_path",
            opts.get("transcription_path", previous.transcription_path if previous else None),
        ),
        transcription_models=tuple(
            spec.get(
                "transcription_models",
                opts.get("transcription_models", previous.transcription_models if previous else ()),
            )
        ),
        protocol=str(spec.get("protocol") or (previous.protocol if previous else "openai")).lower(),
        chat_path=str(spec.get("chat_path") or (previous.chat_path if previous else "")),
        extra_headers=dict(spec.get("extra_headers") or spec.get("headers") or {}),
        custom_spec=spec.get("custom_spec"),
        source=str(spec.get("source") or default_source),
        last_verified_at=spec.get("last_verified_at"),
        last_latency_ms=spec.get("last_latency_ms"),
        caps=caps,
    )


def load_builtin_providers() -> dict[str, Provider]:
    return {
        str(spec["id"]).strip().lower(): provider_from_spec(spec, default_source="seed")
        for spec in load_providers_seed()
        if isinstance(spec, dict) and spec.get("id") and spec.get("base_url")
    }


# Loaded from catalog/providers.json (offline seed, zero hardcoded providers in Python).
BUILTIN: dict[str, Provider] = load_builtin_providers()


def split_provider_prefix(model: str, known_ids: set[str]) -> tuple[str | None, str]:
    """Split a provider/model prefix when the head is a registered provider.

    Org-namespaced names like meta/llama-3.3-70b are left intact because meta is
    not a registered provider.
    """
    if "/" in model:
        head, tail = model.split("/", 1)
        if head.lower() in known_ids:
            return head.lower(), tail
    return None, model


def match_by_pattern(model: str, providers: dict[str, Provider]) -> str | None:
    for pid, prov in providers.items():
        if prov.matches(model):
            return pid
    return None

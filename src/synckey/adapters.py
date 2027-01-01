"""Outbound wire-protocol adapters for synckey.

Supports four outbound protocols behind one clean interface:
    openai     pass-through OpenAI Chat Completions (default)
    anthropic  native Anthropic Messages API (/messages)
    gemini     native Google Gemini API (/models/{model}:generateContent)
    custom     declarative JSON request/response mapping (zero eval)

All adapters accept an OpenAI-style chat body and normalize responses back to
OpenAI JSON / SSE shape so routing, failover, cooling, usage, and cost work
identically across every provider.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any

import orjson

from .catalog import load_protocols_seed
from .providers import Provider

_PROTOCOLS = load_protocols_seed()
ANTHROPIC_VERSION = str(_PROTOCOLS.get("anthropic_version", "2023-06-01"))
SUPPORTED_PROTOCOLS = ("openai", "anthropic", "gemini", "custom")
ALLOWED_PLACEHOLDERS = frozenset(
    {"model", "prompt", "system", "messages", "max_tokens", "temperature", "top_p", "stream"}
)
_PLACEHOLDER_FULL_RE = re.compile(r"^\{\{([a-z_]+)\}\}$")
_PLACEHOLDER_INLINE_RE = re.compile(r"\{\{([a-z_]+)\}\}")
_PATH_PART_RE = re.compile(r"^[A-Za-z0-9_$-]+$")

_TEXT_KEY_PRIORITY = tuple(_PROTOCOLS.get("text_key_priority", ()))
_DEMOTED_KEYS = frozenset(_PROTOCOLS.get("demoted_keys", ()))
_TOKEN_KEYWORDS = tuple(_PROTOCOLS.get("token_keywords", ()))


class AdapterError(ValueError):
    """Raised when a custom provider spec or upstream payload is invalid."""


@dataclass
class PreparedRequest:
    url: str
    headers: dict[str, str]
    params: dict[str, str]
    body: dict[str, Any]
    stream: bool


def _join_url(base_url: str, path: str) -> str:
    base = base_url.rstrip("/")
    p = path if path.startswith("/") else "/" + path
    # Avoid duplicating /v1 when base_url already ends with /v1.
    if base.endswith("/v1") and p.startswith("/v1/"):
        p = p[3:]
    return base + p


def get_path(obj: Any, path: str) -> Any:
    """Safely read a dot/index path like ``result.answer`` or ``choices.0.text``."""
    if not path:
        return None
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict):
            if part not in cur:
                return None
            cur = cur[part]
        elif isinstance(cur, list):
            if not part.isdigit():
                return None
            idx = int(part)
            if idx < 0 or idx >= len(cur):
                return None
            cur = cur[idx]
        else:
            return None
    return cur


def _valid_path(path: str) -> bool:
    if not path or not isinstance(path, str):
        return False
    parts = path.split(".")
    return all(_PATH_PART_RE.match(p) for p in parts)


def validate_custom_spec(spec: dict) -> list[str]:
    """Return a list of validation errors for a custom protocol spec (empty = valid)."""
    errors: list[str] = []
    if not isinstance(spec, dict):
        return ["custom_spec must be a JSON object."]
    chat_path = spec.get("chat_path")
    if not isinstance(chat_path, str) or not chat_path.strip().startswith("/"):
        errors.append("custom_spec.chat_path must start with '/'.")
    res_text_path = spec.get("res_text_path")
    if not isinstance(res_text_path, str) or not _valid_path(res_text_path):
        errors.append("custom_spec.res_text_path must be a valid dot/index path (e.g. 'result.answer').")
    for opt in ("res_in_tokens_path", "res_out_tokens_path", "res_total_tokens_path", "res_error_path", "res_models_path"):
        val = spec.get(opt)
        if val not in (None, "") and not _valid_path(str(val)):
            errors.append(f"custom_spec.{opt} must be a valid dot/index path.")
    tmpl = spec.get("req_template")
    if not isinstance(tmpl, dict) or not tmpl:
        errors.append("custom_spec.req_template must be a non-empty JSON object.")
    else:
        for found in _find_placeholders(tmpl):
            if found not in ALLOWED_PLACEHOLDERS:
                errors.append(
                    f"Unsupported placeholder '{{{{{found}}}}}' in req_template. "
                    f"Allowed: {', '.join(sorted(ALLOWED_PLACEHOLDERS))}"
                )
    return errors


def _find_placeholders(node: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(node, str):
        for m in _PLACEHOLDER_INLINE_RE.finditer(node):
            found.add(m.group(1))
    elif isinstance(node, dict):
        for v in node.values():
            found.update(_find_placeholders(v))
    elif isinstance(node, list):
        for v in node:
            found.update(_find_placeholders(v))
    return found


def _render_template(node: Any, values: dict[str, Any]) -> Any:
    """Safely substitute ``{{placeholder}}`` tokens in a JSON structure (no eval)."""
    if isinstance(node, str):
        m = _PLACEHOLDER_FULL_RE.match(node)
        if m:
            return values.get(m.group(1))
        if "{{" in node:
            def _sub(match: re.Match) -> str:
                val = values.get(match.group(1))
                return "" if val is None else str(val)
            return _PLACEHOLDER_INLINE_RE.sub(_sub, node)
        return node
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        for k, v in node.items():
            rendered = _render_template(v, values)
            # Omit optional keys whose sole value was a missing placeholder.
            if rendered is None and isinstance(v, str) and _PLACEHOLDER_FULL_RE.match(v):
                continue
            out[k] = rendered
        return out
    if isinstance(node, list):
        return [_render_template(item, values) for item in node]
    return node


def _extract_text_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
        return "\n".join(parts)
    return "" if content is None else str(content)


def _split_messages(messages: list[dict]) -> tuple[str, list[dict]]:
    system_parts: list[str] = []
    rest: list[dict] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "user")
        if role == "system":
            txt = _extract_text_content(msg.get("content"))
            if txt:
                system_parts.append(txt)
        else:
            rest.append(msg)
    return "\n\n".join(system_parts), rest


def _last_user_prompt(messages: list[dict]) -> str:
    for msg in reversed(messages):
        if isinstance(msg, dict) and msg.get("role") == "user":
            return _extract_text_content(msg.get("content"))
    return _extract_text_content(messages[-1].get("content")) if messages else ""


# ---------------------------------------------------------------------------
# Sample JSON candidate helpers (for hardened custom mapping wizard)
# ---------------------------------------------------------------------------

def find_text_candidates(sample: Any) -> list[tuple[str, str]]:
    """Return ranked (dot_path, preview_text) string candidates from sample JSON."""
    hits: list[tuple[int, str, str]] = []

    def _walk(node: Any, path: str, leaf_key: str) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                p = f"{path}.{k}" if path else str(k)
                _walk(v, p, str(k).lower())
        elif isinstance(node, list):
            for idx, v in enumerate(node[:10]):
                p = f"{path}.{idx}" if path else str(idx)
                _walk(v, p, leaf_key)
        elif isinstance(node, str) and node.strip():
            score = 0
            if leaf_key in _DEMOTED_KEYS:
                score -= 20
            for rank, name in enumerate(_TEXT_KEY_PRIORITY):
                if leaf_key == name:
                    score += 50 - rank
                    break
                if name in leaf_key:
                    score += 20 - rank
                    break
            if len(node) > 12:
                score += 5
            preview = node.replace("\n", " ").strip()
            if len(preview) > 60:
                preview = preview[:57] + "..."
            hits.append((score, path, preview))

    _walk(sample, "", "")
    hits.sort(key=lambda item: (-item[0], item[1]))
    return [(p, prev) for _, p, prev in hits]


def find_token_candidates(sample: Any) -> list[tuple[str, int]]:
    """Return numeric leaf paths matching token-related key names."""
    hits: list[tuple[str, int]] = []

    def _walk(node: Any, path: str, leaf_key: str) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                p = f"{path}.{k}" if path else str(k)
                _walk(v, p, str(k).lower())
        elif isinstance(node, list):
            for idx, v in enumerate(node[:10]):
                p = f"{path}.{idx}" if path else str(idx)
                _walk(v, p, leaf_key)
        elif type(node) is int and node >= 0:
            if any(kw in leaf_key for kw in _TOKEN_KEYWORDS):
                hits.append((path, node))

    _walk(sample, "", "")
    return hits


def dry_run_custom_spec(spec: dict, sample_response: Any) -> tuple[str, tuple[int, int, int]]:
    """Validate and execute a custom spec against a sample response."""
    errs = validate_custom_spec(spec)
    if errs:
        raise AdapterError("; ".join(errs))
    text, tokens, _ = _extract_custom_response(spec, sample_response)
    return text, tokens


# ---------------------------------------------------------------------------
# Request preparation
# ---------------------------------------------------------------------------

def prepare_request(
    provider: Provider,
    secret: str,
    path: str,
    body: dict[str, Any],
    *,
    stream: bool,
) -> PreparedRequest:
    proto = (provider.protocol or "openai").lower()
    model = str(body.get("model") or "")
    headers = {"Content-Type": "application/json", **provider.auth_headers(secret)}
    params = provider.auth_params(secret)

    if proto == "openai" or path != "/chat/completions":
        chat_path = provider.effective_chat_path() if path == "/chat/completions" else path
        out_body = dict(body)
        provider.sanitize_messages(out_body)
        return PreparedRequest(
            url=_join_url(provider.base_url, chat_path),
            headers=headers,
            params=params,
            body=out_body,
            stream=stream,
        )

    if proto == "anthropic":
        return _prepare_anthropic(provider, secret, headers, params, body, stream)

    if proto == "gemini":
        return _prepare_gemini(provider, secret, headers, params, body, model, stream)

    if proto == "custom":
        return _prepare_custom(provider, headers, params, body, model, stream)

    raise AdapterError(f"Unsupported protocol '{proto}' for provider '{provider.id}'.")


def _prepare_anthropic(
    provider: Provider,
    secret: str,
    headers: dict[str, str],
    params: dict[str, str],
    body: dict[str, Any],
    stream: bool,
) -> PreparedRequest:
    # Ensure Anthropic headers are present even if auth was configured as bearer.
    headers.pop("Authorization", None)
    if secret:
        headers["x-api-key"] = secret
    headers.setdefault("anthropic-version", ANTHROPIC_VERSION)

    system_text, non_sys = _split_messages(body.get("messages") or [])
    messages: list[dict[str, Any]] = []
    for msg in non_sys:
        role = str(msg.get("role") or "user")
        if role not in ("user", "assistant"):
            role = "user"
        text = _extract_text_content(msg.get("content"))
        messages.append({"role": role, "content": text})

    out: dict[str, Any] = {
        "model": body["model"],
        "messages": messages,
        "max_tokens": int(body.get("max_tokens") or body.get("max_completion_tokens") or 1024),
    }
    if system_text:
        out["system"] = system_text
    if body.get("temperature") is not None:
        out["temperature"] = body["temperature"]
    if body.get("top_p") is not None:
        out["top_p"] = body["top_p"]
    if body.get("stop"):
        stop = body["stop"]
        out["stop_sequences"] = [stop] if isinstance(stop, str) else list(stop)
    if stream:
        out["stream"] = True

    return PreparedRequest(
        url=_join_url(provider.base_url, provider.effective_chat_path()),
        headers=headers,
        params=params,
        body=out,
        stream=stream,
    )


def _prepare_gemini(
    provider: Provider,
    secret: str,
    headers: dict[str, str],
    params: dict[str, str],
    body: dict[str, Any],
    model: str,
    stream: bool,
) -> PreparedRequest:
    if secret and not params and "x-goog-api-key" not in headers:
        headers.pop("Authorization", None)
        headers["x-goog-api-key"] = secret

    system_text, non_sys = _split_messages(body.get("messages") or [])
    contents: list[dict[str, Any]] = []
    for msg in non_sys:
        role = "model" if msg.get("role") == "assistant" else "user"
        text = _extract_text_content(msg.get("content"))
        contents.append({"role": role, "parts": [{"text": text}]})

    out: dict[str, Any] = {"contents": contents}
    if system_text:
        out["systemInstruction"] = {"parts": [{"text": system_text}]}
    gen_cfg: dict[str, Any] = {}
    if body.get("max_tokens") or body.get("max_completion_tokens"):
        gen_cfg["maxOutputTokens"] = int(body.get("max_tokens") or body.get("max_completion_tokens"))
    if body.get("temperature") is not None:
        gen_cfg["temperature"] = body["temperature"]
    if body.get("top_p") is not None:
        gen_cfg["topP"] = body["top_p"]
    if body.get("stop"):
        stop = body["stop"]
        gen_cfg["stopSequences"] = [stop] if isinstance(stop, str) else list(stop)
    if gen_cfg:
        out["generationConfig"] = gen_cfg

    action = "streamGenerateContent" if stream else "generateContent"
    bare = model[7:] if model.startswith("models/") else model
    url = _join_url(provider.base_url, f"/models/{bare}:{action}")
    if stream:
        params = {**params, "alt": "sse"}
    return PreparedRequest(url=url, headers=headers, params=params, body=out, stream=stream)


def _prepare_custom(
    provider: Provider,
    headers: dict[str, str],
    params: dict[str, str],
    body: dict[str, Any],
    model: str,
    stream: bool,
) -> PreparedRequest:
    spec = provider.custom_spec
    if not isinstance(spec, dict):
        raise AdapterError(f"Custom provider '{provider.id}' is missing custom_spec.")
    errs = validate_custom_spec(spec)
    if errs:
        raise AdapterError("; ".join(errs))

    raw_msgs = body.get("messages") or []
    system_text, non_sys = _split_messages(raw_msgs)
    values = {
        "model": model,
        "system": system_text or None,
        "prompt": _last_user_prompt(non_sys),
        "messages": raw_msgs,
        "max_tokens": body.get("max_tokens") or body.get("max_completion_tokens"),
        "temperature": body.get("temperature"),
        "top_p": body.get("top_p"),
        "stream": False,  # custom protocol uses non-chunked HTTP JSON upstream
    }
    out_body = _render_template(spec["req_template"], values)
    return PreparedRequest(
        url=_join_url(provider.base_url, str(spec["chat_path"])),
        headers=headers,
        params=params,
        body=out_body,
        stream=False,  # caller wraps result into single-chunk SSE if client requested stream
    )


# ---------------------------------------------------------------------------
# Response normalization (upstream -> OpenAI Chat Completions shape)
# ---------------------------------------------------------------------------

def _openai_completion(
    model: str,
    text: str,
    prompt_tokens: int,
    completion_tokens: int,
    finish_reason: str = "stop",
    total_tokens: int | None = None,
) -> bytes:
    total = total_tokens if total_tokens is not None else prompt_tokens + completion_tokens
    payload = {
        "id": f"chatcmpl-{uuid.uuid4().hex[:24]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": finish_reason,
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total,
        },
    }
    return orjson.dumps(payload)


def openai_sse_chunk(
    model: str,
    *,
    delta_text: str | None = None,
    role: str | None = None,
    finish_reason: str | None = None,
    usage: tuple[int, int, int] | None = None,
    cid: str = "chatcmpl-synckey",
) -> bytes:
    delta: dict[str, Any] = {}
    if role:
        delta["role"] = role
    if delta_text is not None:
        delta["content"] = delta_text
    chunk: dict[str, Any] = {
        "id": cid,
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    if usage is not None:
        chunk["usage"] = {
            "prompt_tokens": usage[0],
            "completion_tokens": usage[1],
            "total_tokens": usage[2],
        }
    return b"data: " + orjson.dumps(chunk) + b"\n\n"


def _extract_custom_response(
    spec: dict, payload: Any
) -> tuple[str, tuple[int, int, int], str]:
    err_path = spec.get("res_error_path")
    if err_path:
        err_val = get_path(payload, str(err_path))
        if err_val not in (None, "", False):
            raise AdapterError(f"Upstream error: {str(err_val)[:200]}")

    text_val = get_path(payload, str(spec["res_text_path"]))
    if text_val is None or not isinstance(text_val, (str, int, float)):
        raise AdapterError(
            f"Missing reply at '{spec['res_text_path']}' in upstream response."
        )
    text = str(text_val)

    def _int_at(key: str) -> int:
        p = spec.get(key)
        if not p:
            return 0
        v = get_path(payload, str(p))
        return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0

    pt = _int_at("res_in_tokens_path")
    ct = _int_at("res_out_tokens_path")
    tt = _int_at("res_total_tokens_path") or (pt + ct)
    return text, (pt, ct, tt), "stop"


def normalize_response(
    provider: Provider,
    model: str,
    raw_content: bytes,
) -> tuple[bytes, tuple[int, int, int]]:
    """Convert non-streaming upstream bytes to OpenAI JSON + usage tuple."""
    proto = (provider.protocol or "openai").lower()
    if proto == "openai":
        try:
            u = orjson.loads(raw_content).get("usage") or {}
            tokens = (
                int(u.get("prompt_tokens", 0) or 0),
                int(u.get("completion_tokens", 0) or 0),
                int(u.get("total_tokens", 0) or 0),
            )
        except Exception:
            tokens = (0, 0, 0)
        return raw_content, tokens

    try:
        data = orjson.loads(raw_content)
    except Exception as exc:
        raise AdapterError(f"Invalid JSON from {provider.id}: {exc}") from exc

    if proto == "anthropic":
        blocks = data.get("content") or []
        text = "".join(
            str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"
        )
        u = data.get("usage") or {}
        pt = int(u.get("input_tokens", 0) or 0)
        ct = int(u.get("output_tokens", 0) or 0)
        stop = data.get("stop_reason")
        finish = "length" if stop == "max_tokens" else "stop"
        return _openai_completion(model, text, pt, ct, finish), (pt, ct, pt + ct)

    if proto == "gemini":
        cands = data.get("candidates") or []
        parts = (((cands[0].get("content") or {}).get("parts")) or []) if cands else []
        text = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict) and "text" in p)
        u = data.get("usageMetadata") or {}
        pt = int(u.get("promptTokenCount", 0) or 0)
        ct = int(u.get("candidatesTokenCount", 0) or 0)
        tt = int(u.get("totalTokenCount", pt + ct) or (pt + ct))
        reason = (cands[0].get("finishReason") or "") if cands else ""
        finish = "length" if reason == "MAX_TOKENS" else "stop"
        return _openai_completion(model, text, pt, ct, finish, tt), (pt, ct, tt)

    if proto == "custom":
        text, tokens, finish = _extract_custom_response(provider.custom_spec or {}, data)
        return _openai_completion(model, text, tokens[0], tokens[1], finish, tokens[2]), tokens

    raise AdapterError(f"Unsupported protocol '{proto}'.")


def translate_sse_event(
    protocol: str,
    model: str,
    data_str: str,
    state: dict[str, Any],
) -> tuple[list[bytes], bool]:
    """Translate one SSE ``data:`` payload for anthropic/gemini into OpenAI SSE chunks.

    Returns ``(chunks_to_emit, done_flag)``.
    """
    proto = protocol.lower()
    cid = state.setdefault("cid", f"chatcmpl-{uuid.uuid4().hex[:20]}")
    try:
        ev = orjson.loads(data_str)
    except Exception:
        return [], False

    out: list[bytes] = []
    if proto == "anthropic":
        etype = ev.get("type")
        if etype == "message_start":
            u = (ev.get("message") or {}).get("usage") or {}
            state["pt"] = int(u.get("input_tokens", 0) or 0)
            out.append(openai_sse_chunk(model, role="assistant", cid=cid))
        elif etype == "content_block_delta":
            delta = ev.get("delta") or {}
            if delta.get("type") == "text_delta" and delta.get("text"):
                out.append(openai_sse_chunk(model, delta_text=str(delta["text"]), cid=cid))
        elif etype == "message_delta":
            u = ev.get("usage") or {}
            state["ct"] = int(u.get("output_tokens", state.get("ct", 0)) or 0)
            stop = (ev.get("delta") or {}).get("stop_reason")
            finish = "length" if stop == "max_tokens" else "stop"
            pt = state.get("pt", 0)
            ct = state.get("ct", 0)
            out.append(openai_sse_chunk(model, finish_reason=finish, usage=(pt, ct, pt + ct), cid=cid))
        elif etype == "message_stop":
            out.append(b"data: [DONE]\n\n")
            return out, True
        return out, False

    if proto == "gemini":
        cands = ev.get("candidates") or []
        u = ev.get("usageMetadata") or {}
        if u:
            state["pt"] = int(u.get("promptTokenCount", state.get("pt", 0)) or 0)
            state["ct"] = int(u.get("candidatesTokenCount", state.get("ct", 0)) or 0)
            state["tt"] = int(u.get("totalTokenCount", state["pt"] + state["ct"]) or 0)
        if not state.get("started"):
            state["started"] = True
            out.append(openai_sse_chunk(model, role="assistant", cid=cid))
        if cands:
            parts = ((cands[0].get("content") or {}).get("parts")) or []
            text = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict) and "text" in p)
            if text:
                out.append(openai_sse_chunk(model, delta_text=text, cid=cid))
            reason = cands[0].get("finishReason")
            if reason:
                finish = "length" if reason == "MAX_TOKENS" else "stop"
                pt = state.get("pt", 0)
                ct = state.get("ct", 0)
                tt = state.get("tt", pt + ct)
                out.append(openai_sse_chunk(model, finish_reason=finish, usage=(pt, ct, tt), cid=cid))
        return out, False

    return [], False


def parse_custom_models(provider: Provider, payload: Any) -> list[str]:
    spec = provider.custom_spec if isinstance(provider.custom_spec, dict) else {}
    mpath = spec.get("res_models_path")
    if not mpath:
        return []
    val = get_path(payload, str(mpath))
    if not isinstance(val, list):
        return []
    out: list[str] = []
    for item in val:
        if isinstance(item, str) and item:
            out.append(item)
        elif isinstance(item, dict):
            mid = item.get("id") or item.get("name")
            if mid:
                out.append(str(mid))
    return out


def wire_preview(provider: Provider) -> dict[str, Any]:
    """Return a secret-free summary of a provider's outbound wire shape."""
    proto = (provider.protocol or "openai").lower()
    chat_path = provider.effective_chat_path()
    chat_url = _join_url(provider.base_url, chat_path)
    models_url = _join_url(provider.base_url, provider.models_path)

    if proto == "anthropic":
        auth_desc = f"x-api-key: ***  +  anthropic-version: {ANTHROPIC_VERSION}"
        req_desc = '{"model": "<id>", "system": "...", "messages": [...], "max_tokens": 1024}'
        res_desc = "content[].text  ·  usage.input_tokens / output_tokens"
    elif proto == "gemini":
        auth_desc = "?key=***" if provider.auth.startswith("query:") else "x-goog-api-key: ***"
        req_desc = '{"systemInstruction": {...}, "contents": [...], "generationConfig": {...}}'
        res_desc = "candidates[0].content.parts[].text  ·  usageMetadata.*"
    elif proto == "custom" and isinstance(provider.custom_spec, dict):
        spec = provider.custom_spec
        hdr = spec.get("auth_header")
        if hdr:
            auth_desc = f"{hdr}: {spec.get('auth_prefix', '')}***"
        else:
            auth_desc = provider.auth if provider.auth == "none" else f"{provider.auth}: ***"
        req_desc = json.dumps(spec.get("req_template") or {})
        res_desc = (
            f"text={spec.get('res_text_path')}  "
            f"in={spec.get('res_in_tokens_path') or '—'}  "
            f"out={spec.get('res_out_tokens_path') or '—'}  "
            f"err={spec.get('res_error_path') or '—'}"
        )
    else:
        if provider.auth == "none":
            auth_desc = "none"
        elif provider.auth == "x-api-key":
            auth_desc = "x-api-key: ***"
        elif provider.auth.startswith("query:"):
            auth_desc = f"?{provider.auth.split(':', 1)[1]}=***"
        else:
            auth_desc = "Authorization: Bearer ***"
        req_desc = '{"model": "<id>", "messages": [...], "stream": ...}'
        res_desc = "choices[0].message.content  ·  usage.total_tokens"

    return {
        "protocol": proto,
        "chat_url": chat_url,
        "models_url": models_url,
        "auth": auth_desc,
        "req": req_desc,
        "res": res_desc,
    }

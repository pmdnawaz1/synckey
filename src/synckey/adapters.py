"""Adapters for native and specialist AI provider APIs."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import time
from datetime import datetime, timezone
from urllib.parse import quote, urlparse

import httpx
import orjson


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _parse_aws_credentials(secret: str) -> tuple[str, str, str | None]:
    parts = secret.split(":", 2)
    if len(parts) >= 2 and parts[0] and parts[1]:
        return parts[0], parts[1], parts[2] if len(parts) == 3 and parts[2] else None
    env_secret = os.environ.get("AWS_SECRET_ACCESS_KEY", "")
    env_token = os.environ.get("AWS_SESSION_TOKEN")
    if secret and env_secret:
        return secret, env_secret, env_token
    raise ValueError("Bedrock secret must be 'access_key:secret_key[:session_token]'.")


def aws_region() -> str:
    return (os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1").strip()


def sign_aws_v4(
    method: str,
    url: str,
    secret: str,
    *,
    service: str,
    region: str | None = None,
    body: bytes = b"",
    content_type: str | None = None,
) -> dict[str, str]:
    """Compute AWS Signature Version 4 headers for an HTTP request."""
    access_key, secret_key, session_token = _parse_aws_credentials(secret)
    reg = region or aws_region()
    now = datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")

    parsed = urlparse(url)
    host = parsed.netloc
    canonical_uri = quote(parsed.path or "/", safe="/-_.~")
    canonical_querystring = parsed.query or ""
    payload_hash = hashlib.sha256(body).hexdigest()

    headers: dict[str, str] = {
        "host": host,
        "x-amz-date": amz_date,
        "x-amz-content-sha256": payload_hash,
    }
    if content_type:
        headers["content-type"] = content_type
    if session_token:
        headers["x-amz-security-token"] = session_token

    signed_keys = sorted(headers)
    canonical_headers = "".join(f"{k}:{headers[k]}\n" for k in signed_keys)
    signed_headers = ";".join(signed_keys)

    canonical_request = "\n".join(
        [method.upper(), canonical_uri, canonical_querystring, canonical_headers, signed_headers, payload_hash]
    )
    credential_scope = f"{date_stamp}/{reg}/{service}/aws4_request"
    string_to_sign = "\n".join(
        ["AWS4-HMAC-SHA256", amz_date, credential_scope, hashlib.sha256(canonical_request.encode("utf-8")).hexdigest()]
    )

    k_date = _hmac_sha256(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, reg)
    k_service = _hmac_sha256(k_region, service)
    k_signing = _hmac_sha256(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    out = {
        "Authorization": (
            f"AWS4-HMAC-SHA256 Credential={access_key}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        ),
        "x-amz-date": amz_date,
        "x-amz-content-sha256": payload_hash,
    }
    if content_type:
        out["Content-Type"] = content_type
    if session_token:
        out["x-amz-security-token"] = session_token
    return out


def bedrock_converse_payload(body: dict) -> dict:
    """Convert an OpenAI chat-completions request dict to AWS Bedrock Converse format."""
    system_blocks: list[dict] = []
    messages: list[dict] = []
    for msg in body.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role", "user")
        content = msg.get("content", "")
        text = content if isinstance(content, str) else "".join(
            p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text"
        )
        if role == "system":
            if text:
                system_blocks.append({"text": text})
        else:
            mapped_role = "assistant" if role == "assistant" else "user"
            messages.append({"role": mapped_role, "content": [{"text": text}]})

    payload: dict = {"messages": messages}
    if system_blocks:
        payload["system"] = system_blocks

    inf_cfg: dict = {}
    if isinstance(body.get("max_tokens"), int):
        inf_cfg["maxTokens"] = body["max_tokens"]
    if isinstance(body.get("temperature"), (int, float)):
        inf_cfg["temperature"] = body["temperature"]
    if isinstance(body.get("top_p"), (int, float)):
        inf_cfg["topP"] = body["top_p"]
    if inf_cfg:
        payload["inferenceConfig"] = inf_cfg
    return payload


def bedrock_to_openai_chat(raw: bytes, model: str) -> bytes:
    """Normalize an AWS Bedrock Converse response to OpenAI chat.completion JSON."""
    data = orjson.loads(raw)
    msg_content = ((data.get("output") or {}).get("message") or {}).get("content") or []
    text = "".join(block.get("text", "") for block in msg_content if isinstance(block, dict))
    usage_in = data.get("usage") or {}
    in_tok = int(usage_in.get("inputTokens") or 0)
    out_tok = int(usage_in.get("outputTokens") or 0)
    total_tok = int(usage_in.get("totalTokens") or (in_tok + out_tok))
    finish_map = {"end_turn": "stop", "max_tokens": "length", "tool_use": "tool_calls"}
    stop_reason = finish_map.get(data.get("stopReason", "end_turn"), "stop")
    out = {
        "id": f"bedrock-{int(time.time())}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": text},
            "finish_reason": stop_reason,
        }],
        "usage": {
            "prompt_tokens": in_tok,
            "completion_tokens": out_tok,
            "total_tokens": total_tok,
        },
    }
    return orjson.dumps(out)


async def run_fal_image_generation(
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
    body: dict,
    timeout_s: float = 120.0,
) -> httpx.Response:
    """Submit a fal.ai queue job, poll status asynchronously, and normalize the response."""
    model = body["model"]
    submit_url = f"{url.rstrip('/')}/{model.lstrip('/')}"
    payload = {k: v for k, v in body.items() if k != "model"}
    resp = await client.post(submit_url, json=payload, headers=headers)
    if not resp.is_success:
        return resp
    data = resp.json()
    if "images" in data:
        return _normalize_fal_response(data)

    status_url = data.get("status_url")
    response_url = data.get("response_url")
    if not _is_allowed_poll_url(status_url, ("queue.fal.run", "fal.run")) or not _is_allowed_poll_url(
        response_url, ("queue.fal.run", "fal.run")
    ):
        return httpx.Response(502, json={"error": {"message": "Invalid fal.ai status or response URL."}})

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        st_resp = await client.get(status_url, headers=headers)
        if not st_resp.is_success:
            return st_resp
        st = st_resp.json().get("status")
        if st == "COMPLETED":
            final_resp = await client.get(response_url, headers=headers)
            if not final_resp.is_success:
                return final_resp
            return _normalize_fal_response(final_resp.json())
        if st in ("FAILED", "CANCELLED"):
            return httpx.Response(502, json={"error": {"message": f"fal.ai job {st.lower()}."}})
        await asyncio.sleep(0.5)
    return httpx.Response(504, json={"error": {"message": "fal.ai image generation timed out."}})


def _normalize_fal_response(data: dict) -> httpx.Response:
    images = data.get("images") or []
    out = {
        "created": int(time.time()),
        "data": [{"url": img["url"]} for img in images if isinstance(img, dict) and img.get("url")],
    }
    return httpx.Response(200, content=orjson.dumps(out), headers={"content-type": "application/json"})


async def run_replicate_image_generation(
    client: httpx.AsyncClient,
    base_url: str,
    headers: dict[str, str],
    body: dict,
    timeout_s: float = 120.0,
) -> httpx.Response:
    """Create a Replicate prediction, poll if still running, and normalize output URLs."""
    model = body["model"]
    if "/" not in model:
        return httpx.Response(400, json={"error": {"message": "Replicate model must be 'owner/name'."}})
    owner, name = model.split("/", 1)
    submit_url = f"{base_url.rstrip('/')}/models/{owner}/{name}/predictions"
    inp = {k: v for k, v in body.items() if k != "model"}
    req_headers = {**headers, "Prefer": "wait=5"}
    resp = await client.post(submit_url, json={"input": inp}, headers=req_headers)
    if not resp.is_success:
        return resp
    pred = resp.json()
    deadline = time.monotonic() + timeout_s
    while pred.get("status") in ("starting", "processing") and time.monotonic() < deadline:
        poll_url = (pred.get("urls") or {}).get("get")
        if not _is_allowed_poll_url(poll_url, ("api.replicate.com",)):
            return httpx.Response(502, json={"error": {"message": "Invalid Replicate poll URL."}})
        await asyncio.sleep(0.5)
        poll_resp = await client.get(poll_url, headers=headers)
        if not poll_resp.is_success:
            return poll_resp
        pred = poll_resp.json()

    status = pred.get("status")
    if status != "succeeded":
        if status in ("starting", "processing"):
            return httpx.Response(504, json={"error": {"message": "Replicate prediction timed out."}})
        return httpx.Response(502, json={"error": {"message": f"Replicate prediction {status or 'failed'}."}})

    output = pred.get("output")
    urls = [output] if isinstance(output, str) else ([u for u in output if isinstance(u, str)] if isinstance(output, list) else [])
    out = {"created": int(time.time()), "data": [{"url": u} for u in urls]}
    return httpx.Response(200, content=orjson.dumps(out), headers={"content-type": "application/json"})


def _is_allowed_poll_url(url: str | None, allowed_hosts: tuple[str, ...]) -> bool:
    if not isinstance(url, str):
        return False
    parsed = urlparse(url)
    return parsed.scheme == "https" and (parsed.hostname or "").lower() in allowed_hosts

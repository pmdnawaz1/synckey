"""Image capabilities through the key pool.

Endpoints:
    POST /v1/images/understand    multimodal vision via chat-completions
    POST /v1/images/generations   text-to-image generation
    POST /v1/images/edits         multipart image editing
"""

from __future__ import annotations

import base64
import binascii
import ipaddress
import re
import time
from email.parser import BytesHeaderParser
from urllib.parse import urlparse

import httpx
import orjson
from fastapi import Request, Response

from .adapters import run_fal_image_generation, run_replicate_image_generation
from .audio import MAX_BYTES, boundary_of
from .context import Context
from .request_body import BodyTooLarge, InvalidBody, read_body
from .tiers import cost_usd

_HEADER_LIMIT = 8 * 1024
_HEADERS = BytesHeaderParser()
_ALLOWED_IMAGE_MIMES = frozenset({"image/png", "image/jpeg", "image/jpg", "image/webp", "image/gif"})
_DATA_URI_RX = re.compile(r"^data:(image/(?:png|jpeg|jpg|webp|gif));base64,([A-Za-z0-9+/=\s]+)$", re.IGNORECASE)


def validate_image_url(value: str) -> str:
    """Validate an image URL or base64 data URI, blocking SSRF targets."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Image input must be a non-empty string.")
    value = value.strip()
    if value.lower().startswith("data:"):
        m = _DATA_URI_RX.fullmatch(value)
        if not m:
            raise ValueError("Data URI must be a base64-encoded png, jpeg, webp, or gif image.")
        raw_b64 = re.sub(r"\s+", "", m.group(2))
        try:
            decoded = base64.b64decode(raw_b64, validate=True)
        except binascii.Error as exc:
            raise ValueError("Invalid base64 image data.") from exc
        if not decoded:
            raise ValueError("Image data must not be empty.")
        return f"data:{m.group(1).lower()};base64,{raw_b64}"

    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Image URL must use http:// or https:// with a valid host.")
    host = parsed.hostname.lower().rstrip(".")
    if host in ("localhost", "ip6-localhost") or host.endswith((".local", ".internal", ".localhost")):
        raise ValueError("Image URL host is not allowed.")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return value
    if getattr(ip, "ipv4_mapped", None) is not None:
        ip = ip.ipv4_mapped
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
        raise ValueError("Image URL IP address is not allowed.")
    return value


def _extract_images(body: dict) -> list[str]:
    urls: list[str] = []
    if "image_url" in body and body["image_url"] is not None:
        raw = body["image_url"]
        if isinstance(raw, dict):
            raw = raw.get("url")
        if not isinstance(raw, str):
            raise ValueError("'image_url' must be a string.")
        urls.append(validate_image_url(raw))
    if "image" in body and body["image"] is not None:
        raw = body["image"]
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("'image' must be a non-empty string.")
        s = raw.strip()
        if s.lower().startswith(("http://", "https://", "data:")):
            urls.append(validate_image_url(s))
        else:
            mime = str(body.get("mime_type") or "image/png").lower()
            if mime not in _ALLOWED_IMAGE_MIMES:
                raise ValueError("Unsupported image mime_type.")
            cleaned = re.sub(r"\s+", "", s)
            try:
                decoded = base64.b64decode(cleaned, validate=True)
            except binascii.Error as exc:
                raise ValueError("Invalid base64 image data.") from exc
            if not decoded:
                raise ValueError("Image data must not be empty.")
            urls.append(f"data:{mime};base64,{cleaned}")
    if "images" in body and body["images"] is not None:
        raw_list = body["images"]
        if not isinstance(raw_list, list) or not raw_list:
            raise ValueError("'images' must be a non-empty list.")
        for item in raw_list:
            if not isinstance(item, str):
                raise ValueError("Each entry in 'images' must be a string.")
            urls.append(validate_image_url(item))
    if not urls:
        raise ValueError("Provide 'image_url', 'image', or 'images'.")
    return urls


def parse_image_edit_upload(body: bytes, boundary: bytes) -> tuple[str, slice]:
    delimiter = re.compile(rb"(?:\A|\r\n)--" + re.escape(boundary) + rb"(--)?[ \t]*(?:\r\n|\Z)")
    start = None
    model = None
    model_span = None
    prompt = None
    has_image = False
    for match in delimiter.finditer(body):
        if start is not None:
            end = body.find(b"\r\n\r\n", start, min(match.start(), start + _HEADER_LIMIT))
            if end == -1:
                raise ValueError("Invalid multipart headers.")
            headers = _HEADERS.parsebytes(body[start:end])
            name = headers.get_param("name", header="content-disposition")
            if (
                headers.defects
                or len(headers.get_all("content-disposition", [])) != 1
                or headers.get_content_disposition() != "form-data"
                or not name
            ):
                raise ValueError("Each multipart part must have a form-data name.")
            value_start = end + 4
            if name == "model":
                value_length = match.start() - value_start
                if model is not None or headers.get_filename() is not None or value_length > 256:
                    raise ValueError("Send one valid 'model' field.")
                model_span = slice(value_start, match.start())
                model = body[model_span].decode("utf-8")
                if not model or not model.isprintable() or model != model.strip():
                    raise ValueError("Send one valid 'model' field.")
            elif name == "prompt":
                if prompt is not None or headers.get_filename() is not None:
                    raise ValueError("Send one valid 'prompt' field.")
                prompt = body[value_start:match.start()].decode("utf-8")
                if not prompt.strip():
                    raise ValueError("Send a non-empty 'prompt' field.")
            elif name == "image":
                if has_image or not headers.get_filename() or value_start >= match.start():
                    raise ValueError("Send one non-empty 'image' upload.")
                if "content-type" in headers:
                    part_ct = headers.get_content_type()
                    if part_ct not in (*_ALLOWED_IMAGE_MIMES, "application/octet-stream"):
                        raise ValueError("Unsupported image content type.")
                has_image = True
            elif name == "mask":
                if not headers.get_filename() or value_start >= match.start():
                    raise ValueError("Send a non-empty 'mask' upload.")
                if "content-type" in headers:
                    part_ct = headers.get_content_type()
                    if part_ct not in (*_ALLOWED_IMAGE_MIMES, "application/octet-stream"):
                        raise ValueError("Unsupported mask content type.")

        if match.group(1):
            if model is None or model_span is None or prompt is None or not has_image:
                raise ValueError("'model', 'prompt', and 'image' are required.")
            return model, model_span
        start = match.end()
    raise ValueError("Multipart body is missing its closing boundary.")


def _count_images(content: bytes, default: int = 1) -> int:
    try:
        data = orjson.loads(content).get("data")
        if isinstance(data, list):
            return len(data)
    except Exception:
        pass
    return default


async def understand_image(ctx: Context, request: Request) -> Response:
    from .server import (
        authorized,
        available_attempts,
        classify_failure,
        cooling_error,
        cooling_retry_after,
        err,
        extract_usage,
        plan_capability_attempts,
        unauthorized,
    )

    if not authorized(ctx, request):
        return unauthorized()
    try:
        raw_body = await read_body(request, ctx.settings.max_json_body_bytes)
        body = orjson.loads(raw_body)
    except BodyTooLarge as exc:
        return err(str(exc), "request_too_large", 413)
    except InvalidBody as exc:
        return err(str(exc), "invalid_request_error", 400)
    except orjson.JSONDecodeError:
        return err("Body must be valid JSON.", "invalid_request_error", 400)
    if not isinstance(body, dict):
        return err("Body must be a JSON object.", "invalid_request_error", 400)

    provider_hint = body.pop("provider", None) or request.headers.get("x-provider")
    if provider_hint is not None and not isinstance(provider_hint, str):
        return err("'provider' must be a string.", "invalid_request_error", 400)
    model = body.get("model")
    if model is not None and not isinstance(model, str):
        return err("'model' must be a string for image understanding.", "invalid_request_error", 400)
    prompt = body.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        return err("'prompt' must be a non-empty string.", "invalid_request_error", 400)

    try:
        image_urls = _extract_images(body)
        resolution, attempts = plan_capability_attempts(ctx, "vision", model, provider_hint, require_path=False)
    except ValueError as exc:
        return err(str(exc), "invalid_request_error", 400)
    if not resolution.providers:
        return err(
            "Unknown vision model. Select a vision-capable model or specify X-Provider.",
            "not_found_error",
            404,
        )

    detail = body.get("detail")
    content_parts: list[dict] = [{"type": "text", "text": prompt}]
    for url in image_urls:
        img_obj: dict = {"url": url}
        if isinstance(detail, str) and detail in ("auto", "low", "high"):
            img_obj["detail"] = detail
        content_parts.append({"type": "image_url", "image_url": img_obj})

    upstream_body: dict = {
        "model": resolution.bare_model,
        "messages": [{"role": "user", "content": content_parts}],
    }
    for key in ("max_tokens", "max_completion_tokens", "temperature", "top_p"):
        if key in body and body[key] is not None:
            upstream_body[key] = body[key]

    if not attempts:
        return err("No usable key for this vision route. Check `synckey keys`.", "no_available_keys", 503)

    retry_after = cooling_retry_after(ctx, attempts)
    if retry_after is not None:
        return cooling_error(retry_after)

    client: httpx.AsyncClient = request.app.state.client
    writer = request.app.state.writer
    last_err, last_status = "unknown", 502
    count = 0
    for count, attempt in enumerate(available_attempts(ctx, attempts), start=1):
        attempt_model = attempt.model or resolution.bare_model
        upstream_body["model"] = attempt_model
        path = attempt.provider.capability_path("vision", "/chat/completions") or "/chat/completions"
        try:
            base_url = attempt.provider.resolve_base_url().rstrip("/")
        except ValueError as exc:
            last_err, last_status = str(exc), 400
            continue
        url = f"{base_url}/{path.lstrip('/')}"
        headers = {
            "Content-Type": "application/json",
            **attempt.provider.auth_headers(attempt.secret),
        }
        params = attempt.provider.auth_params(attempt.secret)
        ctx.pool.consume(attempt.key_id, 0)
        started = time.perf_counter()
        try:
            resp = await client.post(url, json=upstream_body, headers=headers, params=params)
        except httpx.HTTPError:
            ctx.pool.on_failure(attempt.key_id)
            last_err, last_status = "Upstream connection failed.", 502
            continue

        latency = int((time.perf_counter() - started) * 1000)
        if resp.is_success:
            ctx.pool.on_success(attempt.key_id)
            tokens = extract_usage(resp.content)
            writer.record(
                provider=attempt.provider_id,
                model=attempt_model,
                key_id=attempt.key_id,
                prompt_tokens=tokens[0],
                completion_tokens=tokens[1],
                total_tokens=tokens[2],
                cost_usd=cost_usd(attempt_model, tokens[0], tokens[1]),
                status_code=resp.status_code,
                latency_ms=latency,
                tier=resolution.tier,
                capability="vision",
            )
            try:
                raw_json = orjson.loads(resp.content)
            except orjson.JSONDecodeError:
                return Response(
                    content=resp.content,
                    media_type=resp.headers.get("content-type", "application/json"),
                    status_code=resp.status_code,
                )
            text = ""
            choices = raw_json.get("choices")
            if isinstance(choices, list) and choices:
                msg = choices[0].get("message") if isinstance(choices[0], dict) else None
                if isinstance(msg, dict):
                    content_val = msg.get("content")
                    if isinstance(content_val, str):
                        text = content_val
                    elif isinstance(content_val, list):
                        text = "".join(
                            part.get("text", "")
                            for part in content_val
                            if isinstance(part, dict) and part.get("type") == "text"
                        )
            normalized = {
                "id": raw_json.get("id"),
                "object": "image.understanding",
                "model": raw_json.get("model") or attempt_model,
                "provider": attempt.provider_id,
                "text": text,
                "choices": choices or [],
                "usage": raw_json.get("usage") or {},
            }
            return Response(content=orjson.dumps(normalized), media_type="application/json", status_code=200)

        retriable, last_err, last_status = classify_failure(
            ctx, writer, attempt, resp, resolution, attempt_model, latency,
            error_message=f"HTTP {resp.status_code} from {attempt.provider_id}.",
            mark_model_unavailable=False,
        )
        if not retriable:
            return Response(
                content=resp.content,
                media_type=resp.headers.get("content-type", "application/json"),
                status_code=resp.status_code,
            )

    return err(
        f"All {count} vision attempts failed. Last: {last_err}",
        "upstream_exhausted",
        last_status if last_status >= 400 else 502,
        retry_after=cooling_retry_after(ctx, attempts),
    )


async def generate_images(ctx: Context, request: Request) -> Response:
    from .server import (
        authorized,
        available_attempts,
        classify_failure,
        cooling_error,
        cooling_retry_after,
        err,
        plan_capability_attempts,
        unauthorized,
    )

    if not authorized(ctx, request):
        return unauthorized()
    try:
        raw_body = await read_body(request, ctx.settings.max_json_body_bytes)
        body = orjson.loads(raw_body)
    except BodyTooLarge as exc:
        return err(str(exc), "request_too_large", 413)
    except InvalidBody as exc:
        return err(str(exc), "invalid_request_error", 400)
    except orjson.JSONDecodeError:
        return err("Body must be valid JSON.", "invalid_request_error", 400)
    if not isinstance(body, dict):
        return err("Body must be a JSON object.", "invalid_request_error", 400)

    provider_hint = body.pop("provider", None) or request.headers.get("x-provider")
    if provider_hint is not None and not isinstance(provider_hint, str):
        return err("'provider' must be a string.", "invalid_request_error", 400)
    model = body.get("model")
    if model is not None and not isinstance(model, str):
        return err("'model' must be a string for image generation.", "invalid_request_error", 400)
    prompt = body.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        return err("'prompt' must be a non-empty string.", "invalid_request_error", 400)

    try:
        resolution, attempts = plan_capability_attempts(
            ctx, "image_generation", model, provider_hint, require_path=True
        )
    except ValueError as exc:
        return err(str(exc), "invalid_request_error", 400)
    if not resolution.providers:
        return err(
            "Unknown image generation model. Select a provider with X-Provider or a provider/model prefix.",
            "not_found_error",
            404,
        )

    if not attempts:
        return err(
            "No usable key for this image generation route. Check `synckey keys`.",
            "no_available_keys",
            503,
        )

    retry_after = cooling_retry_after(ctx, attempts)
    if retry_after is not None:
        return cooling_error(retry_after)

    client: httpx.AsyncClient = request.app.state.client
    writer = request.app.state.writer
    last_err, last_status = "unknown", 502
    count = 0
    for count, attempt in enumerate(available_attempts(ctx, attempts), start=1):
        attempt_model = attempt.model or resolution.bare_model
        body["model"] = attempt_model
        path = attempt.provider.capability_path("image_generation")
        assert path is not None
        try:
            base_url = attempt.provider.resolve_base_url().rstrip("/")
        except ValueError as exc:
            last_err, last_status = str(exc), 400
            continue
        url = f"{base_url}/{path.lstrip('/')}"
        headers = {
            "Content-Type": "application/json",
            **attempt.provider.auth_headers(attempt.secret),
        }
        params = attempt.provider.auth_params(attempt.secret)
        ctx.pool.consume(attempt.key_id, 0)
        started = time.perf_counter()
        adapter = attempt.provider.adapter
        try:
            if adapter == "fal":
                resp = await run_fal_image_generation(
                    client, base_url, headers, body, ctx.settings.request_timeout
                )
            elif adapter == "replicate":
                resp = await run_replicate_image_generation(
                    client, base_url, headers, body, ctx.settings.request_timeout
                )
            else:
                resp = await client.post(url, json=body, headers=headers, params=params)
        except httpx.HTTPError:
            ctx.pool.on_failure(attempt.key_id)
            last_err, last_status = "Upstream connection failed.", 502
            continue

        latency = int((time.perf_counter() - started) * 1000)
        media = resp.headers.get("content-type", "application/json")
        if resp.is_success:
            ctx.pool.on_success(attempt.key_id)
            requested_n = body.get("n") if isinstance(body.get("n"), int) and body["n"] > 0 else 1
            writer.record(
                provider=attempt.provider_id,
                model=attempt_model,
                key_id=attempt.key_id,
                images=_count_images(resp.content, requested_n),
                status_code=resp.status_code,
                latency_ms=latency,
                tier=resolution.tier,
                capability="image_generation",
            )
            return Response(content=resp.content, media_type=media, status_code=resp.status_code)

        retriable, last_err, last_status = classify_failure(
            ctx, writer, attempt, resp, resolution, attempt_model, latency,
            error_message=f"HTTP {resp.status_code} from {attempt.provider_id}.",
            mark_model_unavailable=False,
        )
        if not retriable:
            return Response(content=resp.content, media_type=media, status_code=resp.status_code)

    return err(
        f"All {count} image generation attempts failed. Last: {last_err}",
        "upstream_exhausted",
        last_status if last_status >= 400 else 502,
        retry_after=cooling_retry_after(ctx, attempts),
    )


async def edit_images(ctx: Context, request: Request) -> Response:
    from .server import (
        authorized,
        available_attempts,
        classify_failure,
        cooling_error,
        cooling_retry_after,
        err,
        plan_capability_attempts,
        unauthorized,
    )

    if not authorized(ctx, request):
        return unauthorized()
    content_type = request.headers.get("content-type", "")
    boundary = boundary_of(content_type)
    if boundary is None:
        return err("Send multipart/form-data with a valid boundary.", "invalid_request_error", 400)
    try:
        body = await read_body(request, MAX_BYTES)
    except BodyTooLarge as exc:
        return err(str(exc), "request_too_large", 413)
    except InvalidBody as exc:
        return err(str(exc), "invalid_request_error", 400)
    try:
        requested_model, model_span = parse_image_edit_upload(body, boundary)
        resolution, attempts = plan_capability_attempts(
            ctx, "image_editing", requested_model, request.headers.get("x-provider"), require_path=True
        )
    except UnicodeDecodeError:
        return err("Multipart text fields must be UTF-8.", "invalid_request_error", 400)
    except ValueError as exc:
        return err(str(exc), "invalid_request_error", 400)

    if not resolution.providers:
        return err(
            "Unknown image editing model. Select a provider with X-Provider or a provider/model prefix.",
            "not_found_error",
            404,
        )
    if not attempts:
        return err(
            "No usable key for this image editing route. Check `synckey keys`.",
            "no_available_keys",
            503,
        )

    retry_after = cooling_retry_after(ctx, attempts)
    if retry_after is not None:
        return cooling_error(retry_after)

    original = memoryview(body)
    body_prefix = original[:model_span.start]
    body_suffix = original[model_span.stop:]

    client: httpx.AsyncClient = request.app.state.client
    writer = request.app.state.writer
    last_err, last_status = "unknown", 502
    count = 0
    for count, attempt in enumerate(available_attempts(ctx, attempts), start=1):
        model = attempt.model or resolution.bare_model
        send_body = (
            body
            if model == requested_model
            else b"".join((body_prefix, model.encode("utf-8"), body_suffix))
        )
        path = attempt.provider.capability_path("image_editing")
        assert path is not None
        try:
            base_url = attempt.provider.resolve_base_url().rstrip("/")
        except ValueError as exc:
            last_err, last_status = str(exc), 400
            continue
        url = f"{base_url}/{path.lstrip('/')}"
        headers = {
            "Content-Type": content_type,
            **attempt.provider.auth_headers(attempt.secret),
        }
        ctx.pool.consume(attempt.key_id, 0)
        started = time.perf_counter()
        try:
            resp = await client.post(
                url, content=send_body, headers=headers, params=attempt.provider.auth_params(attempt.secret)
            )
        except httpx.HTTPError:
            ctx.pool.on_failure(attempt.key_id)
            last_err, last_status = "Upstream connection failed.", 502
            continue

        latency = int((time.perf_counter() - started) * 1000)
        media = resp.headers.get("content-type", "application/json")
        if resp.is_success:
            ctx.pool.on_success(attempt.key_id)
            writer.record(
                provider=attempt.provider_id,
                model=model,
                key_id=attempt.key_id,
                images=_count_images(resp.content, 1),
                status_code=resp.status_code,
                latency_ms=latency,
                tier=resolution.tier,
                capability="image_editing",
            )
            return Response(content=resp.content, media_type=media, status_code=resp.status_code)

        retriable, last_err, last_status = classify_failure(
            ctx, writer, attempt, resp, resolution, model, latency,
            error_message=f"HTTP {resp.status_code} from {attempt.provider_id}.",
            mark_model_unavailable=False,
        )
        if not retriable:
            return Response(content=resp.content, media_type=media, status_code=resp.status_code)

    return err(
        f"All {count} image editing attempts failed. Last: {last_err}",
        "upstream_exhausted",
        last_status if last_status >= 400 else 502,
        retry_after=cooling_retry_after(ctx, attempts),
    )

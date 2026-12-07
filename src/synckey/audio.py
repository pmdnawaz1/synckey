"""Speech-to-text through the key pool: ``POST /v1/audio/transcriptions``.

The multipart body stays in memory. Routing can rewrite the model field
while preserving the file and any provider-specific form fields.
"""

from __future__ import annotations

import re
import time
from email.message import Message
from email.parser import BytesHeaderParser
from io import BytesIO

import httpx
import orjson
from fastapi import Request, Response
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool
from tinytag import TinyTag, TinyTagException

from .context import Context
from .providers import split_provider_prefix
from .request_body import BodyTooLarge, InvalidBody, read_body
from .router import Resolution, order_by_priority

MAX_BYTES = 26 * 1024 * 1024

_BOUNDARY = re.compile(r"[A-Za-z0-9'()+_,./:=? -]{1,70}")
_HEADER_LIMIT = 8 * 1024
_HEADERS = BytesHeaderParser()


def boundary_of(content_type: str) -> bytes | None:
    headers = Message()
    headers["Content-Type"] = content_type
    boundary = headers.get_boundary()
    if headers.get_content_type() != "multipart/form-data" or not boundary:
        return None
    return boundary.encode("ascii") if _BOUNDARY.fullmatch(boundary) else None


def parse_upload(body: bytes, boundary: bytes) -> tuple[str, slice, memoryview]:
    delimiter = re.compile(rb"(?:\A|\r\n)--" + re.escape(boundary) + rb"(--)?[ \t]*(?:\r\n|\Z)")
    start = None
    model = None
    model_span = None
    audio = None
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
            elif name == "file":
                if audio is not None or not headers.get_filename() or value_start >= match.start():
                    raise ValueError("Send one non-empty 'file' upload.")
                audio = memoryview(body)[value_start:match.start()]

        if match.group(1):
            if model is None or model_span is None or audio is None:
                raise ValueError("Both 'file' and 'model' are required.")
            return model, model_span, audio
        start = match.end()
    raise ValueError("Multipart body is missing its closing boundary.")


def resolve_transcription(ctx: Context, model: str, provider_hint: str | None) -> Resolution:
    return _resolve_audio(ctx, model, provider_hint, "transcription")


def _resolve_audio(
    ctx: Context, model: str, provider_hint: str | None, capability: str
) -> Resolution:
    model = ctx.router.materialize(model) or model
    prefix, bare_model = split_provider_prefix(model, set(ctx.providers))
    if provider_hint is not None:
        provider_id = provider_hint.strip().lower()
        if prefix == provider_id:
            model = bare_model
    else:
        provider_id = prefix
        if prefix:
            model = bare_model

    if not model or not model.isprintable() or model != model.strip():
        raise ValueError(f"Send a valid {capability} model ID.")
    if provider_id is not None:
        provider = ctx.providers.get(provider_id)
        if not provider or not provider.capability_path(capability):
            raise ValueError(f"The selected provider does not support {capability}.")
        cap = provider.capability(capability)
        if cap and cap.models and not provider.matches_capability(capability, model):
            if capability != "transcription":
                raise ValueError(f"Model '{model}' on '{provider_id}' does not support {capability}.")
        return Resolution(model, [provider_id], "provider")

    providers = [
        pid
        for pid, provider in ctx.providers.items()
        if provider.capability_path(capability) and provider.matches_capability(capability, model)
    ]
    ordered = order_by_priority(providers, ctx.settings.provider_priority)
    return Resolution(model, ordered, f"{capability}-model")


def valid_duration(value: object) -> float | None:
    if type(value) in (int, float) and 0 < value <= 2**53:
        return float(value)
    return None


def transcription_duration(resp: httpx.Response, audio: memoryview) -> float | None:
    if resp.headers.get("content-type", "").split(";", 1)[0].lower() == "application/json":
        try:
            payload = orjson.loads(resp.content)
        except orjson.JSONDecodeError:
            payload = None
        if isinstance(payload, dict):
            reported = valid_duration(payload.get("duration"))
            if reported is not None:
                return reported
            usage = payload.get("usage")
            if isinstance(usage, dict):
                reported = valid_duration(usage.get("seconds"))
                if reported is not None:
                    return reported
    try:
        duration = TinyTag.get(file_obj=BytesIO(audio), tags=False).duration
    except TinyTagException:
        return None
    return valid_duration(duration)


async def transcriptions(ctx: Context, request: Request) -> Response:
    return await _audio_multipart(ctx, request, "transcription")


async def translations(ctx: Context, request: Request) -> Response:
    return await _audio_multipart(ctx, request, "translation")


async def _audio_multipart(ctx: Context, request: Request, capability: str) -> Response:
    from .server import (
        authorized,
        available_attempts,
        classify_failure,
        cooling_error,
        cooling_retry_after,
        err,
        extract_usage,
        plan_attempts,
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
        requested_model, model_span, audio = parse_upload(body, boundary)
        provider_hint = request.headers.get("x-provider")
        if requested_model.lower() in ("auto", "default"):
            resolution, attempts = plan_capability_attempts(
                ctx, capability, requested_model, provider_hint, require_path=True
            )
        else:
            resolution = _resolve_audio(ctx, requested_model, provider_hint, capability)
            attempts = plan_attempts(ctx, resolution, None)
    except UnicodeDecodeError:
        return err("The 'model' field must be UTF-8.", "invalid_request_error", 400)
    except ValueError as exc:
        return err(str(exc), "invalid_request_error", 400)

    if not resolution.providers:
        return err(
            f"Unknown {capability} model. Select a {capability} provider with X-Provider or a provider/model prefix.",
            "not_found_error",
            404,
        )
    if not attempts:
        return err(
            f"No usable key for this {capability} route. Check `synckey keys`.",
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
        path = attempt.provider.capability_path(capability)
        assert path is not None  # Only capable providers enter the attempt plan.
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
        adapter = attempt.provider.adapter
        try:
            if adapter == "deepgram":
                dg_headers = {"Content-Type": "application/octet-stream", **attempt.provider.auth_headers(attempt.secret)}
                resp = await client.post(url, content=bytes(audio), headers=dg_headers, params={"model": model})
            elif adapter == "elevenlabs":
                el_headers = attempt.provider.auth_headers(attempt.secret)
                resp = await client.post(
                    url,
                    headers=el_headers,
                    data={"model_id": model},
                    files={"file": ("audio", bytes(audio))},
                )
            else:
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
            resp_content = resp.content
            if adapter == "deepgram":
                try:
                    dg = orjson.loads(resp.content)
                    transcript = dg["results"]["channels"][0]["alternatives"][0]["transcript"]
                    norm: dict = {"text": transcript}
                    dur = (dg.get("metadata") or {}).get("duration")
                    if valid_duration(dur) is not None:
                        norm["duration"] = dur
                    resp_content = orjson.dumps(norm)
                    resp = httpx.Response(resp.status_code, content=resp_content, headers={"content-type": "application/json"})
                    media = "application/json"
                except (KeyError, IndexError, TypeError, orjson.JSONDecodeError):
                    pass
            prompt_t, comp_t, total_t = extract_usage(resp_content) if "json" in media.lower() else (0, 0, 0)
            writer.record(
                provider=attempt.provider_id,
                model=model,
                key_id=attempt.key_id,
                prompt_tokens=prompt_t,
                completion_tokens=comp_t,
                total_tokens=total_t,
                audio_seconds=await run_in_threadpool(transcription_duration, resp, audio),
                status_code=resp.status_code,
                latency_ms=latency,
                tier=resolution.tier,
                capability=capability,
            )
            return Response(content=resp_content, media_type=media, status_code=resp.status_code)
        retriable, last_err, last_status = classify_failure(
            ctx, writer, attempt, resp, resolution, model, latency,
            error_message=f"HTTP {resp.status_code} from {attempt.provider_id}.",
            mark_model_unavailable=False,
        )
        if not retriable:
            return Response(content=resp.content, media_type=media, status_code=resp.status_code)

    return err(
        f"All {count} {capability} attempts failed. Last: {last_err}",
        "upstream_exhausted",
        last_status if last_status >= 400 else 502,
        retry_after=cooling_retry_after(ctx, attempts),
    )


async def speech(ctx: Context, request: Request) -> Response:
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
        return err("'model' must be a string for speech generation.", "invalid_request_error", 400)
    text = body.get("input")
    if not isinstance(text, str) or not text:
        return err("'input' must be a non-empty string.", "invalid_request_error", 400)

    try:
        resolution, attempts = plan_capability_attempts(ctx, "speech", model, provider_hint, require_path=True)
    except ValueError as exc:
        return err(str(exc), "invalid_request_error", 400)
    if not resolution.providers:
        return err(
            "Unknown speech model. Select a speech provider with X-Provider or a provider/model prefix.",
            "not_found_error",
            404,
        )

    if not attempts:
        return err("No usable key for this speech route. Check `synckey keys`.", "no_available_keys", 503)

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
        path = attempt.provider.capability_path("speech")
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
        send_body = body
        adapter = attempt.provider.adapter
        if adapter == "elevenlabs":
            voice_id = str(body.get("voice") or "21m00Tcm4TlvDq8ikWAM")
            url = f"{url.rstrip('/')}/{voice_id}"
            send_body = {"text": text, "model_id": body["model"]}
        elif adapter == "deepgram":
            params = {**params, "model": body["model"]}
            send_body = {"text": text}
        elif adapter == "cartesia":
            voice_id = str(body.get("voice") or "a0e99841-438c-4a64-b679-ae501e7d6091")
            send_body = {
                "model_id": body["model"],
                "transcript": text,
                "voice": {"mode": "id", "id": voice_id},
                "output_format": {"container": "mp3", "bit_rate": 128000, "sample_rate": 44100},
            }
        ctx.pool.consume(attempt.key_id, 0)
        started = time.perf_counter()
        req = client.build_request("POST", url, json=send_body, headers=headers, params=params)
        try:
            resp = await client.send(req, stream=True)
        except httpx.HTTPError:
            ctx.pool.on_failure(attempt.key_id)
            last_err, last_status = "Upstream connection failed.", 502
            continue

        if not resp.is_success:
            latency = int((time.perf_counter() - started) * 1000)
            await resp.aread()
            retriable, last_err, last_status = classify_failure(
                ctx, writer, attempt, resp, resolution, body["model"], latency,
                error_message=f"HTTP {resp.status_code} from {attempt.provider_id}.",
                mark_model_unavailable=False,
            )
            content = bytes(resp.content)
            media = resp.headers.get("content-type", "application/json")
            status_code = resp.status_code
            await resp.aclose()
            if not retriable:
                return Response(content=content, media_type=media, status_code=status_code)
            continue

        ctx.pool.on_success(attempt.key_id)
        media = resp.headers.get("content-type", "audio/mpeg")
        forward_headers = {
            k: v
            for k, v in resp.headers.items()
            if k.lower() in ("content-disposition", "content-length", "accept-ranges")
        }

        async def stream_audio():
            stream_err: str | None = None
            stream_status = resp.status_code
            try:
                async for chunk in resp.aiter_bytes():
                    yield chunk
            except BaseException as exc:
                stream_err = "Upstream stream cancelled." if isinstance(exc, BaseException) and not isinstance(exc, Exception) else "Upstream stream interrupted."
                stream_status = 502
                raise
            finally:
                await resp.aclose()
                writer.record(
                    provider=attempt.provider_id,
                    model=body["model"],
                    key_id=attempt.key_id,
                    characters=0 if stream_err else len(text),
                    status_code=stream_status,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    stream=True,
                    tier=resolution.tier,
                    error=stream_err,
                    capability="speech",
                )

        return StreamingResponse(
            stream_audio(), status_code=resp.status_code, headers=forward_headers, media_type=media
        )

    return err(
        f"All {count} speech attempts failed. Last: {last_err}",
        "upstream_exhausted",
        last_status if last_status >= 400 else 502,
        retry_after=cooling_retry_after(ctx, attempts),
    )

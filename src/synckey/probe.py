"""Protocol detection from models.dev metadata and live read-only endpoint probing."""

from __future__ import annotations

import time
from dataclasses import dataclass

import httpx

from .catalog import load_protocols_seed
from .providers import Provider
from .router import parse_model_ids

_PROTOCOLS = load_protocols_seed()
_UNSUPPORTED_NPM = dict(_PROTOCOLS.get("unsupported_npm", {}))
_ANTHROPIC_VERSION = str(_PROTOCOLS.get("anthropic_version", "2023-06-01"))


def detect_protocol_from_models_dev(npm: str, base_url: str = "") -> tuple[str | None, str, str]:
    """Return ``(protocol, auth, note)`` from models.dev ``npm`` and ``api`` fields.

    Returns ``protocol=None`` when the provider requires an unsupported cloud SDK.
    """
    pkg = (npm or "").strip().lower()
    url = (base_url or "").strip().lower()

    if pkg in _UNSUPPORTED_NPM:
        return None, "bearer", _UNSUPPORTED_NPM[pkg]
    if pkg == "@ai-sdk/anthropic" or ("api.anthropic.com" in url):
        return "anthropic", "x-api-key", "Anthropic Messages API"
    if pkg == "@ai-sdk/google" or (
        "generativelanguage.googleapis.com" in url and "/openai" not in url
    ):
        return "gemini", "x-goog-api-key", "Google Gemini native API"
    return "openai", "bearer", "OpenAI-compatible"


@dataclass
class ProbeResult:
    ok: bool
    protocol: str | None
    base_url: str
    models_path: str
    auth: str
    latency_ms: int | None
    models: list[str]
    status_code: int | None
    note: str


def _candidate_base_urls(base_url: str) -> list[str]:
    clean = base_url.strip().rstrip("/")
    out = [clean]
    if not clean.endswith("/v1") and not clean.endswith("/v1beta/openai") and "/v1beta" not in clean:
        out.append(clean + "/v1")
    elif clean.endswith("/v1"):
        out.append(clean[:-3])
    return out


def _auth_attempts(secret: str | None, preferred: str | None) -> list[tuple[str, dict, dict]]:
    if not secret:
        return [("none", {}, {})]
    candidates = [
        ("bearer", {"Authorization": f"Bearer {secret}"}, {}),
        ("x-api-key", {"x-api-key": secret, "anthropic-version": _ANTHROPIC_VERSION}, {}),
        ("x-goog-api-key", {"x-goog-api-key": secret}, {}),
        ("query:key", {}, {"key": secret}),
    ]
    if preferred:
        candidates.sort(key=lambda item: item[0] != preferred)
    return candidates


def probe_endpoint(
    base_url: str,
    *,
    secret: str | None = None,
    auth: str | None = None,
    models_path: str = "/models",
    timeout: float = 8.0,
) -> ProbeResult:
    """Safely probe a provider URL using read-only GET requests (never spends tokens)."""
    bases = _candidate_base_urls(base_url)
    auths = _auth_attempts(secret, auth)
    last_status: int | None = None
    last_note = "Could not connect to endpoint."

    with httpx.Client(timeout=timeout, trust_env=False) as client:
        for base in bases:
            for auth_name, headers, params in auths:
                url = base.rstrip("/") + (models_path if models_path.startswith("/") else "/" + models_path)
                t0 = time.perf_counter()
                try:
                    resp = client.get(url, headers=headers, params=params)
                except httpx.HTTPError as exc:
                    last_note = f"Connection failed: {type(exc).__name__}"
                    continue
                latency = int((time.perf_counter() - t0) * 1000)
                last_status = resp.status_code

                if resp.status_code == 200:
                    try:
                        payload = resp.json()
                    except ValueError:
                        last_note = f"HTTP 200 from {url} but response was not JSON."
                        continue
                    models = parse_model_ids(payload)
                    proto = _infer_protocol_from_response(base, auth_name, payload, models)
                    return ProbeResult(
                        ok=True,
                        protocol=proto,
                        base_url=base,
                        models_path=models_path,
                        auth=auth_name,
                        latency_ms=latency,
                        models=models,
                        status_code=200,
                        note=f"Detected {proto} ({len(models)} models, {latency}ms)",
                    )
                if resp.status_code in (401, 403):
                    last_note = f"HTTP {resp.status_code} (auth rejected at {url})"
                elif resp.status_code == 404:
                    last_note = f"HTTP 404 ({url} not found)"
                    break  # don't waste auth attempts on a 404 path
                else:
                    last_note = f"HTTP {resp.status_code} from {url}"

    return ProbeResult(
        ok=False,
        protocol=None,
        base_url=base_url.strip().rstrip("/"),
        models_path=models_path,
        auth=auth or ("bearer" if secret else "none"),
        latency_ms=None,
        models=[],
        status_code=last_status,
        note=last_note,
    )


def _infer_protocol_from_response(
    base_url: str,
    auth_name: str,
    payload: dict,
    models: list[str],
) -> str:
    low = base_url.lower()
    if "anthropic" in low or auth_name == "x-api-key":
        return "anthropic"
    if (
        ("generativelanguage.googleapis.com" in low and "/openai" not in low)
        or auth_name in ("x-goog-api-key", "query:key")
        or (isinstance(payload.get("models"), list) and any(m.startswith("models/") for m in models[:5]))
    ):
        return "gemini"
    return "openai"


def probe_provider(provider: Provider, secret: str | None = None, timeout: float = 8.0) -> ProbeResult:
    """Re-verify an existing Provider's models endpoint and latency."""
    if provider.protocol == "custom":
        from .adapters import parse_custom_models

        spec = provider.custom_spec or {}
        mpath = provider.models_path
        url = provider.base_url.rstrip("/") + (mpath if mpath.startswith("/") else "/" + mpath)
        t0 = time.perf_counter()
        try:
            with httpx.Client(timeout=timeout, trust_env=False) as client:
                resp = client.get(
                    url,
                    headers=provider.auth_headers(secret or ""),
                    params=provider.auth_params(secret or ""),
                )
            latency = int((time.perf_counter() - t0) * 1000)
            if resp.status_code == 200:
                models = parse_custom_models(provider, resp.json()) if spec.get("res_models_path") else []
                return ProbeResult(
                    ok=True,
                    protocol="custom",
                    base_url=provider.base_url,
                    models_path=mpath,
                    auth=provider.auth,
                    latency_ms=latency,
                    models=models,
                    status_code=200,
                    note=f"custom endpoint reachable ({latency}ms)",
                )
            return ProbeResult(
                ok=False,
                protocol="custom",
                base_url=provider.base_url,
                models_path=mpath,
                auth=provider.auth,
                latency_ms=latency,
                models=[],
                status_code=resp.status_code,
                note=f"HTTP {resp.status_code} from {url}",
            )
        except (httpx.HTTPError, ValueError) as exc:
            return ProbeResult(
                ok=False,
                protocol="custom",
                base_url=provider.base_url,
                models_path=mpath,
                auth=provider.auth,
                latency_ms=None,
                models=[],
                status_code=None,
                note=f"Probe failed: {type(exc).__name__}",
            )

    return probe_endpoint(
        provider.base_url,
        secret=secret,
        auth=provider.auth,
        models_path=provider.models_path,
        timeout=timeout,
    )

"""Routing: model name -> ordered provider list, with tier-floored fallback.

Resolution order:
  1. Explicit provider/model prefix (groq/llama-3.3-70b-versatile)
  2. Live model index (what your keys actually advertise, ordered by priority)
  3. Static name patterns (gemini-2.0-flash -> gemini)

Tier floor: when all providers for the requested model are exhausted, we look
for same-tier alternatives in the index (never dropping below the floor).
Opus -> GPT-5 is fine. Opus -> gpt-oss is not.
"""

from __future__ import annotations

import asyncio
import json
import os
import time

import httpx

from .adapters import aws_region, sign_aws_v4

from .config import Settings
from .db import Database
from .prefs import Prefs
from .providers import Provider, match_by_pattern, split_provider_prefix
from .tiers import TIER_BY_NAME, model_tier


class Resolution:
    __slots__ = ("bare_model", "providers", "how", "tier", "floor")

    def __init__(
        self,
        bare_model: str,
        providers: list[str],
        how: str,
        tier: int | None = None,
        floor: int | None = None,
    ):
        self.bare_model = bare_model
        self.providers = providers
        self.how = how
        self.tier = tier      # detected tier of the requested model
        self.floor = floor    # fallback is not allowed below this tier


def order_by_priority(providers: list[str], priority: list[str]) -> list[str]:
    rank = {pid: i for i, pid in enumerate(priority)}
    return sorted(providers, key=lambda p: rank.get(p, len(priority)))


def parse_model_ids(payload: dict) -> list[str]:
    if not isinstance(payload, dict):
        return []
    if isinstance(payload.get("data"), list):
        return [
            str(item.get("id") or item.get("name"))
            for item in payload["data"]
            if isinstance(item, dict) and (item.get("id") or item.get("name"))
        ]
    if isinstance(payload.get("models"), list):
        return [
            str(m.get("id") or m.get("name"))
            for m in payload["models"]
            if isinstance(m, dict) and (m.get("id") or m.get("name"))
        ]
    return []


def _extract_item_capabilities(item: dict) -> set[str]:
    """Extract normalized capability names from OpenRouter/GitHub/Ollama model metadata."""
    caps: set[str] = set()
    # OpenRouter architecture / supported_parameters
    arch = item.get("architecture")
    if isinstance(arch, dict):
        in_mods = arch.get("input_modalities") or []
        out_mods = arch.get("output_modalities") or []
        modality = str(arch.get("modality") or "").lower()
        if "text" in out_mods or "->text" in modality:
            caps.add("chat")
        if "image" in in_mods or "image" in modality.split("->")[0]:
            caps.add("vision")
        if "image" in out_mods or "->image" in modality:
            caps.add("image_generation")
        if "audio" in in_mods:
            caps.add("transcription")
        if "audio" in out_mods:
            caps.add("speech")
    params = item.get("supported_parameters")
    if isinstance(params, list):
        p_set = {str(p).lower() for p in params}
        if "tools" in p_set:
            caps.add("tool_calling")
        if "reasoning" in p_set or "include_reasoning" in p_set:
            caps.add("reasoning")

    # GitHub Models / Ollama catalog fields
    in_sup = item.get("supported_input_modalities")
    if isinstance(in_sup, list):
        s = {str(m).lower() for m in in_sup}
        if "text" in s:
            caps.add("chat")
        if "image" in s:
            caps.add("vision")
        if "audio" in s:
            caps.add("transcription")
    out_sup = item.get("supported_output_modalities")
    if isinstance(out_sup, list):
        s = {str(m).lower() for m in out_sup}
        if "embeddings" in s or "embedding" in s:
            caps.add("embedding")
            caps.discard("chat")
    for field_name in ("capabilities", "tags"):
        raw = item.get(field_name)
        if isinstance(raw, list):
            for entry in raw:
                val = str(entry).lower().replace("-", "_")
                if val in ("reasoning", "vision", "embedding", "chat", "completion", "rerank", "moderation"):
                    caps.add(val)
                elif val in ("tool_calling", "tools"):
                    caps.add("tool_calling")
                elif val == "embeddings":
                    caps.add("embedding")
                elif val == "agents":
                    caps.add("planning")
    return caps


def parse_model_metadata(payload: dict | list) -> tuple[list[str], dict[str, set[str]]]:
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        items = payload.get("data") if isinstance(payload.get("data"), list) else payload.get("models")
    else:
        return [], {}
    if not isinstance(items, list):
        return [], {}
    ids: list[str] = []
    meta: dict[str, set[str]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        mid = item.get("id") or item.get("model_id") or item.get("name")
        if not mid:
            continue
        mid_str = str(mid)
        ids.append(mid_str)
        caps = _extract_item_capabilities(item)
        if item.get("can_do_text_to_speech"):
            caps.add("speech")
        if caps:
            meta[mid_str] = caps
    return ids, meta


class Router:
    def __init__(
        self,
        db: Database,
        providers: dict[str, Provider],
        settings: Settings,
        prefs: Prefs | None = None,
    ):
        self.db = db
        self.providers = providers
        self.settings = settings
        self.prefs = prefs or Prefs(db)
        self._known_ids = set(providers)
        self._index: dict[str, set[str]] = {}
        self._tier_index: dict[int, list[str]] = {}  # tier -> [model_ids in index]
        self._model_capabilities: dict[tuple[str, str], set[str]] = {}
        self._unavailable: set[tuple[str, str]] = set()  # (provider, model) known 404s
        self._index_built_at: float = 0.0
        # User defaults/aliases are read once at startup (hot-path: no per-request
        # DB read). CLI changes apply on the next `serve`; call reload_prefs() to
        # pick them up in-process (tests, the dashboard).
        self._aliases: dict[str, str] = {}
        self._global_default: str | None = None
        self._provider_defaults: dict[str, str] = {}
        self._capability_models: dict[str, list[str]] = {}
        self.reload_prefs()
        self._load_cached_index()

    def reload_prefs(self) -> None:
        self._aliases = {k.lower(): v for k, v in self.prefs.aliases().items()}
        self._global_default = self.prefs.global_default() or None
        self._provider_defaults = {
            k.lower(): v for k, v in self.prefs.provider_defaults().items()
        }
        merged_caps = {k.lower(): list(v) for k, v in self.settings.capability_models.items()}
        merged_caps.update(self.prefs.capability_models())
        self._capability_models = merged_caps

    def capability_model_priority(self, capability: str) -> list[str]:
        return list(self._capability_models.get(capability.lower(), []))

    def _load_cached_index(self) -> None:
        raw = self.db.get_meta("model_index")
        if not raw:
            return
        try:
            data = json.loads(raw)
            self._index = {m: set(ps) for m, ps in data.get("index", {}).items()}
            self._index_built_at = data.get("built_at", 0.0)
            raw_caps = data.get("capabilities", {})
            self._model_capabilities = {
                (pid, m): set(cs)
                for pid, models in raw_caps.items()
                for m, cs in models.items()
            }
            self._rebuild_tier_index()
        except (ValueError, KeyError):
            self._index = {}
            self._model_capabilities = {}

    def _save_cached_index(self) -> None:
        caps_out: dict[str, dict[str, list[str]]] = {}
        for (pid, m), cs in self._model_capabilities.items():
            if cs:
                caps_out.setdefault(pid, {})[m] = sorted(cs)
        self.db.set_meta(
            "model_index",
            json.dumps(
                {
                    "built_at": self._index_built_at,
                    "index": {m: sorted(ps) for m, ps in self._index.items()},
                    "capabilities": caps_out,
                }
            ),
        )

    def _rebuild_tier_index(self) -> None:
        self._tier_index = {}
        for model in self._index:
            t = model_tier(model)
            if t is not None:
                self._tier_index.setdefault(t, []).append(model)

    @property
    def index(self) -> dict[str, set[str]]:
        return self._index

    def index_age(self) -> float:
        return time.time() - self._index_built_at if self._index_built_at else float("inf")

    def mark_unavailable(self, provider: str, model: str) -> None:
        """Remember a (provider, model) that upstream rejected as not callable."""
        self._unavailable.add((provider, model))

    @property
    def unavailable(self) -> set[tuple[str, str]]:
        return self._unavailable

    async def refresh_index(self, secret_for) -> dict[str, list[str]]:
        configured = self.db.providers_with_keys()
        index: dict[str, set[str]] = {}
        discovered: dict[str, list[str]] = {}
        model_caps: dict[tuple[str, str], set[str]] = {}
        secrets: dict[str, str | None] = {}
        for pid in configured:
            try:
                secrets[pid] = secret_for(pid)
            except RuntimeError:
                secrets[pid] = None
        async with httpx.AsyncClient(timeout=30.0) as client:
            results = await asyncio.gather(
                *(self._fetch_models_with_meta(client, pid, secrets[pid]) for pid in configured),
                return_exceptions=True,
            )
        for pid, result in zip(configured, results):
            if isinstance(result, Exception):
                # Preserve previously cached models when a provider refresh fails.
                prev_models = [m for m, ps in self._index.items() if pid in ps]
                discovered[pid] = prev_models
                for m in prev_models:
                    index.setdefault(m, set()).add(pid)
                    if (pid, m) in self._model_capabilities:
                        model_caps[(pid, m)] = self._model_capabilities[(pid, m)]
                continue
            models, meta = result
            discovered[pid] = models
            for m in models:
                index.setdefault(m, set()).add(pid)
            for m, cs in meta.items():
                model_caps[(pid, m)] = cs
        self._index = index
        self._model_capabilities = model_caps
        self._index_built_at = time.time()
        self._unavailable.clear()
        self._rebuild_tier_index()
        self._save_cached_index()
        return discovered

    async def _fetch_models(self, client: httpx.AsyncClient, pid: str, secret: str | None) -> list[str]:
        models, _ = await self._fetch_models_with_meta(client, pid, secret)
        return models

    async def _fetch_models_with_meta(
        self, client: httpx.AsyncClient, pid: str, secret: str | None
    ) -> tuple[list[str], dict[str, set[str]]]:
        prov = self.providers[pid]
        if prov.models_path is None:
            return [], {}
        if not secret and prov.auth != "none":
            return [], {}

        if prov.adapter == "cloudflare":
            account_id = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
            if not account_id:
                return [], {}
            ids: list[str] = []
            meta: dict[str, set[str]] = {}
            page = 1
            while page <= 10:
                url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/models/search"
                resp = await client.get(url, headers=prov.auth_headers(secret or ""), params={"page": page, "per_page": 100})
                resp.raise_for_status()
                payload = resp.json()
                items = payload.get("result") or []
                for item in items:
                    if not isinstance(item, dict) or not item.get("name"):
                        continue
                    name = str(item["name"])
                    ids.append(name)
                    task = ((item.get("task") or {}).get("name") or "").lower()
                    if "text generation" in task:
                        meta[name] = {"chat"}
                    elif "embedding" in task:
                        meta[name] = {"embedding"}
                    elif "text-to-image" in task:
                        meta[name] = {"image_generation"}
                total_pages = ((payload.get("result_info") or {}).get("total_pages")) or 1
                if page >= total_pages or not items:
                    break
                page += 1
            return ids, meta

        if prov.adapter == "bedrock":
            reg = aws_region()
            url = f"https://bedrock.{reg}.amazonaws.com/foundation-models"
            headers = sign_aws_v4("GET", url, secret or "", service="bedrock", region=reg)
            resp = await client.get(url, headers=headers)
            resp.raise_for_status()
            ids = []
            meta = {}
            for item in resp.json().get("modelSummaries") or []:
                if not isinstance(item, dict) or not item.get("modelId"):
                    continue
                mid = str(item["modelId"])
                ids.append(mid)
                in_m = {str(m).upper() for m in (item.get("inputModalities") or ())}
                out_m = {str(m).upper() for m in (item.get("outputModalities") or ())}
                caps: set[str] = set()
                if "TEXT" in out_m:
                    caps.add("chat")
                if "IMAGE" in in_m:
                    caps.add("vision")
                if "EMBEDDING" in out_m:
                    caps.add("embedding")
                if caps:
                    meta[mid] = caps
            return ids, meta

        if prov.adapter == "replicate":
            ids = []
            next_url: str | None = f"{prov.resolve_base_url().rstrip('/')}{prov.models_path}"
            pages = 0
            while next_url and pages < 10:
                resp = await client.get(next_url, headers=prov.auth_headers(secret or ""))
                resp.raise_for_status()
                payload = resp.json()
                for item in payload.get("results") or []:
                    if isinstance(item, dict) and item.get("owner") and item.get("name"):
                        ids.append(f"{item['owner']}/{item['name']}")
                next_url = payload.get("next") if isinstance(payload.get("next"), str) else None
                pages += 1
            return ids, {}

        url = prov.resolve_base_url().rstrip("/") + prov.models_path
        resp = await client.get(
            url, headers=prov.auth_headers(secret or ""), params=prov.auth_params(secret or "")
        )
        resp.raise_for_status()
        return parse_model_metadata(resp.json())

    def resolve(self, model: str, floor: int | None = None) -> Resolution:
        tier = model_tier(model)
        effective_floor = floor if floor is not None else tier

        # Index-first: if the full model string is in the live index, use it.
        # This prevents org-namespaced names like "openai/gpt-oss-120b" from
        # being mis-routed by prefix splitting (e.g. to OpenAI when it lives
        # on Groq).
        providers = self._index.get(model)
        if providers:
            ordered = order_by_priority(sorted(providers), self.settings.provider_priority)
            return Resolution(model, ordered, "index", tier=tier, floor=effective_floor)

        # Explicit prefix (groq/llama-3.3-70b-versatile).
        pid, bare = split_provider_prefix(model, self._known_ids)
        if pid:
            tier = model_tier(bare)
            effective_floor = floor if floor is not None else tier
            return Resolution(bare, [pid], "prefix", tier=tier, floor=effective_floor)

        # Static name patterns.
        guess = match_by_pattern(model, self.providers)
        if guess:
            return Resolution(model, [guess], "pattern", tier=tier, floor=effective_floor)

        return Resolution(model, [], "unknown", tier=tier, floor=effective_floor)

    def _models_at_tier(self, tier: int) -> list[str]:
        """Models in the live index at `tier`, ordered by their best provider's priority."""
        prio = self.settings.provider_priority

        def best_rank(model: str) -> int:
            provs = self._index.get(model, set())
            if not provs:
                return len(prio) + 1
            return min(prio.index(p) if p in prio else len(prio) for p in provs)

        return sorted(self._tier_index.get(tier, []), key=best_rank)

    def materialize(self, value: str) -> str | None:
        """Expand an alias or tier name into a concrete model id.

        - `value` may be an alias ("fast"), a tier ("mid" or "tier:mid"), or a
          plain model id. Alias chains are followed (with a cycle guard).
        - A tier resolves to the best live model at that tier, or None if the
          index has none.
        - A plain model id passes through unchanged.
        """
        v = value
        seen: set[str] = set()
        while v and v.lower() in self._aliases and v.lower() not in seen:
            seen.add(v.lower())
            v = self._aliases[v.lower()]
        name = v[5:] if v.lower().startswith("tier:") else v
        t = TIER_BY_NAME.get(name.lower()) if name else None
        if t is not None:
            models = self._models_at_tier(t)
            return models[0] if models else None
        return v

    def resolve_full(
        self,
        model: str | None,
        provider_hint: str | None,
        floor: int | None,
        capability: str | None = None,
    ) -> Resolution | None:
        """Request-time resolution with defaults, aliases, and a provider hint.

        Precedence is 'model wins, provider is a hint':
          - An explicit model routes normally; a provider hint only reorders the
            candidate providers (or, if the model is otherwise unroutable, picks
            the hinted provider).
          - A missing/`default`/`auto` model falls back to the provider's default
            (when a provider is named), the per-capability priority list (if
            configured), or the global default.

        Returns None only when no model can be determined at all (no model given
        and no default configured). An undetermined-but-named model comes back as
        a Resolution with empty providers (the caller turns that into a 404).
        """
        hint = provider_hint.lower() if provider_hint else None
        chosen = model
        if not chosen or chosen.lower() in ("default", "auto"):
            cap_models = self._capability_models.get(capability.lower(), []) if capability else []
            chosen = (
                (self._provider_defaults.get(hint) if hint else None)
                or (cap_models[0] if cap_models else None)
                or self._global_default
            )
            if not chosen:
                return None

        concrete = self.materialize(chosen) or chosen
        res = self.resolve(concrete, floor=floor)

        if hint:
            if hint in res.providers:
                res.providers = [hint] + [p for p in res.providers if p != hint]
            elif not res.providers and hint in self._known_ids:
                # Model didn't resolve on its own; honor the hint as the target.
                res = Resolution(concrete, [hint], "provider-hint", tier=res.tier, floor=res.floor)
        return res

    def merge_provider_models(self, provider: str, models: list[str]) -> None:
        """Replace one provider's slice of the live index with `models`, then persist."""
        for m in list(self._index):
            self._index[m].discard(provider)
        for m in models:
            self._index.setdefault(m, set()).add(provider)
        self._index = {m: ps for m, ps in self._index.items() if ps}
        self._index_built_at = time.time()
        self._rebuild_tier_index()
        self._save_cached_index()

    def supports_capability(self, provider_id: str, model: str, capability: str) -> bool:
        prov = self.providers.get(provider_id)
        if not prov:
            return False
        runtime_caps = self._model_capabilities.get((provider_id, model))
        if runtime_caps is not None:
            return capability in runtime_caps
        return prov.matches_capability(capability, model)

    def model_capabilities(self, provider_id: str, model: str) -> set[str]:
        prov = self.providers.get(provider_id)
        if not prov:
            return set()
        runtime_caps = self._model_capabilities.get((provider_id, model))
        if runtime_caps is not None:
            return set(runtime_caps)
        return {name for name in prov.capabilities if prov.matches_capability(name, model)}

    def resolve_capability(
        self,
        model: str,
        capability: str,
        provider_hint: str | None = None,
        *,
        require_path: bool = False,
        default_path: str | None = None,
    ) -> Resolution:
        """Resolve a model for a specific capability without falling back to generic patterns."""
        concrete = self.materialize(model) or model
        original = concrete
        prefix, bare_model = split_provider_prefix(concrete, self._known_ids)
        if provider_hint is not None:
            provider_id = provider_hint.strip().lower()
            if prefix == provider_id and not self.supports_capability(provider_id, original, capability):
                concrete = bare_model
        else:
            provider_id = prefix
            if prefix and not self.supports_capability(prefix, original, capability):
                concrete = bare_model

        if not concrete or not concrete.isprintable() or concrete != concrete.strip():
            raise ValueError(f"Send a valid {capability} model ID.")

        if provider_id is not None:
            prov = self.providers.get(provider_id)
            if not prov:
                raise ValueError(f"The selected provider does not support {capability}.")
            if require_path and not prov.capability_path(capability, default_path):
                raise ValueError(f"The selected provider does not support {capability}.")
            if prov.capabilities.get(capability) or (provider_id, concrete) in self._model_capabilities:
                if not self.supports_capability(provider_id, concrete, capability):
                    # Allow explicit pinned model on aggregator providers with empty model patterns (e.g., OpenRouter)
                    cap = prov.capabilities.get(capability)
                    if not (cap and not cap.models):
                        raise ValueError(f"Model '{concrete}' on '{provider_id}' does not support {capability}.")
            elif require_path and not prov.capability_path(capability, default_path):
                raise ValueError(f"The selected provider does not support {capability}.")
            return Resolution(concrete, [provider_id], "provider", tier=model_tier(concrete))

        providers = [
            pid
            for pid, prov in self.providers.items()
            if (not require_path or prov.capability_path(capability, default_path))
            and self.supports_capability(pid, concrete, capability)
        ]
        ordered = order_by_priority(providers, self.settings.provider_priority)
        return Resolution(concrete, ordered, f"capability:{capability}", tier=model_tier(concrete))

    def tier_alternatives(self, tier: int, floor: int, exclude_model: str) -> list[tuple[str, str]]:
        """Find (model, provider) pairs in the index at the given tier (and >= floor).

        Used when all providers for the primary model are exhausted and we want
        to fall back to an equivalent-quality alternative.
        """
        out: list[tuple[str, str]] = []
        for t in sorted(self._tier_index, reverse=True):
            if t < floor or t > tier:
                continue
            for m in self._tier_index.get(t, []):
                if m == exclude_model:
                    continue
                for pid in order_by_priority(
                    sorted(self._index.get(m, set())), self.settings.provider_priority
                ):
                    out.append((m, pid))
        return out

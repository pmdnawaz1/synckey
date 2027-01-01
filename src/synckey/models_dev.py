"""On-demand, slim-cached models.dev lookup for adding providers and models.

Never called during startup or inference requests. Only fetched when the user
adds a provider (matching >=4 typed letters) and explicitly opts to search.
Raw JSON is immediately stripped down to the minimal fields synckey needs and
stored in a single cache file ``$SYNCKEY_HOME/models_dev_cache.json`` (7d TTL).
"""

from __future__ import annotations

import json
import math
import os
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from .catalog import load_protocols_seed
from .config import home
from .tiers import FRONTIER, HIGH, LOW, MID

MODELS_DEV_URL = str(load_protocols_seed().get("sources", {}).get("models_dev", "https://models.dev/api.json"))
CACHE_FILE = "models_dev_cache.json"
CACHE_TTL_SECONDS = 7 * 24 * 3600
REQUEST_TIMEOUT = 8.0
MIN_QUERY_LEN = 4


@dataclass(frozen=True)
class CatalogModel:
    id: str
    name: str
    cost_in: float | None = None
    cost_out: float | None = None

    @property
    def suggested_tier(self) -> int | None:
        if self.cost_out is None:
            return None
        if self.cost_out >= 15:
            return FRONTIER
        if self.cost_out >= 4:
            return HIGH
        if self.cost_out >= 1:
            return MID
        return LOW


@dataclass(frozen=True)
class CatalogProvider:
    id: str
    name: str
    base_url: str
    env: tuple[str, ...]
    doc: str
    npm: str
    models: tuple[CatalogModel, ...]


def _cache_path() -> Path:
    return home() / CACHE_FILE


def _valid_base_url(value: object) -> str:
    if not isinstance(value, str):
        return ""
    url = value.strip().rstrip("/")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    return url


def _valid_price(value: object) -> float | None:
    if type(value) not in (int, float):
        return None
    f = float(value)
    return f if math.isfinite(f) and f >= 0 else None


def slim_catalog(raw: object) -> dict[str, dict]:
    """Strip the full models.dev payload down to minimal provider/model dicts."""
    if not isinstance(raw, dict):
        return {}
    slim: dict[str, dict] = {}
    for pid, spec in raw.items():
        if not isinstance(pid, str) or not isinstance(spec, dict):
            continue
        models_raw = spec.get("models")
        models: list[dict] = []
        if isinstance(models_raw, dict):
            for mid, mspec in models_raw.items():
                if not isinstance(mid, str) or not isinstance(mspec, dict):
                    continue
                cost = mspec.get("cost") if isinstance(mspec.get("cost"), dict) else {}
                cin = _valid_price(cost.get("input"))
                cout = _valid_price(cost.get("output"))
                item: dict = {"id": mid}
                mname = mspec.get("name")
                if isinstance(mname, str) and mname and mname != mid:
                    item["name"] = mname
                if cin is not None:
                    item["in"] = cin
                if cout is not None:
                    item["out"] = cout
                models.append(item)
        models.sort(key=lambda m: m["id"])
        env_raw = spec.get("env")
        env = [str(e) for e in env_raw if isinstance(e, str) and e] if isinstance(env_raw, list) else []
        entry: dict = {
            "id": pid,
            "name": str(spec.get("name") or pid),
            "api": _valid_base_url(spec.get("api")),
            "env": env,
            "doc": str(spec.get("doc") or ""),
            "npm": str(spec.get("npm") or ""),
            "models": models,
        }
        slim[pid] = entry
    return slim


def _read_cache() -> dict | None:
    path = _cache_path()
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("providers"), dict):
            return data
    except (OSError, ValueError):
        pass
    return None


def _write_cache(providers: dict[str, dict]) -> None:
    path = _cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"fetched_at": time.time(), "providers": providers}, separators=(",", ":")),
            encoding="utf-8",
        )
    except OSError:
        pass


def fetch_catalog(*, force: bool = False, timeout: float = REQUEST_TIMEOUT) -> dict[str, dict] | None:
    """Return slimmed provider catalog dict, or None if disabled/unreachable."""
    if os.environ.get("SYNCKEY_NO_MODELS_DEV", "").strip().lower() in ("1", "true", "yes"):
        return None

    cached = _read_cache()
    if cached and not force:
        ts = cached.get("fetched_at", 0)
        if isinstance(ts, (int, float)) and time.time() - ts < CACHE_TTL_SECONDS:
            return cached["providers"]

    req = urllib.request.Request(
        MODELS_DEV_URL,
        headers={"Accept": "application/json", "User-Agent": "synckey"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return cached["providers"] if cached else None
            raw = json.loads(resp.read().decode("utf-8"))
        slim = slim_catalog(raw)
        if not slim:
            return cached["providers"] if cached else None
        _write_cache(slim)
        return slim
    except Exception:
        return cached["providers"] if cached else None


def to_provider(entry: dict) -> CatalogProvider:
    models = tuple(
        CatalogModel(
            id=str(m["id"]),
            name=str(m.get("name") or m["id"]),
            cost_in=_valid_price(m.get("in")),
            cost_out=_valid_price(m.get("out")),
        )
        for m in entry.get("models", [])
        if isinstance(m, dict) and m.get("id")
    )
    return CatalogProvider(
        id=str(entry["id"]),
        name=str(entry.get("name") or entry["id"]),
        base_url=_valid_base_url(entry.get("api")),
        env=tuple(entry.get("env") or ()),
        doc=str(entry.get("doc") or ""),
        npm=str(entry.get("npm") or ""),
        models=models,
    )


def search_providers(query: str, catalog: dict[str, dict], *, limit: int = 12) -> list[CatalogProvider]:
    """Match providers by id/name prefix first, then substring."""
    q = query.strip().lower()
    if not q:
        return []
    prefix_hits: list[CatalogProvider] = []
    sub_hits: list[CatalogProvider] = []
    for pid, entry in sorted(catalog.items()):
        pl = pid.lower()
        nl = str(entry.get("name") or "").lower()
        if pl.startswith(q) or nl.startswith(q):
            prefix_hits.append(to_provider(entry))
        elif q in pl or q in nl:
            sub_hits.append(to_provider(entry))
    return (prefix_hits + sub_hits)[:limit]


def parse_selection(text: str, count: int) -> list[int]:
    """Parse 'all', '1,3,5', '2-4', or '' into sorted unique 0-based indices."""
    s = text.strip().lower()
    if not s:
        return []
    if s in ("all", "*"):
        return list(range(count))
    chosen: set[int] = set()
    for part in s.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo_s, hi_s = part.split("-", 1)
            if lo_s.strip().isdigit() and hi_s.strip().isdigit():
                lo, hi = int(lo_s.strip()), int(hi_s.strip())
                for n in range(min(lo, hi), max(lo, hi) + 1):
                    if 1 <= n <= count:
                        chosen.add(n - 1)
        elif part.isdigit():
            n = int(part)
            if 1 <= n <= count:
                chosen.add(n - 1)
    return sorted(chosen)

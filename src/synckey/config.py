"""Configuration and paths.

State lives under $SYNCKEY_HOME (default ~/.synckey):
    secret.key   Fernet key for sealing provider credentials (0600)
    synckey.db   SQLite: keys, usage, events, key state, metadata
    config.toml  user settings and custom providers

The unified gateway key is generated once at init time; only its SHA-256 hash
is persisted, so the plaintext is shown exactly once.
"""

from __future__ import annotations

import math
import os
import secrets
import sys
from dataclasses import dataclass, field
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

UNIFIED_KEY_PREFIX = "sk-synckey-"


def home() -> Path:
    return Path(os.environ.get("SYNCKEY_HOME", Path.home() / ".synckey"))


def secret_key_path() -> Path:
    return home() / "secret.key"


def db_path() -> Path:
    return Path(os.environ.get("SYNCKEY_DB", home() / "synckey.db"))


def config_path() -> Path:
    return home() / "config.toml"


@dataclass
class Settings:
    host: str = "127.0.0.1"
    port: int = 8787
    strategy: str = "priority"
    live_prices: bool = False
    price_tiers: bool = False
    json_logs: bool = False
    log_level: str = "info"
    log_retention_days: int = 30
    log_max_mb: float = 5.0
    log_backups: int = 2
    budgets: dict = field(default_factory=dict)
    history_days: int = 0
    capacity_wait: float = 30.0
    request_timeout: float = 120.0
    max_connections: int = 600
    max_keepalive: int = 300
    max_json_body_bytes: int = 8 * 1024 * 1024
    # Fallback: ordered preference when several providers serve the same model.
    provider_priority: list[str] = field(default_factory=list)
    cross_provider_fallback: bool = True
    # Per-request attempt budget across the key pool.
    max_retries: int = 6
    default_cooldown: float = 20.0
    # Tier fallback: allow cross-tier fallback to same-tier alternatives.
    tier_fallback_enabled: bool = True
    # Seconds of cooldown remaining before we skip to tier alternatives entirely.
    deep_cooling_threshold: float = 60.0
    # User-defined model -> tier overrides, e.g. {"my-model": "frontier"}.
    tier_overrides: dict[str, str] = field(default_factory=dict)
    # User-defined model pricing overrides, e.g. {"my-model": [1.0, 3.0]}.
    price_overrides: dict[str, list] = field(default_factory=dict)
    custom_providers: list[dict] = field(default_factory=list)
    # Deferred queue: when busy and the caller opts in, accept the request, return a
    # request id, run it when capacity frees, and serve the result on a later GET.
    deferred_enabled: bool = True
    deferred_ttl: float = 3600.0          # keep a finished response this long, then purge
    deferred_poll: float = 5.0            # worker scan interval (seconds)
    deferred_max_queue: int = 1000        # reject new deferrals beyond this many queued
    deferred_max_queue_age: float = 86400.0  # drop a job that never ran within this window

    def __post_init__(self) -> None:
        if self.strategy not in ("priority", "latency", "cost", "reliability"):
            raise ValueError("routing.strategy must be priority, latency, cost or reliability")
        if not isinstance(self.log_level, str) or self.log_level.lower() not in (
            "debug", "info", "warning", "error"
        ):
            raise ValueError("gateway.log_level must be debug, info, warning, or error")
        if type(self.log_retention_days) is not int or not 0 <= self.log_retention_days <= 3650:
            raise ValueError("gateway.log_retention_days must be an integer between 0 and 3650")
        if type(self.log_max_mb) not in (int, float) or not math.isfinite(self.log_max_mb) or self.log_max_mb < 0.1:
            raise ValueError("gateway.log_max_mb must be a number >= 0.1")
        if type(self.log_backups) is not int or not 0 <= self.log_backups <= 50:
            raise ValueError("gateway.log_backups must be an integer between 0 and 50")
        for name in ("live_prices", "price_tiers", "json_logs", "cross_provider_fallback",
                     "tier_fallback_enabled", "deferred_enabled"):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be boolean")
        if not isinstance(self.provider_priority, list) or any(not isinstance(v, str) for v in self.provider_priority):
            raise ValueError("routing.priority must be an array of provider IDs")
        for name in ("max_retries", "max_connections", "max_keepalive", "deferred_max_queue", "port"):
            value = getattr(self, name)
            if type(value) is not int or value < (0 if name in ("max_retries", "max_keepalive") else 1):
                raise ValueError(f"Invalid {name}")
        if self.port > 65535:
            raise ValueError("Invalid port")
        for name in ("request_timeout", "deferred_poll", "deferred_ttl", "deferred_max_queue_age",
                     "default_cooldown", "deep_cooling_threshold", "capacity_wait"):
            value = getattr(self, name)
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError(f"Invalid {name}")
            if value == 0 and name in ("request_timeout", "deferred_poll"):
                raise ValueError(f"{name} must be positive")
        from .tiers import TIER_BY_NAME
        if not isinstance(self.tier_overrides, dict) or any(
            not isinstance(v, str) or v.lower() not in TIER_BY_NAME for v in self.tier_overrides.values()
        ):
            raise ValueError("Invalid tier override")
        for prices in self.price_overrides.values():
            if not isinstance(prices, list) or len(prices) != 2 or not all(
                type(x) in (int, float) and 0 <= x < math.inf for x in prices
            ):
                raise ValueError("Prices require two nonnegative USD amounts")
        for spec in self.custom_providers:
            if not isinstance(spec, dict):
                raise ValueError("Each provider must be a table")
            limit = spec.get("max_request_tokens")
            if limit is not None and (type(limit) is not int or limit < 1):
                raise ValueError("Invalid provider request limit")
        for provider, limits in self.budgets.items():
            if not isinstance(limits, dict) or any(
                key not in ("daily", "monthly") or type(value) not in (int, float)
                or not 0 < value < math.inf for key, value in limits.items()
            ):
                raise ValueError(f"Invalid USD budget for {provider}")
        if type(self.history_days) is not int or not 0 <= self.history_days <= 36500:
            raise ValueError("gateway.history_days must be an integer between 0 and 36500.")
        if not math.isfinite(self.capacity_wait) or self.capacity_wait < 0:
            raise ValueError("gateway.capacity_wait must be finite and nonnegative.")
        if type(self.max_json_body_bytes) is not int or self.max_json_body_bytes <= 0:
            raise ValueError("gateway.max_json_body_bytes must be a positive integer.")

    @classmethod
    def load(cls) -> "Settings":
        path = config_path()
        if not path.exists():
            return cls()
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        gw = data.get("gateway", {})
        routing = data.get("routing", {})
        tiers = data.get("tiers", {})
        deferred = data.get("deferred", {})
        return cls(
            strategy=routing.get("strategy", "priority"),
            live_prices=tiers.get("live_prices", False),
            price_tiers=tiers.get("price_tiers", False),
            json_logs=gw.get("json_logs", False),
            log_level=str(gw.get("log_level", cls.log_level)).lower(),
            log_retention_days=gw.get("log_retention_days", cls.log_retention_days),
            log_max_mb=gw.get("log_max_mb", cls.log_max_mb),
            log_backups=gw.get("log_backups", cls.log_backups),
            budgets=data.get("budgets", {}),
            host=gw.get("host", cls.host),
            port=gw.get("port", cls.port),
            history_days=gw.get("history_days", cls.history_days),
            capacity_wait=gw.get("capacity_wait", cls.capacity_wait),
            request_timeout=gw.get("request_timeout", cls.request_timeout),
            max_connections=gw.get("max_connections", cls.max_connections),
            max_keepalive=gw.get("max_keepalive", cls.max_keepalive),
            max_json_body_bytes=gw.get("max_json_body_bytes", cls.max_json_body_bytes),
            provider_priority=routing.get("priority", []),
            cross_provider_fallback=routing.get("cross_provider_fallback", True),
            max_retries=routing.get("max_retries", cls.max_retries),
            default_cooldown=routing.get("default_cooldown", cls.default_cooldown),
            tier_fallback_enabled=routing.get("tier_fallback", True),
            deep_cooling_threshold=routing.get("deep_cooling_threshold", cls.deep_cooling_threshold),
            tier_overrides=tiers.get("overrides", {}),
            price_overrides=tiers.get("prices", {}),
            custom_providers=data.get("providers", []),
            deferred_enabled=deferred.get("enabled", True),
            deferred_ttl=deferred.get("ttl", cls.deferred_ttl),
            deferred_poll=deferred.get("poll", cls.deferred_poll),
            deferred_max_queue=deferred.get("max_queue", cls.deferred_max_queue),
            deferred_max_queue_age=deferred.get("max_queue_age", cls.deferred_max_queue_age),
        )

    def save(self) -> None:
        """Write current settings back to config.toml."""
        path = config_path()
        self.__post_init__()
        data = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        data.setdefault("routing", {})["strategy"] = self.strategy
        data.setdefault("tiers", {})["live_prices"] = self.live_prices
        data.setdefault("tiers", {})["price_tiers"] = self.price_tiers
        data.setdefault("gateway", {})["json_logs"] = self.json_logs
        data.setdefault("gateway", {})["log_level"] = self.log_level.lower()
        data.setdefault("gateway", {})["log_retention_days"] = self.log_retention_days
        data.setdefault("gateway", {})["log_max_mb"] = self.log_max_mb
        data.setdefault("gateway", {})["log_backups"] = self.log_backups
        data["budgets"] = self.budgets
        data.setdefault("gateway", {})["host"] = self.host
        data.setdefault("gateway", {})["port"] = self.port
        data.setdefault("gateway", {})["history_days"] = self.history_days
        data.setdefault("gateway", {})["capacity_wait"] = self.capacity_wait
        data.setdefault("gateway", {})["request_timeout"] = self.request_timeout
        data.setdefault("gateway", {})["max_connections"] = self.max_connections
        data.setdefault("gateway", {})["max_keepalive"] = self.max_keepalive
        data.setdefault("gateway", {})["max_json_body_bytes"] = self.max_json_body_bytes
        data.setdefault("routing", {})["priority"] = self.provider_priority
        data.setdefault("routing", {})["cross_provider_fallback"] = self.cross_provider_fallback
        data.setdefault("routing", {})["max_retries"] = self.max_retries
        data.setdefault("routing", {})["default_cooldown"] = self.default_cooldown
        data.setdefault("routing", {})["tier_fallback"] = self.tier_fallback_enabled
        data.setdefault("routing", {})["deep_cooling_threshold"] = self.deep_cooling_threshold
        data.setdefault("tiers", {})["overrides"] = self.tier_overrides
        data.setdefault("tiers", {})["prices"] = self.price_overrides
        data["providers"] = self.custom_providers
        data.setdefault("deferred", {})["enabled"] = self.deferred_enabled
        data.setdefault("deferred", {})["ttl"] = self.deferred_ttl
        data.setdefault("deferred", {})["poll"] = self.deferred_poll
        data.setdefault("deferred", {})["max_queue"] = self.deferred_max_queue
        data.setdefault("deferred", {})["max_queue_age"] = self.deferred_max_queue_age

        content = dumps_toml(data)
        tomllib.loads(content)
        temp = path.with_suffix(f".{secrets.token_hex(6)}.tmp")
        try:
            with temp.open("x", encoding="utf-8") as stream:
                temp.chmod(0o600)
                stream.write(content)
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def _toml_key(key: str) -> str:
    if key and all(c.isalnum() or c in "_-" for c in key):
        return key
    return _toml_str(key)


def _toml_str(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _toml_value(value) -> str:
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return _toml_str(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    if isinstance(value, dict):
        inner = ", ".join(f"{_toml_key(k)} = {_toml_value(v)}" for k, v in value.items())
        return "{ " + inner + " }" if inner else "{}"
    raise TypeError(f"Cannot encode {type(value).__name__} as TOML")


def dumps_toml(data: dict) -> str:
    lines: list[str] = []
    # TOML root values must precede the first section header.
    def section(item):
        value = item[1]
        return isinstance(value, dict) or (
            isinstance(value, list) and bool(value) and all(isinstance(v, dict) for v in value)
        )

    for key, value in sorted(data.items(), key=section):
        if isinstance(value, dict):
            lines.append(f"[{key}]")
            for sk, sv in value.items():
                lines.append(f"{_toml_key(sk)} = {_toml_value(sv)}")
            lines.append("")
        elif isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
            for item in value:
                lines.append(f"[[{key}]]")
                for sk, sv in item.items():
                    lines.append(f"{_toml_key(sk)} = {_toml_value(sv)}")
                lines.append("")
        else:
            lines.append(f"{_toml_key(key)} = {_toml_value(value)}")
    return "\n".join(lines).rstrip() + "\n"


def ensure_home() -> Path:
    h = home()
    h.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(h, 0o700)
    except OSError:
        pass
    return h


def generate_unified_key() -> str:
    return UNIFIED_KEY_PREFIX + secrets.token_urlsafe(32)

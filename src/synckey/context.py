"""Shared runtime wiring."""

from __future__ import annotations

import os

from .config import Settings, db_path, secret_key_path
from .crypto import SecretBox
from .db import Database
from .keypool import KeyPool
from .prefs import Prefs
from .providers import BUILTIN, Provider, provider_from_spec
from .router import Router
from .state import StateStore
from .tiers import load_catalog, load_overrides


def merged_providers(settings: Settings, db: Database | None = None) -> dict[str, Provider]:
    providers: dict[str, Provider] = {}
    if db is not None:
        try:
            for spec in db.list_custom_providers():
                prov = provider_from_spec(spec, default_source="sqlite")
                providers[prov.id] = prov
        except Exception:
            providers = dict(BUILTIN)
    else:
        providers = dict(BUILTIN)

    # config.toml [[providers]] stays supported for version-controlled overrides.
    for spec in settings.custom_providers:
        try:
            previous = providers.get(str(spec["id"]).strip().lower())
            prov = provider_from_spec(spec, previous=previous, default_source="toml")
            providers[prov.id] = prov
        except KeyError:
            continue
    return providers


class Context:
    def __init__(self) -> None:
        self.settings = Settings.load()
        self.box = SecretBox(secret_key_path())
        self.db = Database(db_path())
        self.providers = merged_providers(self.settings, self.db)
        self.prefs = Prefs(self.db)
        # Tier and price overrides come from two places: config.toml (static,
        # versioned) and the DB (set via `synckey tier set`). DB wins on conflict.
        merged_tiers = {**self.settings.tier_overrides, **self.prefs.tier_overrides()}
        merged_prices = {**self.settings.price_overrides, **self.prefs.price_overrides()}
        load_overrides(merged_tiers, merged_prices)
        catalog = self.db.get_json("catalog", {}) if self.settings.live_prices else {}
        load_catalog(catalog.get("prices", {}), self.settings.price_tiers)
        self.states = StateStore(self.db.path)
        self.pool = KeyPool(
            self.db,
            self.box,
            self.states,
            default_cooldown=self.settings.default_cooldown,
        )
        self.router = Router(self.db, self.providers, self.settings, self.prefs)

    def discovery_keys(self, provider_id):
        secrets = {}
        for key in self.db.list_keys(provider=provider_id, enabled_only=True):
            try:
                secrets[key.id] = self.box.open(key.secret)
            except RuntimeError:
                continue
        return secrets

    def first_secret(self, provider_id: str) -> str | None:
        keys = self.db.list_keys(provider=provider_id, enabled_only=True)
        if keys:
            return self.box.open(keys[0].secret)
        prov = self.providers.get(provider_id)
        if prov:
            for env in prov.env:
                if os.environ.get(env):
                    return os.environ[env]
        return None

    def reload_providers(self) -> None:
        self.providers = merged_providers(self.settings, self.db)
        self.router.providers = self.providers
        self.router._known_ids = set(self.providers)

    def unified_key_hash(self) -> str | None:
        return self.db.get_meta("unified_key_hash")

    def close(self) -> None:
        self.states.close()
        self.db.close()

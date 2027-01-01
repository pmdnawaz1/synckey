"""SQLite persistence: credentials, usage records, events, metadata."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, digest TEXT UNIQUE,
    enabled INTEGER DEFAULT 1, batch INTEGER DEFAULT 0, daily REAL, monthly REAL
);
CREATE TABLE IF NOT EXISTS spend (
    day TEXT, owner INTEGER, provider TEXT, usd REAL, PRIMARY KEY(day,owner,provider)
);
CREATE TABLE IF NOT EXISTS traces (
    id TEXT PRIMARY KEY, ts REAL, owner INTEGER, status INTEGER, data TEXT
);
CREATE INDEX IF NOT EXISTS idx_trace_time ON traces(ts);
CREATE TABLE IF NOT EXISTS reservations (
    key_id INTEGER PRIMARY KEY, ts REAL, remaining REAL, tokens REAL, rpm REAL, tpm REAL
);
CREATE TABLE IF NOT EXISTS emissions (key_id INTEGER, ts REAL);
CREATE INDEX IF NOT EXISTS idx_emissions ON emissions(key_id,ts);
CREATE INDEX IF NOT EXISTS idx_emission_time ON emissions(ts);
CREATE TABLE IF NOT EXISTS meta (
    name  TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS keys (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    provider   TEXT    NOT NULL,
    label      TEXT    NOT NULL,
    secret     BLOB    NOT NULL,
    hint       TEXT    NOT NULL DEFAULT '',
    enabled    INTEGER NOT NULL DEFAULT 1,
    weight     INTEGER NOT NULL DEFAULT 1,
    rpm_limit  REAL,
    tpm_limit  REAL,
    created_at REAL    NOT NULL
);

CREATE TABLE IF NOT EXISTS usage (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    ts                REAL    NOT NULL,
    provider          TEXT    NOT NULL,
    model             TEXT    NOT NULL,
    key_id            INTEGER,
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens      INTEGER NOT NULL DEFAULT 0,
    cost_usd          REAL,
    status_code       INTEGER NOT NULL DEFAULT 0,
    latency_ms        INTEGER NOT NULL DEFAULT 0,
    stream            INTEGER NOT NULL DEFAULT 0,
    tier              INTEGER,
    error             TEXT,
    audio_seconds     REAL
);

CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          REAL    NOT NULL,
    type        TEXT    NOT NULL,
    key_id      INTEGER,
    provider    TEXT,
    model       TEXT,
    fallback_to TEXT,
    tier_from   INTEGER,
    tier_to     INTEGER,
    chain       TEXT,
    message     TEXT
);

CREATE TABLE IF NOT EXISTS deferred (
    id            TEXT    PRIMARY KEY,
    created_at    REAL    NOT NULL,
    status        TEXT    NOT NULL,        -- queued | running | done | error
    path          TEXT    NOT NULL,        -- e.g. /chat/completions
    body          TEXT    NOT NULL,        -- JSON request body (non-stream)
    model         TEXT,                    -- original model string (may be null)
    provider_hint TEXT,
    floor         INTEGER,
    eta           REAL,                    -- approx unix time the call can run
    response      BLOB,                    -- stored upstream bytes when done
    status_code   INTEGER,
    error         TEXT,
    completed_at  REAL,
    attempts      INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_usage_ts ON usage(ts);
CREATE INDEX IF NOT EXISTS idx_usage_provider ON usage(provider);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS idx_keys_provider ON keys(provider);
CREATE INDEX IF NOT EXISTS idx_deferred_status ON deferred(status);

CREATE TABLE IF NOT EXISTS routing_chains (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         REAL    NOT NULL,
    model      TEXT    NOT NULL,
    provider   TEXT    NOT NULL,
    key_id     INTEGER,
    chain      TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_routing_chains_ts ON routing_chains(ts);

CREATE TABLE IF NOT EXISTS custom_providers (
    id               TEXT    PRIMARY KEY,
    name             TEXT    NOT NULL,
    base_url         TEXT    NOT NULL,
    protocol         TEXT    NOT NULL DEFAULT 'openai',
    auth             TEXT    NOT NULL DEFAULT 'bearer',
    chat_path        TEXT    NOT NULL DEFAULT '',
    models_path      TEXT    NOT NULL DEFAULT '/models',
    env_json         TEXT    NOT NULL DEFAULT '[]',
    headers_json     TEXT    NOT NULL DEFAULT '{}',
    options_json     TEXT    NOT NULL DEFAULT '{}',
    custom_spec_json TEXT    NOT NULL DEFAULT '',
    signup           TEXT    NOT NULL DEFAULT '',
    source           TEXT    NOT NULL DEFAULT 'manual',
    last_verified_at REAL,
    last_latency_ms  INTEGER,
    caps_json        TEXT    NOT NULL DEFAULT '{}',
    updated_at       REAL    NOT NULL
);
"""

USAGE_COLS = (
    "ts, provider, model, key_id, prompt_tokens, completion_tokens, "
    "total_tokens, cost_usd, status_code, latency_ms, stream, tier, error, audio_seconds"
)
USAGE_INSERT = f"INSERT INTO usage({USAGE_COLS}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)"


def tune(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA cache_size=-8000")


@dataclass
class KeyRecord:
    id: int
    provider: str
    label: str
    secret: bytes
    enabled: bool
    weight: int
    rpm_limit: float | None
    tpm_limit: float | None
    created_at: float
    hint: str = ""


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class Database:
    def __init__(self, path: Path, *, read_only: bool = False):
        self.path = Path(path)
        if read_only:
            self.conn = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)
            self.conn.row_factory = sqlite3.Row
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        tune(self.conn)
        self.conn.executescript(SCHEMA)
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            fields = {r[1] for r in self.conn.execute("PRAGMA table_info(deferred)")}
            for name, kind in (("lease_until", "REAL"), ("owner", "INTEGER DEFAULT 0"),
                               ("batch", "TEXT"), ("item", "TEXT"), ("failures", "INTEGER DEFAULT 0")):
                if name not in fields:
                    self.conn.execute(f"ALTER TABLE deferred ADD COLUMN {name} {kind}")
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_due ON deferred(status,eta,created_at)")
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_batch ON deferred(batch)")
            columns = self.conn.execute("PRAGMA table_info(usage)").fetchall()
            if not any(column["name"] == "audio_seconds" for column in columns):
                self.conn.execute("ALTER TABLE usage ADD COLUMN audio_seconds REAL")
            key_cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(keys)").fetchall()}
            if "hint" not in key_cols:
                self.conn.execute("ALTER TABLE keys ADD COLUMN hint TEXT NOT NULL DEFAULT ''")
        self.seed_default_providers()

    def close(self) -> None:
        self.conn.close()

    # meta
    def set_meta(self, name: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(name, value) VALUES(?,?) "
            "ON CONFLICT(name) DO UPDATE SET value=excluded.value",
            (name, value),
        )
        self.conn.commit()

    def get_meta(self, name: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE name=?", (name,)).fetchone()
        return row["value"] if row else None

    def get_json(self, name: str, default=None):
        raw = self.get_meta(name)
        if not raw:
            return default
        try:
            return json.loads(raw)
        except ValueError:
            return default

    def set_json(self, name: str, obj) -> None:
        self.set_meta(name, json.dumps(obj))

    # keys
    def add_key(
        self,
        provider: str,
        label: str,
        secret: bytes,
        weight: int = 1,
        rpm_limit: float | None = None,
        tpm_limit: float | None = None,
        hint: str = "",
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO keys(provider, label, secret, hint, weight, rpm_limit, tpm_limit, created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (provider, label, secret, hint, weight, rpm_limit, tpm_limit, time.time()),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def remove_key(self, key_id: int) -> bool:
        cur = self.conn.execute("DELETE FROM keys WHERE id=?", (key_id,))
        self.conn.commit()
        return cur.rowcount > 0

    # custom providers (stored in SQLite, live-reloaded by gateway)
    def upsert_custom_provider(self, spec: dict) -> None:
        pid = str(spec["id"]).strip().lower()
        now = time.time()
        self.conn.execute(
            "INSERT INTO custom_providers("
            "  id, name, base_url, protocol, auth, chat_path, models_path, "
            "  env_json, headers_json, options_json, custom_spec_json, signup, "
            "  source, last_verified_at, last_latency_ms, caps_json, updated_at"
            ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET "
            "  name=excluded.name, base_url=excluded.base_url, protocol=excluded.protocol, "
            "  auth=excluded.auth, chat_path=excluded.chat_path, models_path=excluded.models_path, "
            "  env_json=excluded.env_json, headers_json=excluded.headers_json, "
            "  options_json=excluded.options_json, custom_spec_json=excluded.custom_spec_json, "
            "  signup=excluded.signup, source=excluded.source, "
            "  last_verified_at=excluded.last_verified_at, last_latency_ms=excluded.last_latency_ms, "
            "  caps_json=excluded.caps_json, updated_at=excluded.updated_at",
            (
                pid,
                str(spec.get("name") or pid),
                str(spec["base_url"]).rstrip("/"),
                str(spec.get("protocol") or "openai").lower(),
                str(spec.get("auth") or "bearer"),
                str(spec.get("chat_path") or ""),
                str(spec.get("models_path") or "/models"),
                json.dumps(list(spec.get("env") or ())),
                json.dumps(dict(spec.get("extra_headers") or {})),
                json.dumps(dict(spec.get("options") or {})),
                json.dumps(spec["custom_spec"]) if spec.get("custom_spec") else "",
                str(spec.get("signup") or ""),
                str(spec.get("source") or "manual"),
                spec.get("last_verified_at"),
                spec.get("last_latency_ms"),
                json.dumps(dict(spec.get("caps") or {})),
                now,
            ),
        )
        self.conn.commit()

    def _row_to_provider_dict(self, r: sqlite3.Row) -> dict:
        def _load(val: str | None, fallback):
            if not val:
                return fallback
            try:
                return json.loads(val)
            except ValueError:
                return fallback

        return {
            "id": r["id"],
            "name": r["name"],
            "base_url": r["base_url"],
            "protocol": r["protocol"] or "openai",
            "auth": r["auth"] or "bearer",
            "chat_path": r["chat_path"] or "",
            "models_path": r["models_path"] or "/models",
            "env": _load(r["env_json"], []),
            "extra_headers": _load(r["headers_json"], {}),
            "options": _load(r["options_json"], {}),
            "custom_spec": _load(r["custom_spec_json"], None),
            "signup": r["signup"] or "",
            "source": r["source"] or "manual",
            "last_verified_at": r["last_verified_at"],
            "last_latency_ms": r["last_latency_ms"],
            "caps": _load(r["caps_json"], {}),
            "updated_at": r["updated_at"],
        }

    def list_custom_providers(self) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM custom_providers ORDER BY id").fetchall()
        return [self._row_to_provider_dict(r) for r in rows]

    def get_custom_provider(self, provider_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM custom_providers WHERE id=?", (provider_id.strip().lower(),)
        ).fetchone()
        return self._row_to_provider_dict(row) if row else None

    def delete_custom_provider(self, provider_id: str) -> bool:
        cur = self.conn.execute(
            "DELETE FROM custom_providers WHERE id=?", (provider_id.strip().lower(),)
        )
        self.conn.commit()
        return cur.rowcount > 0

    def update_custom_provider_probe(
        self,
        provider_id: str,
        *,
        latency_ms: int | None,
        caps: dict | None = None,
        base_url: str | None = None,
        models_path: str | None = None,
        auth: str | None = None,
        protocol: str | None = None,
    ) -> bool:
        existing = self.get_custom_provider(provider_id)
        if not existing:
            return False
        existing["last_verified_at"] = time.time()
        existing["last_latency_ms"] = latency_ms
        if caps is not None:
            existing["caps"] = {**existing.get("caps", {}), **caps}
        if base_url:
            existing["base_url"] = base_url.rstrip("/")
        if models_path:
            existing["models_path"] = models_path
        if auth:
            existing["auth"] = auth
        if protocol:
            existing["protocol"] = protocol
        self.upsert_custom_provider(existing)
        return True

    def seed_default_providers(self, *, force: bool = False) -> int:
        """Seed SQLite custom_providers once from catalog/providers.json.

        Uses INSERT OR IGNORE so user edits are never overwritten, and records
        ``catalog_seeded_v1`` in meta so deleted seed providers stay deleted.
        """
        if not force and self.get_meta("catalog_seeded_v1"):
            return 0
        from .catalog import load_providers_seed

        now = time.time()
        inserted = 0
        for spec in load_providers_seed():
            if not isinstance(spec, dict) or not spec.get("id") or not spec.get("base_url"):
                continue
            pid = str(spec["id"]).strip().lower()
            opts = {}
            for key in (
                "patterns",
                "strip_assistant_reasoning",
                "max_request_tokens",
                "request_limit_note",
                "transcription_path",
                "transcription_models",
            ):
                if key in spec:
                    opts[key] = spec[key]
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO custom_providers("
                "  id, name, base_url, protocol, auth, chat_path, models_path, "
                "  env_json, headers_json, options_json, custom_spec_json, signup, "
                "  source, last_verified_at, last_latency_ms, caps_json, updated_at"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    pid,
                    str(spec.get("name") or pid),
                    str(spec["base_url"]).rstrip("/"),
                    str(spec.get("protocol") or "openai").lower(),
                    str(spec.get("auth") or "bearer"),
                    str(spec.get("chat_path") or ""),
                    str(spec.get("models_path") or "/models"),
                    json.dumps(list(spec.get("env") or ())),
                    json.dumps(dict(spec.get("extra_headers") or {})),
                    json.dumps(opts),
                    "",
                    str(spec.get("signup") or ""),
                    "seed",
                    None,
                    None,
                    json.dumps({"notes": spec["notes"]} if spec.get("notes") else {}),
                    now,
                ),
            )
            inserted += cur.rowcount or 0
        self.set_meta("catalog_seeded_v1", "1")
        return inserted

    def custom_providers_stamp(self) -> tuple[int, float]:
        row = self.conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(updated_at), 0) FROM custom_providers"
        ).fetchone()
        return int(row[0] or 0), float(row[1] or 0.0)

    def set_key_enabled(self, key_id: int, enabled: bool) -> bool:
        cur = self.conn.execute("UPDATE keys SET enabled=? WHERE id=?", (1 if enabled else 0, key_id))
        self.conn.commit()
        return cur.rowcount > 0

    def set_key_limits(self, key_id: int, rpm: float | None, tpm: float | None) -> None:
        self.conn.execute(
            "UPDATE keys SET rpm_limit=?, tpm_limit=? WHERE id=?", (rpm, tpm, key_id)
        )
        self.conn.commit()

    def set_key_weight(self, key_id: int, weight: int) -> None:
        self.conn.execute("UPDATE keys SET weight=? WHERE id=?", (weight, key_id))
        self.conn.commit()

    def list_keys(self, provider: str | None = None, enabled_only: bool = False) -> list[KeyRecord]:
        sql = "SELECT * FROM keys"
        clauses, params = [], []
        if provider:
            clauses.append("provider=?")
            params.append(provider)
        if enabled_only:
            clauses.append("enabled=1")
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY provider, id"
        return [
            KeyRecord(
                id=r["id"],
                provider=r["provider"],
                label=r["label"],
                secret=r["secret"],
                enabled=bool(r["enabled"]),
                weight=r["weight"],
                rpm_limit=r["rpm_limit"],
                tpm_limit=r["tpm_limit"],
                created_at=r["created_at"],
                hint=r["hint"] if "hint" in r.keys() else "",
            )
            for r in self.conn.execute(sql, params).fetchall()
        ]

    def providers_with_keys(self) -> list[str]:
        rows = self.conn.execute(
            "SELECT DISTINCT provider FROM keys WHERE enabled=1 ORDER BY provider"
        ).fetchall()
        return [r["provider"] for r in rows]

    def key_stats(self, since: float | None = None) -> dict[int, dict]:
        """Per-key analytics totals from the usage log."""
        where = "WHERE key_id IS NOT NULL"
        params: list = []
        if since is not None:
            where += " AND ts>=?"
            params.append(since)
        rows = self.conn.execute(
            f"SELECT key_id, COUNT(*) reqs, "
            f"SUM(CASE WHEN status_code>=200 AND status_code<400 AND error IS NULL THEN 1 ELSE 0 END) ok, "
            f"SUM(CASE WHEN status_code>=400 OR error IS NOT NULL THEN 1 ELSE 0 END) errs, "
            f"SUM(CASE WHEN status_code=429 THEN 1 ELSE 0 END) rate_limits, "
            f"SUM(CASE WHEN status_code IN (401,403) THEN 1 ELSE 0 END) auth_errors, "
            f"SUM(prompt_tokens) prompt_tokens, SUM(completion_tokens) completion_tokens, "
            f"SUM(total_tokens) tokens, SUM(audio_seconds) audio_seconds, "
            f"SUM(cost_usd) cost, AVG(NULLIF(latency_ms, 0)) avg_latency, "
            f"MAX(ts) last_used "
            f"FROM usage {where} GROUP BY key_id",
            params,
        ).fetchall()
        err_rows = self.conn.execute(
            f"SELECT key_id, error, status_code, ts FROM usage "
            f"WHERE id IN ("
            f"  SELECT MAX(id) FROM usage {where} AND (status_code>=400 OR error IS NOT NULL) "
            f"  GROUP BY key_id"
            f")",
            params,
        ).fetchall()
        last_err = {
            r["key_id"]: (r["error"] or f"HTTP {r['status_code']}").replace("\n", " ").strip()[:100]
            for r in err_rows
        }
        out: dict[int, dict] = {}
        for r in rows:
            reqs = r["reqs"] or 0
            errs = r["errs"] or 0
            out[r["key_id"]] = {
                "requests": reqs,
                "ok": r["ok"] or 0,
                "errors": errs,
                "error_rate": (errs / reqs) if reqs else 0.0,
                "rate_limits": r["rate_limits"] or 0,
                "auth_errors": r["auth_errors"] or 0,
                "prompt_tokens": r["prompt_tokens"] or 0,
                "completion_tokens": r["completion_tokens"] or 0,
                "tokens": r["tokens"] or 0,
                "audio_seconds": r["audio_seconds"] or 0.0,
                "cost": r["cost"] if r["cost"] is not None else 0.0,
                "avg_latency": float(r["avg_latency"] or 0.0),
                "last_used": r["last_used"],
                "last_error": last_err.get(r["key_id"], ""),
            }
        return out

    def key_model_stats(self, key_id: int, since: float | None = None) -> list[sqlite3.Row]:
        """Per-model analytics breakdown for a single key."""
        where = "WHERE key_id=?"
        params: list = [key_id]
        if since is not None:
            where += " AND ts>=?"
            params.append(since)
        return self.conn.execute(
            f"SELECT model, tier, COUNT(*) requests, "
            f"SUM(CASE WHEN status_code>=400 OR error IS NOT NULL THEN 1 ELSE 0 END) errors, "
            f"SUM(CASE WHEN status_code=429 THEN 1 ELSE 0 END) rate_limits, "
            f"SUM(total_tokens) tokens, SUM(audio_seconds) audio_seconds, "
            f"SUM(cost_usd) cost, AVG(NULLIF(latency_ms, 0)) avg_latency, MAX(ts) last_used "
            f"FROM usage {where} GROUP BY model ORDER BY requests DESC, tokens DESC",
            params,
        ).fetchall()

    # events
    def record_event(
        self,
        *,
        type: str,
        key_id: int | None = None,
        provider: str | None = None,
        model: str | None = None,
        fallback_to: str | None = None,
        tier_from: int | None = None,
        tier_to: int | None = None,
        chain: str | None = None,
        message: str | None = None,
    ) -> None:
        self.conn.execute(
            "INSERT INTO events(ts,type,key_id,provider,model,fallback_to,tier_from,tier_to,chain,message) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (time.time(), type, key_id, provider, model, fallback_to, tier_from, tier_to, chain, message),
        )
        self.conn.commit()

    def record_routing_chain(
        self,
        *,
        model: str,
        provider: str,
        key_id: int,
        chain: str,
    ) -> None:
        """Record the full routing chain for a request for TUI view 4."""
        self.conn.execute(
            "INSERT INTO routing_chains(ts, model, provider, key_id, chain) VALUES(?,?,?,?,?)",
            (time.time(), model, provider, key_id, chain),
        )
        self.conn.commit()

    def recent_events(self, limit: int = 50, event_type: str | None = None) -> list[sqlite3.Row]:
        if event_type:
            return self.conn.execute(
                "SELECT * FROM events WHERE type=? ORDER BY ts DESC LIMIT ?", (event_type, limit)
            ).fetchall()
        return self.conn.execute(
            "SELECT * FROM events ORDER BY ts DESC LIMIT ?", (limit,)
        ).fetchall()

    def recent_routing_chains(self, limit: int = 20) -> list[sqlite3.Row]:
        """Return the most recent routing chains for TUI view 4."""
        return self.conn.execute(
            "SELECT * FROM routing_chains ORDER BY ts DESC LIMIT ?", (limit,)
        ).fetchall()

    # usage reads
    def usage_summary(self, since: float | None = None) -> list[sqlite3.Row]:
        sql = (
            "SELECT provider, model, tier, COUNT(*) requests, "
            "SUM(prompt_tokens) prompt_tokens, SUM(completion_tokens) completion_tokens, "
            "SUM(total_tokens) total_tokens, SUM(cost_usd) cost_usd, "
            "SUM(audio_seconds) audio_seconds, "
            "SUM(CASE WHEN status_code>=400 OR error IS NOT NULL THEN 1 ELSE 0 END) errors, "
            "AVG(latency_ms) avg_latency FROM usage"
        )
        params: list = []
        if since is not None:
            sql += " WHERE ts>=?"
            params.append(since)
        sql += " GROUP BY provider, model ORDER BY total_tokens DESC"
        return self.conn.execute(sql, params).fetchall()

    def usage_totals(self, since: float | None = None) -> sqlite3.Row:
        sql = (
            "SELECT COUNT(*) requests, SUM(total_tokens) total_tokens, "
            "SUM(prompt_tokens) prompt_tokens, SUM(completion_tokens) completion_tokens, "
            "SUM(cost_usd) cost_usd, SUM(audio_seconds) audio_seconds, "
            "SUM(CASE WHEN status_code>=400 OR error IS NOT NULL THEN 1 ELSE 0 END) errors "
            "FROM usage"
        )
        params: list = []
        if since is not None:
            sql += " WHERE ts>=?"
            params.append(since)
        return self.conn.execute(sql, params).fetchone()

    def recent_usage(self, limit: int = 25) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM usage ORDER BY ts DESC LIMIT ?", (limit,)
        ).fetchall()

    # deferred queue
    def create_deferred(
        self,
        *,
        id: str,
        path: str,
        body: str,
        model: str | None,
        provider_hint: str | None,
        floor: int | None,
        eta: float | None,
        owner: int = 0,
        max_queue: int | None = None,
    ) -> bool:
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            if max_queue is not None and self.count_deferred("queued") >= max_queue:
                return False
            self.conn.execute(
                "INSERT INTO deferred(id, created_at, status, path, body, model, "
                "provider_hint, floor, eta, owner) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (id, time.time(), "queued", path, body, model, provider_hint, floor, eta, owner),
            )
            return True

    def get_deferred(self, id: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM deferred WHERE id=?", (id,)).fetchone()

    def queued_deferred(self, limit: int = 50) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM deferred WHERE status='queued' AND COALESCE(eta,0)<=? "
            "ORDER BY created_at, id LIMIT ?", (time.time(), limit),
        ).fetchall()

    def count_deferred(self, status: str | None = None) -> int:
        if status:
            row = self.conn.execute(
                "SELECT COUNT(*) c FROM deferred WHERE status=?", (status,)
            ).fetchone()
        else:
            row = self.conn.execute("SELECT COUNT(*) c FROM deferred").fetchone()
        return row["c"]

    def recent_deferred(self, limit: int = 50) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM deferred ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()

    def set_deferred_running(self, id: str, lease: float = 0, generation=None) -> bool:
        with self.conn:
            return bool(self.conn.execute(
                "UPDATE deferred SET status='running', attempts=attempts+1, lease_until=? "
                "WHERE id=? AND status='queued' AND (? IS NULL OR attempts=?)",
                (time.time() + lease, id, generation, generation),
            ).rowcount)

    def requeue_deferred(self, id: str, eta: float | None, generation=None) -> None:
        self.conn.execute(
            "UPDATE deferred SET status='queued', eta=? WHERE id=? AND (? IS NULL OR attempts=?)", (eta, id, generation, generation)
        )
        self.conn.commit()

    def complete_deferred(self, id: str, status_code: int, response: bytes, generation=None) -> None:
        self.conn.execute(
            "UPDATE deferred SET status='done', status_code=?, response=?, completed_at=? "
            "WHERE id=? AND (? IS NULL OR attempts=?)",
            (status_code, response, time.time(), id, generation, generation),
        )
        self.conn.commit()

    def fail_deferred(self, id: str, status_code: int, error: str, generation=None) -> None:
        self.conn.execute(
            "UPDATE deferred SET status='error', status_code=?, error=?, completed_at=? "
            "WHERE id=? AND (? IS NULL OR attempts=?)",
            (status_code, error[:500], time.time(), id, generation, generation),
        )
        self.conn.commit()

    def reset_running_deferred(self) -> int:
        """On startup, return any 'running' jobs (from a crash) to the queue."""
        cur = self.conn.execute(
            "UPDATE deferred SET status='queued' WHERE status='running' AND COALESCE(lease_until,0)<=?",
            (time.time(),)
        )
        self.conn.commit()
        return cur.rowcount

    def purge_deferred(self, ttl: float, max_queue_age: float) -> int:
        """Delete finished jobs older than `ttl` and queued jobs stuck past `max_queue_age`."""
        now = time.time()
        with self.conn:
            # Keep all results available until the last item has finished.
            self.conn.execute(
                "UPDATE deferred SET status='error', error='Queue time expired', "
                "status_code=408, completed_at=? WHERE batch IS NOT NULL "
                "AND status='queued' AND created_at<?", (now, now-max_queue_age)
            )
            cur = self.conn.execute(
                "DELETE FROM deferred WHERE (batch IS NULL AND ("
                "(status IN ('done','error') AND completed_at < ?) OR "
                "(status='queued' AND created_at < ?))) OR batch IN "
                "(SELECT batch FROM deferred WHERE batch IS NOT NULL GROUP BY batch "
                "HAVING count(*)=count(completed_at) AND max(completed_at)<?)",
                (now-ttl, now-max_queue_age, now-ttl),
            )
            return cur.rowcount

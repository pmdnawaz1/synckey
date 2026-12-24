"""Durable key health state.

In-memory dict is the hot path (zero I/O on reads). SQLite is the durability
layer: written immediately on every health transition so a restart never forgets
which keys are cooling or dead.

Health transitions:
    LIVE    -> COOLING  on 429 (auto-recovers after cooldown_until)
    LIVE    -> DEAD     on 401 or explicit quota exhaustion
    COOLING -> LIVE     automatically when cooldown_until passes (no write needed)
    DEAD    -> LIVE     only via `synckey key enable` (user action)
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from enum import IntEnum

import sqlite3
from pathlib import Path


class Health(IntEnum):
    LIVE    = 0
    COOLING = 1
    DEAD    = 2


@dataclass
class KeyState:
    health: Health = Health.LIVE
    cooldown_until: float = 0.0
    dead_reason: str = ""
    rpm_observed: float | None = None
    observed_at: float = 0.0

    def is_available(self) -> bool:
        if self.health == Health.DEAD:
            return False
        if self.health == Health.COOLING and time.time() < self.cooldown_until:
            return False
        return True

    def cooldown_remaining(self) -> float:
        if self.health == Health.COOLING:
            return max(0.0, self.cooldown_until - time.time())
        return 0.0


_CREATE = """
CREATE TABLE IF NOT EXISTS key_state (
    key_id          INTEGER PRIMARY KEY,
    health          INTEGER NOT NULL DEFAULT 0,
    cooldown_until  REAL    NOT NULL DEFAULT 0,
    dead_reason     TEXT    NOT NULL DEFAULT '',
    rpm_observed    REAL,
    observed_at     REAL NOT NULL DEFAULT 0,
    updated_at      REAL    NOT NULL DEFAULT 0
);
"""

_UPSERT = """
INSERT INTO key_state(key_id, health, cooldown_until, dead_reason, rpm_observed, observed_at, updated_at)
VALUES (?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(key_id) DO UPDATE SET
    health         = excluded.health,
    cooldown_until = excluded.cooldown_until,
    dead_reason    = excluded.dead_reason,
    rpm_observed   = excluded.rpm_observed,
    observed_at    = excluded.observed_at,
    updated_at     = excluded.updated_at
"""


class StateStore:
    """In-memory key health store backed by SQLite for durability."""

    def __init__(self, db_path: Path):
        self._mem: dict[int, KeyState] = {}
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute(_CREATE)
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            columns = {row[1] for row in self._conn.execute("PRAGMA table_info(key_state)")}
            if "observed_at" not in columns:
                self._conn.execute("ALTER TABLE key_state ADD COLUMN observed_at REAL NOT NULL DEFAULT 0")
                self._conn.execute("UPDATE key_state SET observed_at=updated_at WHERE rpm_observed IS NOT NULL")
        self._version = None
        self.sync()

    def sync(self):
        # SQLite changes this counter only for commits from other connections.
        version = self._conn.execute("PRAGMA data_version").fetchone()[0]
        if version != self._version:
            self._load()
            self._version = version

    def _load(self) -> None:
        now = time.time()
        # Explicit columns: older databases may still carry a tpm_observed column.
        for row in self._conn.execute(
            "SELECT key_id, health, cooldown_until, dead_reason, rpm_observed, observed_at FROM key_state"
        ).fetchall():
            key_id, health, cooldown_until, dead_reason, rpm_obs, observed_at = row
            h = Health(health)
            # Expired cooldowns auto-recover to LIVE on load.
            if h == Health.COOLING and cooldown_until <= now:
                h = Health.LIVE
                cooldown_until = 0.0
            self._mem[key_id] = KeyState(
                health=h,
                cooldown_until=cooldown_until,
                dead_reason=dead_reason or "",
                rpm_observed=rpm_obs,
                observed_at=observed_at,
            )

    def _persist(self, key_id: int) -> None:
        st = self._mem[key_id]
        self._conn.execute(
            _UPSERT,
            (
                key_id,
                int(st.health),
                st.cooldown_until,
                st.dead_reason,
                st.rpm_observed,
                st.observed_at,
                time.time(),
            ),
        )
        self._conn.commit()

    def get(self, key_id: int) -> KeyState:
        self.sync()
        return self._mem.get(key_id, KeyState())

    def set_cooling(self, key_id: int, until: float, rpm_observed: float | None = None) -> None:
        st = self.get(key_id)
        if st.health == Health.DEAD:
            return
        until = max(until, st.cooldown_until)
        st.health = Health.COOLING
        st.cooldown_until = until
        if rpm_observed is not None:
            st.rpm_observed = rpm_observed
            st.observed_at = time.time()
        self._mem[key_id] = st
        self._persist(key_id)

    def set_dead(self, key_id: int, reason: str) -> None:
        st = self.get(key_id)
        st.health = Health.DEAD
        st.dead_reason = reason
        self._mem[key_id] = st
        self._persist(key_id)

    def set_live(self, key_id: int) -> None:
        st = self.get(key_id)
        if st.health != Health.LIVE:
            st.health = Health.LIVE
            st.cooldown_until = 0.0
            self._mem[key_id] = st
            self._persist(key_id)

    def all(self) -> dict[int, KeyState]:
        self.sync()
        return dict(self._mem)

    def counts(self, key_ids) -> tuple[int, int, int]:
        live = cooling = dead = 0
        for kid in key_ids:
            st = self._mem.get(kid, KeyState())
            if st.health == Health.DEAD:
                dead += 1
            elif st.health == Health.COOLING and st.cooldown_remaining() > 0:
                cooling += 1
            else:
                live += 1
        return live, cooling, dead

    def close(self) -> None:
        self._conn.close()

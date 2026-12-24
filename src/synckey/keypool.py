"""Key pool: proactive + tier-aware selection.

Selection order for a provider:
  1. LIVE keys whose bucket has capacity  (best: no 429 risk)
  2. LIVE keys whose bucket is exhausted  (might 429 but key itself is healthy)
  3. COOLING keys, soonest-free first     (last resort)
  DEAD keys are never returned.

This means the gateway stops sending to a key *before* it 429s, not after.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from datetime import timezone
from email.utils import parsedate_to_datetime

from .bucket import Bucket, BucketRegistry
from .crypto import SecretBox
from .db import Database, KeyRecord
from .state import Health, StateStore


@dataclass
class Candidate:
    key_id: int
    label: str
    secret: str
    provider: str
    ready: bool          # True if bucket has capacity right now
    cooling: bool
    cooldown_remaining: float
    bucket: Bucket


def parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        delay = float(value)
    except ValueError:
        try:
            deadline = parsedate_to_datetime(value)
            if deadline.tzinfo is None:
                deadline = deadline.replace(tzinfo=timezone.utc)
            delay = max(0.0, deadline.timestamp() - time.time())
        except (ValueError, OverflowError, OSError):
            return None
    return delay if math.isfinite(delay) and delay >= 0 else None


class KeyPool:
    def __init__(
        self,
        db: Database,
        box: SecretBox,
        states: StateStore,
        default_cooldown: float = 20.0,
    ):
        self.db = db
        self.box = box
        self.states = states
        self.default_cooldown = default_cooldown
        self._secrets: dict[int, str] = {}
        self._buckets = BucketRegistry()
        self.shared = False
        self._cursor: dict[str, int] = {}

    def _secret(self, rec: KeyRecord) -> str:
        s = self._secrets.get(rec.id)
        if s is None:
            s = self.box.open(rec.secret)
            self._secrets[rec.id] = s
        return s

    def candidates(self, provider: str, estimated_tokens: int = 0, *, advance: bool = True) -> list[Candidate]:
        records = self.db.list_keys(provider=provider, enabled_only=True)
        if not records:
            return []

        weighted: list[KeyRecord] = []
        for r in records:
            weighted.extend([r] * max(1, r.weight))

        start = self._cursor.get(provider, 0) % len(weighted)
        if advance:
            self._cursor[provider] = start + 1
        rotated = weighted[start:] + weighted[:start]

        now = time.time()
        ready: list[Candidate] = []
        throttled: list[Candidate] = []
        cooling: list[Candidate] = []
        seen: set[int] = set()

        for r in rotated:
            if r.id in seen:
                continue
            seen.add(r.id)

            st = self.states.get(r.id)
            if st.health == Health.DEAD:
                continue

            bucket = self._buckets.for_key(r.id, r.rpm_limit, r.tpm_limit)
            bucket.sync_observation(st.rpm_observed, st.observed_at)
            if self.shared:
                self._restore(r.id, bucket)
            remaining = max(0.0, st.cooldown_until - now) if st.health == Health.COOLING else 0.0
            is_cooling = remaining > 0
            can_send = bucket.can_send(estimated_tokens)
            try:
                secret = self._secret(r)
            except RuntimeError:
                continue

            cand = Candidate(
                key_id=r.id,
                label=r.label,
                secret=secret,
                provider=provider,
                ready=can_send and not is_cooling,
                cooling=is_cooling,
                cooldown_remaining=remaining,
                bucket=bucket,
            )
            if is_cooling:
                cooling.append(cand)
            elif can_send:
                ready.append(cand)
            else:
                throttled.append(cand)

        cooling.sort(key=lambda c: c.cooldown_remaining)
        return ready + throttled + cooling

    def rpm(self, key_id: int) -> int:
        if self.shared:
            return self.db.conn.execute(
                "SELECT COUNT(*) FROM emissions WHERE key_id=? AND ts>?", (key_id, time.time()-60)
            ).fetchone()[0]
        return self._buckets.get(key_id).requests_last_minute()

    def _restore(self, key_id, bucket):
        row = self.db.conn.execute("SELECT * FROM reservations WHERE key_id=?", (key_id,)).fetchone()
        if row:
            elapsed = max(0, time.time() - row["ts"])
            if bucket.rpm_cap and row["rpm"]:
                bucket._req_tokens = min(max(1, bucket.rpm_cap), row["remaining"] + elapsed * bucket.rpm_cap / 60)
            if bucket.tpm_cap and row["tpm"]:
                bucket._tok_tokens = min(bucket.tpm_cap, row["tokens"] + elapsed * bucket.tpm_cap / 60)
            bucket._last_refill = time.monotonic()

    def reserve(self, key_id, tokens):
        bucket = self._buckets.get(key_id)
        if not self.shared:
            if not self.db.conn.execute("SELECT 1 FROM keys WHERE id=? AND enabled=1", (key_id,)).fetchone():
                return False
            if not bucket.can_send(tokens):
                return False
            bucket.consume(tokens)
            return True
        conn = self.db.conn
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT enabled, rpm_limit, tpm_limit FROM keys WHERE id=?", (key_id,)).fetchone()
            state = self.states.get(key_id)
            if not row or not row["enabled"] or not state.is_available():
                return False
            bucket = self._buckets.for_key(key_id, row["rpm_limit"], row["tpm_limit"])
            bucket.sync_observation(state.rpm_observed, state.observed_at)
            self._restore(key_id, bucket)
            if not bucket.can_send(tokens):
                return False
            bucket.consume(tokens)
            now = time.time()
            conn.execute("INSERT OR REPLACE INTO reservations VALUES(?,?,?,?,?,?)",
                         (key_id, now, bucket._req_tokens, bucket._tok_tokens, bucket.rpm_cap, bucket.tpm_cap))
            conn.execute("DELETE FROM emissions WHERE ts<=?", (now-60,))
            conn.execute("INSERT INTO emissions VALUES(?,?)", (key_id, now))
            return True

    def on_success(self, key_id: int) -> None:
        if self.states.get(key_id).is_available():
            self.states.set_live(key_id)
        self._buckets.get(key_id).on_success()

    def on_rate_limit(self, key_id: int, retry_after: float | None, rpm_at_429: float | None = None) -> None:
        cooldown = retry_after if retry_after and retry_after > 0 else self.default_cooldown
        self.states.set_cooling(key_id, time.time() + cooldown, rpm_observed=rpm_at_429)
        bucket = self._buckets.get(key_id)
        bucket.on_rate_limit(retry_after, rpm_at_429)
        if self.shared:
            with self.db.conn:
                self.db.conn.execute("UPDATE reservations SET remaining=0, ts=?, rpm=? WHERE key_id=?",
                                     (time.time(), bucket.rpm_cap, key_id))

    def on_dead(self, key_id: int, reason: str) -> None:
        self.states.set_dead(key_id, reason)

    def on_failure(self, key_id: int) -> None:
        st = self.states.get(key_id)
        fails = (1 if st.health == Health.LIVE else 2)
        delay = min(self.default_cooldown, 2.0 * fails)
        until = time.time() + delay
        if st.health == Health.COOLING and st.cooldown_until > until:
            until = st.cooldown_until
        self.states.set_cooling(key_id, until)

    def consume(self, key_id: int, estimated_tokens: int = 0) -> None:
        self._buckets.get(key_id).consume(estimated_tokens)

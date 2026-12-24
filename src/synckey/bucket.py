"""Per-key proactive rate buckets.

The goal: never send a request that we predict will 429.

Each key gets a token bucket sized to its observed RPM (and optionally TPM).
Before picking a key, we check can_send() -- if it returns False, the key is
proactively skipped. This turns the reactive cycle of "send -> get 429 -> wait"
into "check bucket -> skip -> try next key" with zero wasted upstream calls.

Limit discovery is adaptive:
  - Keys start with unlimited capacity (no limit known yet).
  - On first 429, the current emission rate is recorded as the ceiling and the
    bucket is tightened below it.
  - Retry-After tells us how long the provider is cooling us, which implies the
    reset window; we use that to infer a safer RPM.
  - After N consecutive successes the cap is relaxed by 10% (up to the observed
    max).

Users can also declare RPM/TPM per key in config to skip the discovery phase.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field


@dataclass
class Bucket:
    # Requests per minute limit. None = no limit known yet.
    rpm_cap: float | None = None
    # Tokens per minute limit. None = no limit known yet.
    tpm_cap: float | None = None
    # Current available request tokens (refills continuously).
    _req_tokens: float = field(default=0.0, init=False, repr=False)
    # Current available token-count tokens.
    _tok_tokens: float = field(default=0.0, init=False, repr=False)
    _last_refill: float = field(default_factory=time.monotonic, init=False, repr=False)
    # Rolling request count in the last 60s for emission-rate tracking.
    _window: deque[float] = field(default_factory=deque, init=False, repr=False)
    _consecutive_ok: int = field(default=0, init=False, repr=False)
    _learned_until: float = field(default=0, init=False, repr=False)
    _ceiling: float | None = field(default=None, init=False, repr=False)
    _declared: tuple[float | None, float | None] = field(default=(None, None), init=False, repr=False)

    def __post_init__(self) -> None:
        self._req_tokens = float(self.rpm_cap or 1_000_000)
        self._tok_tokens = float(self.tpm_cap or 1_000_000_000)
        self._last_refill = time.monotonic()

    def _refill(self) -> None:
        now = time.monotonic()
        elapsed = now - self._last_refill
        if elapsed <= 0:
            return
        self._last_refill = now
        if self.rpm_cap is not None:
            self._req_tokens = min(max(1.0, self.rpm_cap), self._req_tokens + elapsed * self.rpm_cap / 60.0)
        if self.tpm_cap is not None:
            self._tok_tokens = min(self.tpm_cap, self._tok_tokens + elapsed * self.tpm_cap / 60.0)

    def requests_last_minute(self) -> int:
        cutoff = time.time() - 60
        while self._window and self._window[0] <= cutoff:
            self._window.popleft()
        return len(self._window)

    def emission_rpm(self) -> float:
        """Estimate actual current emission rate (requests per minute)."""
        now = time.time()
        n = self.requests_last_minute()
        if n <= 1:
            return float(n)
        span = now - self._window[0]
        if span <= 0:
            return float(n)
        return (n - 1) * 60.0 / span

    def can_send(self, estimated_tokens: int = 0) -> bool:
        self._refill()
        if self.rpm_cap is not None and self._req_tokens < 1.0:
            return False
        if self.tpm_cap is not None and self._tok_tokens < estimated_tokens:
            return False
        return True

    def consume(self, estimated_tokens: int = 0) -> None:
        self.requests_last_minute()
        self._window.append(time.time())
        self._req_tokens = max(0.0, self._req_tokens - 1.0)
        if self.tpm_cap is not None and estimated_tokens:
            self._tok_tokens = max(0.0, self._tok_tokens - estimated_tokens)

    def sync_observation(self, rpm: float | None, observed_at: float) -> None:
        """Reuse recent 429 observations without exceeding a configured cap."""
        expires = observed_at + 86400
        declared = self._declared[0]
        if self._learned_until and expires <= time.time():
            self.rpm_cap = declared
            self._ceiling = None
            self._learned_until = 0
        if rpm and rpm > 0 and expires > time.time() and expires != self._learned_until:
            self._learned_until = expires
            self._ceiling = rpm
            self.rpm_cap = min(self.rpm_cap or rpm, rpm * 0.8)
            self._req_tokens = min(self._req_tokens, max(1, self.rpm_cap))

    def on_success(self) -> None:
        self._consecutive_ok += 1
        if self._consecutive_ok >= 20 and self.rpm_cap is not None:
            grown = self.rpm_cap * 1.1
            self.rpm_cap = min(grown, self._ceiling) if self._ceiling is not None else grown
            if self._declared[0]:
                self.rpm_cap = min(self.rpm_cap, self._declared[0])
            self._consecutive_ok = 0

    def on_rate_limit(self, retry_after: float | None, rpm_observed: float | None = None) -> None:
        """Tighten the cap based on a 429 response."""
        self._consecutive_ok = 0
        if rpm_observed and rpm_observed > 0:
            if self._ceiling is None or rpm_observed > self._ceiling:
                self._ceiling = rpm_observed
            new_cap = rpm_observed * 0.80
            self.rpm_cap = new_cap if self.rpm_cap is None else min(self.rpm_cap, new_cap)
        elif self.rpm_cap is None:
            # We had no cap; seed from Retry-After window.
            if retry_after and retry_after > 0:
                # If the window is e.g. 20s, the provider is doing 60/20 = 3 rpm.
                # Be conservative and set it lower.
                self.rpm_cap = max(1.0, (60.0 / retry_after) * 0.7)
            else:
                self.rpm_cap = 30.0  # conservative default
        else:
            self.rpm_cap = max(1.0, self.rpm_cap * 0.75)
        # Drain the bucket so we don't immediately send more.
        self._req_tokens = 0.0

    def seconds_to_capacity(self, estimated_tokens: int = 0) -> float:
        """Time until both request and token budgets can fit this request."""
        self._refill()
        wait = 0.0
        if self.rpm_cap and self._req_tokens < 1:
            wait = (1 - self._req_tokens) * 60 / self.rpm_cap
        if self.tpm_cap and estimated_tokens > self._tok_tokens:
            if estimated_tokens > self.tpm_cap:
                return float("inf")
            wait = max(wait, (estimated_tokens - self._tok_tokens) * 60 / self.tpm_cap)
        return wait


class BucketRegistry:
    """Creates and caches one Bucket per key_id."""

    def __init__(self) -> None:
        self._buckets: dict[int, Bucket] = {}

    def get(self, key_id: int, rpm_cap: float | None = None, tpm_cap: float | None = None) -> Bucket:
        if key_id not in self._buckets:
            self._buckets[key_id] = Bucket(rpm_cap=rpm_cap, tpm_cap=tpm_cap)
        b = self._buckets[key_id]
        if rpm_cap is not None and b.rpm_cap is None:
            b.rpm_cap = rpm_cap
            b._req_tokens = rpm_cap
        if tpm_cap is not None and b.tpm_cap is None:
            b.tpm_cap = tpm_cap
            b._tok_tokens = tpm_cap
        return b

    def for_key(self, key_id: int, rpm_cap: float | None, tpm_cap: float | None) -> Bucket:
        b = self._buckets.get(key_id)
        if b is None or (rpm_cap, tpm_cap) != b._declared:
            b = Bucket(rpm_cap=rpm_cap, tpm_cap=tpm_cap)
            b._declared = (rpm_cap, tpm_cap)
            self._buckets[key_id] = b
        return b

    def drop(self, key_id: int) -> None:
        self._buckets.pop(key_id, None)

"""Per-client-IP token buckets.

The service is a single process behind Caddy, so an in-memory bucket is the whole
truth. It is not a security control — the token is — it only keeps one phone with a
stuck retry loop from spending the upstream quota for everybody.
"""

from __future__ import annotations

import time

_PRUNE_EVERY = 1000


class RateLimiter:
    def __init__(self, rate_per_second: float, burst: int) -> None:
        self._rate = rate_per_second
        self._burst = float(burst)
        self._buckets: dict[str, tuple[float, float]] = {}
        self._since_prune = 0

    def allow(self, client: str) -> bool:
        now = time.monotonic()
        tokens, last_seen = self._buckets.get(client, (self._burst, now))
        tokens = min(self._burst, tokens + (now - last_seen) * self._rate)
        allowed = tokens >= 1.0
        self._buckets[client] = (tokens - 1.0 if allowed else tokens, now)
        # Pruning has to happen on the refusal path too, and that is the whole point:
        # under a distributed flood almost every call is a refusal, so counting only
        # the allowed ones would stop pruning exactly when the dict grows fastest.
        self._maybe_prune(now)
        return allowed

    def reset(self) -> None:
        """Forget every bucket. For tests, which share one process and one client IP."""
        self._buckets.clear()

    def _maybe_prune(self, now: float) -> None:
        """Forget idle clients so the dict cannot grow without bound.

        A bucket that has had time to refill completely carries no state worth
        keeping: recreating it gives the same answer.
        """
        self._since_prune += 1
        if self._since_prune < _PRUNE_EVERY:
            return
        self._since_prune = 0
        idle_for_full_refill = self._burst / self._rate
        self._buckets = {
            client: bucket
            for client, bucket in self._buckets.items()
            if now - bucket[1] < idle_for_full_refill
        }


def client_ip(headers, fallback: str) -> str:
    """The phone's address, not Caddy's.

    Caddy sets `X-Forwarded-For` to the real remote host, and nothing but Caddy can
    reach this port, so the leftmost entry is trustworthy here in a way it would not
    be on a directly exposed service.
    """
    forwarded = headers.get("x-forwarded-for")
    if forwarded:
        first = forwarded.split(",")[0].strip()
        if first:
            return first
    return fallback

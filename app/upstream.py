"""The gate every request to the catalogue source has to pass.

Per-IP request limits protect the box from one bad client. They do nothing for the
thing that is actually irreplaceable here: the upstream credential. A hundred addresses
each staying politely under 5 r/s, all asking for a different search term, is a hundred
cache misses a second going straight at the provider — and the provider answers that by
rate-limiting or banning the key, which cannot be rotated in one deploy the way the
backend token can.

So misses, and only misses, are metered here — twice:

  * globally, a ceiling on what everyone together may spend of the source's quota;
  * per client, so that ceiling cannot be consumed by one caller. Without the second
    bucket the global one is worth very little: a single address holding the backend
    token and asking for a fresh search term every 200ms drains the whole budget, and
    every other phone gets 503 while the source is still being hammered at the full
    rate. The per-client bucket is deliberately a small fraction of the global one —
    real use is nearly all cache hits, which are never metered at all.

Shed load in front of the source rather than pass an outage on to it.
"""

from __future__ import annotations

import asyncio

from app.providers.base import UpstreamError
from app.ratelimit import RateLimiter

_EVERYONE = "upstream"

_BUSY = "the catalogue source is busy, try again shortly"


class UpstreamGate:
    def __init__(
        self,
        rate_per_second: float,
        burst: int,
        max_concurrency: int,
        client_rate_per_second: float | None = None,
        client_burst: int | None = None,
    ) -> None:
        self._budget = RateLimiter(rate_per_second, burst)
        # Defaulting to the global numbers keeps the per-client bucket from being a
        # surprise for a caller that does not configure it: it can then only ever refuse
        # something the global bucket was about to refuse anyway.
        self._client_budget = RateLimiter(
            rate_per_second if client_rate_per_second is None else client_rate_per_second,
            burst if client_burst is None else client_burst,
        )
        self._slots = asyncio.Semaphore(max_concurrency)

    def spend(self, client: str) -> "_Spend":
        """One miss's worth of the source's quota, charged to `client` and to everyone.

        The only way in: a miss that nobody is accountable for is exactly the kind this
        exists to stop, so there is no unattributed variant to reach for by accident.
        """
        return _Spend(self, client)

    def reset(self) -> None:
        """Give the budgets back. For tests, which share one process."""
        self._budget.reset()
        self._client_budget.reset()

    def _charge(self, client: str) -> None:
        # The client's own bucket first: a caller that is over its share must not get to
        # take a token out of the shared budget on its way to being refused.
        if not self._client_budget.allow(client):
            # 503, not 429: 429 is what the middleware says about this client's request
            # rate, which is fine. This is about the source's quota, which is ours.
            raise UpstreamError(_BUSY, status=503)
        if not self._budget.allow(_EVERYONE):
            raise UpstreamError(_BUSY, status=503)


class _Spend:
    def __init__(self, gate: UpstreamGate, client: str) -> None:
        self._gate = gate
        self._client = client

    async def __aenter__(self) -> None:
        self._gate._charge(self._client)
        # Concurrency is a queue rather than a refusal: a short wait behind a few slow
        # requests is better for the app than an error it has to show the user.
        await self._gate._slots.acquire()

    async def __aexit__(self, *_: object) -> None:
        self._gate._slots.release()

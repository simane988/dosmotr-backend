"""The gate every request to the catalogue source has to pass.

Per-IP limits protect the box from one bad client. They do nothing for the thing that
is actually irreplaceable here: the upstream credential. A hundred addresses each
staying politely under 5 r/s, all asking for a different search term, is a hundred
cache misses a second going straight at the provider — and the provider answers that
by rate-limiting or banning the key, which cannot be rotated in one deploy the way the
backend token can.

So misses, and only misses, are metered globally as well: shed load in front of the
source rather than pass an outage on to it.
"""

from __future__ import annotations

import asyncio

from app.providers.base import UpstreamError
from app.ratelimit import RateLimiter

_BUCKET = "upstream"


class UpstreamGate:
    def __init__(self, rate_per_second: float, burst: int, max_concurrency: int) -> None:
        self._budget = RateLimiter(rate_per_second, burst)
        self._slots = asyncio.Semaphore(max_concurrency)

    async def __aenter__(self) -> None:
        if not self._budget.allow(_BUCKET):
            # 503, not 429: the app's own request rate is fine, it is this backend that
            # is refusing to spend more of the source's quota right now.
            raise UpstreamError("the catalogue source is busy, try again shortly", status=503)
        # Concurrency is a queue rather than a refusal: a short wait behind a few slow
        # requests is better for the app than an error it has to show the user.
        await self._slots.acquire()

    async def __aexit__(self, *_: object) -> None:
        self._slots.release()

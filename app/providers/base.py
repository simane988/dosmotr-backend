from __future__ import annotations

from typing import Protocol

from app.contract import MovieDetails, SearchResponse, SeasonDetails, TvDetails


class UpstreamError(Exception):
    """The provider could not answer.

    `status` is what this backend should reply with: 404 when the upstream said the
    title does not exist, 502 for everything else — a broken upstream is our fault
    from the app's point of view, never the app's.
    """

    def __init__(self, message: str, status: int = 502) -> None:
        super().__init__(message)
        self.status = status


class CatalogProvider(Protocol):
    """What a catalogue source has to be able to do.

    Every method returns contract objects, never upstream shapes: mapping is the
    adapter's job, so adding a provider is a new file here plus one line in
    `app.providers.build_provider` — nothing in the routes, nothing in the app.
    """

    name: str

    async def search(self, query: str, page: int) -> SearchResponse: ...

    async def trending(self) -> SearchResponse: ...

    async def tv(self, title_id: int) -> TvDetails: ...

    async def season(self, title_id: int, season_number: int) -> SeasonDetails: ...

    async def movie(self, title_id: int) -> MovieDetails: ...

    def image_url(self, size: str, path: str) -> str:
        """Upstream URL for an artwork the app asked for by contract size."""
        ...

    async def fetch_image(self, size: str, path: str) -> tuple[bytes, str]:
        """Return `(body, content_type)` for an artwork."""
        ...

    async def aclose(self) -> None: ...

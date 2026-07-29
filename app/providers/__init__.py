from __future__ import annotations

from app.config import Settings
from app.providers.base import CatalogProvider, UpstreamError
from app.providers.tmdb import TmdbProvider

__all__ = ["CatalogProvider", "UpstreamError", "build_provider"]


def build_provider(settings: Settings) -> CatalogProvider:
    """The one place that knows which catalogue is in use.

    Swapping source is `CATALOG_PROVIDER` in `.env` plus an adapter next to
    `tmdb.py`; installed builds of the app never notice.
    """
    if settings.catalog_provider == "tmdb":
        return TmdbProvider(
            api_key=settings.upstream_key,
            language=settings.catalog_language,
            include_adult=settings.include_adult,
            timeout=settings.upstream_timeout,
        )
    raise ValueError(f"unknown CATALOG_PROVIDER: {settings.catalog_provider!r}")

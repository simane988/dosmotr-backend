"""TMDB adapter.

Everything TMDB-specific lives here: its paths, its key, its JSON keys, its image
host. The rest of the service only ever sees `app.contract` objects.
"""

from __future__ import annotations

from typing import Any

import httpx

from app.contract import (
    Episode,
    MovieDetails,
    SearchResponse,
    SearchResult,
    SeasonDetails,
    SeasonSummary,
    TvDetails,
)
from app.providers.base import UpstreamError

API_BASE = "https://api.themoviedb.org/3"
IMAGE_BASE = "https://image.tmdb.org/t/p"


def _text(value: Any) -> str:
    """Upstream nulls and empty strings mean the same thing to the app."""
    return value if isinstance(value, str) else ""


def _optional_text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


def _count(value: Any) -> int:
    return int(value) if isinstance(value, (int, float)) else 0


class TmdbProvider:
    name = "tmdb"

    def __init__(self, api_key: str, language: str, include_adult: bool, timeout: float) -> None:
        if not api_key:
            raise ValueError("UPSTREAM_KEY is empty; the tmdb provider cannot authenticate")
        self._api_key = api_key
        self._language = language
        self._include_adult = include_adult
        self._client = httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=True,
            headers={"Accept": "application/json"},
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, **params: Any) -> dict[str, Any]:
        params = {k: v for k, v in params.items() if v is not None}
        params["api_key"] = self._api_key
        params["language"] = self._language
        try:
            response = await self._client.get(f"{API_BASE}{path}", params=params)
        except httpx.HTTPError as exc:
            raise UpstreamError(f"tmdb request failed: {exc}") from exc
        if response.status_code == 404:
            raise UpstreamError("not found upstream", status=404)
        if response.status_code >= 400:
            raise UpstreamError(f"tmdb returned {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise UpstreamError("tmdb returned a body that is not JSON") from exc
        if not isinstance(payload, dict):
            raise UpstreamError("tmdb returned a body that is not an object")
        return payload

    # --- listings -------------------------------------------------------------

    async def search(self, query: str, page: int) -> SearchResponse:
        payload = await self._get(
            "/search/multi",
            query=query,
            page=page,
            include_adult=str(self._include_adult).lower(),
        )
        return self._listing(payload)

    async def trending(self) -> SearchResponse:
        return self._listing(await self._get("/trending/all/week"))

    def _listing(self, payload: dict[str, Any]) -> SearchResponse:
        raw = payload.get("results")
        results = [
            mapped
            for item in (raw if isinstance(raw, list) else [])
            if isinstance(item, dict) and (mapped := self._search_result(item)) is not None
        ]
        return SearchResponse(
            page=_count(payload.get("page")) or 1,
            results=results,
            total_pages=_count(payload.get("total_pages")) or 1,
            total_results=_count(payload.get("total_results")),
        )

    def _search_result(self, item: dict[str, Any]) -> SearchResult | None:
        """`None` for anything that is not a title the app can track.

        Multi-search also returns people, and dropping them here rather than in the
        app keeps `total_results` the only number that lies — which it already did.
        """
        media_type = item.get("media_type")
        if media_type not in ("tv", "movie"):
            return None
        title_id = item.get("id")
        if not isinstance(title_id, int):
            return None
        is_tv = media_type == "tv"
        return SearchResult(
            id=title_id,
            media_type=media_type,
            name=_optional_text(item.get("name")) if is_tv else None,
            title=_optional_text(item.get("title")) if not is_tv else None,
            overview=_text(item.get("overview")),
            poster_path=_optional_text(item.get("poster_path")),
            backdrop_path=_optional_text(item.get("backdrop_path")),
            first_air_date=_optional_text(item.get("first_air_date")) if is_tv else None,
            release_date=_optional_text(item.get("release_date")) if not is_tv else None,
            vote_average=_number(item.get("vote_average")),
        )

    # --- details --------------------------------------------------------------

    async def tv(self, title_id: int) -> TvDetails:
        payload = await self._get(f"/tv/{title_id}")
        raw_seasons = payload.get("seasons")
        seasons = [
            SeasonSummary(
                season_number=_count(season.get("season_number")),
                episode_count=_count(season.get("episode_count")),
                name=_text(season.get("name")),
            )
            for season in (raw_seasons if isinstance(raw_seasons, list) else [])
            if isinstance(season, dict) and isinstance(season.get("season_number"), int)
        ]
        run_times = payload.get("episode_run_time")
        return TvDetails(
            id=_count(payload.get("id")) or title_id,
            name=_text(payload.get("name")),
            overview=_text(payload.get("overview")),
            poster_path=_optional_text(payload.get("poster_path")),
            backdrop_path=_optional_text(payload.get("backdrop_path")),
            first_air_date=_optional_text(payload.get("first_air_date")),
            vote_average=_number(payload.get("vote_average")),
            episode_run_time=[
                int(value)
                for value in (run_times if isinstance(run_times, list) else [])
                if isinstance(value, (int, float)) and value > 0
            ],
            number_of_episodes=_count(payload.get("number_of_episodes")),
            number_of_seasons=_count(payload.get("number_of_seasons")),
            seasons=seasons,
        )

    async def season(self, title_id: int, season_number: int) -> SeasonDetails:
        payload = await self._get(f"/tv/{title_id}/season/{season_number}")
        raw_episodes = payload.get("episodes")
        episodes = [
            Episode(
                episode_number=episode["episode_number"],
                season_number=_count(episode.get("season_number")) or season_number,
                name=_text(episode.get("name")),
                overview=_text(episode.get("overview")),
                air_date=_optional_text(episode.get("air_date")),
                still_path=_optional_text(episode.get("still_path")),
                runtime=int(runtime) if (runtime := _number(episode.get("runtime"))) else None,
            )
            for episode in (raw_episodes if isinstance(raw_episodes, list) else [])
            if isinstance(episode, dict) and isinstance(episode.get("episode_number"), int)
        ]
        return SeasonDetails(
            season_number=_count(payload.get("season_number")) or season_number,
            name=_text(payload.get("name")),
            episodes=episodes,
        )

    async def movie(self, title_id: int) -> MovieDetails:
        payload = await self._get(f"/movie/{title_id}")
        return MovieDetails(
            id=_count(payload.get("id")) or title_id,
            title=_text(payload.get("title")),
            overview=_text(payload.get("overview")),
            poster_path=_optional_text(payload.get("poster_path")),
            backdrop_path=_optional_text(payload.get("backdrop_path")),
            release_date=_optional_text(payload.get("release_date")),
            vote_average=_number(payload.get("vote_average")),
            runtime=int(runtime) if (runtime := _number(payload.get("runtime"))) else None,
        )

    # --- artwork --------------------------------------------------------------

    def image_url(self, size: str, path: str) -> str:
        # TMDB's own size names happen to be the contract's, so this is a join and not
        # a translation table. A provider where that is not true builds one here.
        return f"{IMAGE_BASE}/{size}/{path}"

    async def fetch_image(self, size: str, path: str) -> tuple[bytes, str]:
        try:
            response = await self._client.get(self.image_url(size, path))
        except httpx.HTTPError as exc:
            raise UpstreamError(f"tmdb image request failed: {exc}") from exc
        if response.status_code == 404:
            raise UpstreamError("no such artwork", status=404)
        if response.status_code >= 400:
            raise UpstreamError(f"tmdb images returned {response.status_code}")
        content_type = response.headers.get("content-type", "application/octet-stream")
        return response.content, content_type

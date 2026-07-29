"""The catalogue contract the «Досмотр» app is built against.

These models are the whole public surface of this backend. They are deliberately
*not* the shape of any provider: a provider adapter (`app.providers`) is what turns
whatever an upstream returns into these objects. Changing provider must never change
anything in this file, because installed builds of the app parse exactly these keys.

Field names mirror `data/remote/CatalogDto.kt` in the app. Fields that are not
optional there must never be serialised as null, so they carry defaults here and the
adapters coerce missing upstream values into them.
"""

from __future__ import annotations

import re

from pydantic import BaseModel


class SearchResult(BaseModel):
    """One row of a search or trending listing."""

    id: int
    #: "tv" or "movie". Never "person": people are not titles and the app drops them.
    media_type: str
    #: Series carry `name`, films carry `title`. Only the one matching `media_type`
    #: is filled, so the app can tell them apart without reading `media_type` twice.
    name: str | None = None
    title: str | None = None
    overview: str = ""
    poster_path: str | None = None
    backdrop_path: str | None = None
    first_air_date: str | None = None
    release_date: str | None = None
    vote_average: float | None = None


class SearchResponse(BaseModel):
    page: int = 1
    results: list[SearchResult] = []
    total_pages: int = 1
    total_results: int = 0


class SeasonSummary(BaseModel):
    """A season as it appears in the series details, without its episodes."""

    season_number: int
    episode_count: int = 0
    name: str = ""


class TvDetails(BaseModel):
    id: int
    name: str = ""
    overview: str = ""
    poster_path: str | None = None
    backdrop_path: str | None = None
    first_air_date: str | None = None
    vote_average: float | None = None
    #: Typical episode lengths in minutes. The app takes the first entry as the
    #: runtime of the series; an empty list means "unknown", not zero.
    episode_run_time: list[int] = []
    number_of_episodes: int = 0
    number_of_seasons: int = 0
    seasons: list[SeasonSummary] = []


class Episode(BaseModel):
    episode_number: int
    season_number: int = 0
    name: str = ""
    overview: str = ""
    air_date: str | None = None
    still_path: str | None = None
    runtime: int | None = None


class SeasonDetails(BaseModel):
    season_number: int = 0
    name: str = ""
    episodes: list[Episode] = []


class MovieDetails(BaseModel):
    id: int
    title: str = ""
    overview: str = ""
    poster_path: str | None = None
    backdrop_path: str | None = None
    release_date: str | None = None
    vote_average: float | None = None
    runtime: int | None = None


#: Artwork sizes the app may ask for under `/img/{size}/{path}`. Part of the contract,
#: so an adapter for a provider with different sizes has to map them onto these.
IMAGE_SIZES = frozenset({"w92", "w154", "w185", "w300", "w342", "w500", "w780", "original"})

#: The shape of an artwork path in a catalogue response: one flat segment, a hash-like
#: name, an image extension. Checking the shape rather than only rejecting `..` is what
#: keeps `/img/<size>/<anything>` from being a way to point this backend at arbitrary
#: paths on the provider's image host — a request it makes with our address and our
#: connection, and stores on our disk.
IMAGE_PATH = re.compile(r"[A-Za-z0-9_-]{1,128}\.(?:jpg|jpeg|png|webp|svg)")

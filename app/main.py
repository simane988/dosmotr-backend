"""The «Досмотр» catalogue backend.

The app knows these paths and these response shapes and nothing else. Where the data
comes from is decided by `CATALOG_PROVIDER`, so the source can change without a new
build going out:

    GET /v1/search?query=&page=   catalogue search      -> SearchResponse
    GET /v1/trending              popular this week     -> SearchResponse
    GET /v1/tv/{id}               series details        -> TvDetails
    GET /v1/tv/{id}/season/{n}    season with episodes  -> SeasonDetails
    GET /v1/movie/{id}            film details          -> MovieDetails
    GET /img/{size}/{path}        artwork               -> image bytes
    GET /healthz                  liveness              -> text
    anything else                                       -> 404

Everything but `/healthz` needs `X-Backend-Token`, artwork included. Artwork spends no
upstream key, but it does spend this backend's address, bandwidth and disk against the
provider's image host on request, which is enough of a reason on its own; and an open
`/img` also tells anyone who finds the domain that the rest of it is worth probing.
The app's image loader has to send the header — see README.
"""

from __future__ import annotations

import logging
import secrets
from contextlib import asynccontextmanager
from typing import Any, Awaitable, Callable

from fastapi import APIRouter, Depends, FastAPI, Header, Path, Query, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse

from app.cache import MISSING, ImageCache, JsonCache
from app.config import settings
from app.contract import (
    IMAGE_PATH,
    IMAGE_SIZES,
    MovieDetails,
    SearchResponse,
    SeasonDetails,
    TvDetails,
)
from app.providers import CatalogProvider, UpstreamError, build_provider
from app.ratelimit import RateLimiter, client_ip
from app.upstream import UpstreamGate

log = logging.getLogger("dosmotr")

json_cache = JsonCache(
    ttl=settings.json_cache_ttl,
    error_ttl=settings.json_cache_error_ttl,
    max_entries=settings.json_cache_max_entries,
)
image_cache = ImageCache(
    directory=settings.image_cache_dir,
    ttl=settings.image_cache_ttl,
    max_bytes=settings.image_cache_max_bytes,
    error_ttl=settings.image_cache_error_ttl,
    prune_interval=settings.image_cache_prune_interval,
)
api_limiter = RateLimiter(settings.api_rate_per_second, settings.api_rate_burst)
image_limiter = RateLimiter(settings.image_rate_per_second, settings.image_rate_burst)
upstream_gate = UpstreamGate(
    rate_per_second=settings.upstream_rate_per_second,
    burst=settings.upstream_rate_burst,
    max_concurrency=settings.upstream_max_concurrency,
    client_rate_per_second=settings.upstream_client_rate_per_second,
    client_burst=settings.upstream_client_rate_burst,
)
# Artwork gets its own budget and its own concurrency slots: a burst of poster fetches
# must not be able to spend the catalogue's quota, and a slow image host must not hold
# the slots that `/v1` needs.
image_gate = UpstreamGate(
    rate_per_second=settings.image_upstream_rate_per_second,
    burst=settings.image_upstream_rate_burst,
    max_concurrency=settings.image_upstream_max_concurrency,
    client_rate_per_second=settings.image_upstream_client_rate_per_second,
    client_burst=settings.image_upstream_client_rate_burst,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.provider = build_provider(settings)
    log.info("catalogue provider: %s", app.state.provider.name)
    try:
        yield
    finally:
        await app.state.provider.aclose()


app = FastAPI(
    title="dosmotr-backend",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)


def get_provider(request: Request) -> CatalogProvider:
    return request.app.state.provider


def require_token(x_backend_token: str | None = Header(default=None)) -> None:
    """403, not 401: there is no authentication scheme to negotiate, just one secret."""
    if x_backend_token is None or not secrets.compare_digest(
        x_backend_token, settings.backend_token
    ):
        raise UpstreamError("bad or missing X-Backend-Token", status=403)


def caller(request: Request) -> str:
    """Who a cache miss is charged to in the upstream budget.

    The same address the rate limiter uses, and for the same reason: the token cannot
    tell callers apart — it ships in every build of the app — so the address is the only
    thing here that distinguishes one phone from a script holding the same secret.
    """
    return client_ip(request.headers, request.client.host if request.client else "unknown")


def search_key(query: str) -> str:
    """Cache key for a search term, so trivial variants of it are not separate misses.

    Case and spacing do not change what the source returns, but they do change the key,
    and a distinct key is a distinct upstream call. Collapsing them means `Игра`,
    `игра ` and `игра` cost the quota once between them rather than three times — which
    is exactly the difference between an accidental flood and a deliberate one.
    """
    return " ".join(query.split()).casefold()


@app.middleware("http")
async def rate_limit(request: Request, call_next: Callable[[Request], Awaitable[Response]]):
    path = request.url.path
    limiter = (
        api_limiter
        if path.startswith("/v1/")
        else image_limiter
        if path.startswith("/img/")
        else None
    )
    if limiter is not None:
        who = client_ip(request.headers, request.client.host if request.client else "unknown")
        if not limiter.allow(who):
            return JSONResponse({"error": "rate limited"}, status_code=429)
    return await call_next(request)


@app.exception_handler(UpstreamError)
async def upstream_error_handler(request: Request, exc: UpstreamError) -> JSONResponse:
    if exc.status >= 500:
        log.warning("%s: %s", request.url.path, exc)
    return JSONResponse({"error": str(exc)}, status_code=exc.status)


@app.get("/healthz", include_in_schema=False)
async def healthz() -> PlainTextResponse:
    return PlainTextResponse("ok\n")


v1 = APIRouter(prefix="/v1", dependencies=[Depends(require_token)])


async def _cached(
    key: str, load: Callable[[], Awaitable[Any]], response: Response, who: str
) -> Any:
    """Serve a contract object from the JSON cache, remembering 404s briefly.

    Upstream failures are deliberately not cached: retrying a broken provider on the
    next request is what makes the outage end by itself.
    """

    async def load_or_capture() -> Any:
        try:
            # Inside the cache lock, so only actual misses are metered against the
            # source — a cache hit costs the upstream nothing and must not be shed.
            async with upstream_gate.spend(who):
                return await load()
        except UpstreamError as exc:
            if exc.status == 404:
                return exc
            raise

    value, status = await json_cache.get_or_load(
        key, load_or_capture, is_error=lambda v: isinstance(v, UpstreamError)
    )
    response.headers["X-Cache-Status"] = status
    if isinstance(value, UpstreamError):
        raise value
    return value


@v1.get("/search", response_model=SearchResponse)
async def search(
    response: Response,
    query: str = Query(min_length=1, max_length=200),
    page: int = Query(default=1, ge=1, le=500),
    provider: CatalogProvider = Depends(get_provider),
    who: str = Depends(caller),
) -> SearchResponse:
    return await _cached(
        f"search:{search_key(query)}:{page}", lambda: provider.search(query, page), response, who
    )


@v1.get("/trending", response_model=SearchResponse)
async def trending(
    response: Response,
    provider: CatalogProvider = Depends(get_provider),
    who: str = Depends(caller),
) -> SearchResponse:
    return await _cached("trending", provider.trending, response, who)


@v1.get("/tv/{title_id}", response_model=TvDetails)
async def tv_details(
    response: Response,
    title_id: int = Path(ge=1),
    provider: CatalogProvider = Depends(get_provider),
    who: str = Depends(caller),
) -> TvDetails:
    return await _cached(f"tv:{title_id}", lambda: provider.tv(title_id), response, who)


@v1.get("/tv/{title_id}/season/{season_number}", response_model=SeasonDetails)
async def season_details(
    response: Response,
    title_id: int = Path(ge=1),
    season_number: int = Path(ge=0),
    provider: CatalogProvider = Depends(get_provider),
    who: str = Depends(caller),
) -> SeasonDetails:
    return await _cached(
        f"season:{title_id}:{season_number}",
        lambda: provider.season(title_id, season_number),
        response,
        who,
    )


@v1.get("/movie/{title_id}", response_model=MovieDetails)
async def movie_details(
    response: Response,
    title_id: int = Path(ge=1),
    provider: CatalogProvider = Depends(get_provider),
    who: str = Depends(caller),
) -> MovieDetails:
    return await _cached(f"movie:{title_id}", lambda: provider.movie(title_id), response, who)


app.include_router(v1)


@app.get(
    "/img/{size}/{path:path}",
    include_in_schema=False,
    dependencies=[Depends(require_token)],
)
async def artwork(
    size: str,
    path: str,
    provider: CatalogProvider = Depends(get_provider),
    who: str = Depends(caller),
) -> Response:
    if size not in IMAGE_SIZES:
        raise UpstreamError(f"unknown image size: {size}", status=404)
    # The path comes straight from a catalogue response the app was handed, but it is
    # still user input by the time it comes back. Matching the shape a catalogue path
    # actually has rejects traversal, nested paths and query strings all at once,
    # instead of blacklisting the tricks that were thought of.
    if not IMAGE_PATH.fullmatch(path):
        raise UpstreamError("bad image path", status=404)

    async def load() -> tuple[bytes, str] | None:
        async with image_gate.spend(who):
            try:
                return await provider.fetch_image(size, path)
            except UpstreamError as exc:
                if exc.status == 404:
                    return MISSING
                raise

    body, content_type, status = await image_cache.get_or_load(
        f"{provider.name}:{size}:{path}", load
    )
    if body is None:
        raise UpstreamError("no such artwork", status=404)
    return Response(
        content=body,
        media_type=content_type,
        headers={
            # Artwork paths identify immutable images, so the phone should never ask
            # twice; a month is long enough that Coil's disk cache does the rest.
            "Cache-Control": "public, max-age=2592000",
            "X-Cache-Status": status,
        },
    )

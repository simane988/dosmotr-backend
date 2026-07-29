from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    #: Shared secret the app sends as X-Backend-Token. Rotatable in one deploy.
    backend_token: str
    #: Credential for whichever catalogue `catalog_provider` names. Never ships in the APK.
    upstream_key: str = ""
    catalog_provider: str = "tmdb"

    # Both of these are properties of the source, not of the client, which is why the
    # app never sends them: a phone set to en-US would otherwise mix Russian labels
    # with English synopses.
    catalog_language: str = "ru-RU"
    include_adult: bool = False

    #: How long a mapped JSON response stays served from memory.
    json_cache_ttl: int = 6 * 3600
    json_cache_error_ttl: int = 600
    json_cache_max_entries: int = 2000

    image_cache_dir: str = "/var/cache/dosmotr/img"
    image_cache_ttl: int = 60 * 24 * 3600
    image_cache_max_bytes: int = 4 * 1024**3
    image_cache_error_ttl: int = 600
    image_cache_prune_interval: int = 300

    # Per client IP. Bursts are what a screenful of posters or a fast typist costs.
    api_rate_per_second: float = 5.0
    api_rate_burst: int = 20
    image_rate_per_second: float = 30.0
    image_rate_burst: int = 60

    upstream_timeout: float = 20.0

    # A ceiling on what everyone together can spend of the source's quota. Per-IP limits
    # cannot see a distributed flood; this can, and the upstream credential is the one
    # thing here that cannot be rotated cheaply.
    upstream_rate_per_second: float = 10.0
    upstream_rate_burst: int = 40
    upstream_max_concurrency: int = 16

    # And no single caller may have the whole of it. Only cache misses are counted, and
    # browsing the catalogue normally is almost entirely hits, so this is far more room
    # than a phone needs — while a script walking /v1/search with a fresh term each time
    # runs out after the burst and stops being able to spend the quota for everyone.
    upstream_client_rate_per_second: float = 1.0
    upstream_client_rate_burst: int = 15

    # Artwork is metered apart from the catalogue and much more loosely: no key is spent
    # fetching an image, and one screen of posters the cache has never seen is twenty
    # misses at once — sharing the numbers above would turn scrolling into a 503. What
    # this ceiling protects is our own bandwidth and the image cache volume.
    image_upstream_rate_per_second: float = 40.0
    image_upstream_rate_burst: int = 120
    image_upstream_max_concurrency: int = 16
    image_upstream_client_rate_per_second: float = 8.0
    image_upstream_client_rate_burst: int = 60


settings = Settings()  # type: ignore[call-arg]

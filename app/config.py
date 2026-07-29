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

    # Per client IP. Bursts are what a screenful of posters or a fast typist costs.
    api_rate_per_second: float = 5.0
    api_rate_burst: int = 20
    image_rate_per_second: float = 30.0
    image_rate_burst: int = 60

    upstream_timeout: float = 20.0


settings = Settings()  # type: ignore[call-arg]

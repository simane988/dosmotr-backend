"""The endpoints, driven with a provider that is not TMDB.

Using a stub here is the point: if these pass against something that has never heard
of TMDB, the routes really do depend on the contract and not on the source.
"""

import time

import pytest
from fastapi.testclient import TestClient

from app.cache import ImageCache, JsonCache
from app.contract import MovieDetails, SearchResponse, SearchResult, SeasonDetails, TvDetails
from app.main import app, get_provider, json_cache
from app.providers.base import UpstreamError
from app.ratelimit import RateLimiter, client_ip
from app.upstream import UpstreamGate

TOKEN = {"X-Backend-Token": "test-token"}


class StubProvider:
    name = "stub"

    def __init__(self):
        self.calls = 0
        self.missing = False

    def _guard(self):
        self.calls += 1
        if self.missing:
            raise UpstreamError("not found upstream", status=404)

    async def search(self, query, page):
        self._guard()
        return SearchResponse(
            page=page,
            results=[SearchResult(id=1, media_type="tv", name=query)],
            total_results=1,
        )

    async def trending(self):
        self._guard()
        return SearchResponse(results=[SearchResult(id=2, media_type="movie", title="Кино")])

    async def tv(self, title_id):
        self._guard()
        return TvDetails(id=title_id, name="Сериал")

    async def season(self, title_id, season_number):
        self._guard()
        return SeasonDetails(season_number=season_number, name=f"Сезон {season_number}")

    async def movie(self, title_id):
        self._guard()
        return MovieDetails(id=title_id, title="Фильм")

    def image_url(self, size, path):
        return f"stub://{size}/{path}"

    async def fetch_image(self, size, path):
        self._guard()
        return b"\x89PNG-bytes", "image/png"

    async def aclose(self):
        pass


@pytest.fixture
def provider():
    stub = StubProvider()
    app.dependency_overrides[get_provider] = lambda: stub
    json_cache.clear()
    yield stub
    app.dependency_overrides.clear()


@pytest.fixture
def client(provider):
    with TestClient(app) as made:
        yield made


def test_healthz_needs_no_token(client):
    assert client.get("/healthz").text == "ok\n"


def test_v1_without_a_token_is_refused(client, provider):
    response = client.get("/v1/search", params={"query": "x"})
    assert response.status_code == 403
    assert provider.calls == 0  # nothing of the upstream quota was spent


def test_a_wrong_token_is_refused(client):
    response = client.get("/v1/search", params={"query": "x"}, headers={"X-Backend-Token": "no"})
    assert response.status_code == 403


def test_search_returns_the_contract_shape(client):
    body = client.get("/v1/search", params={"query": "игра"}, headers=TOKEN).json()

    assert body["page"] == 1 and body["total_results"] == 1
    (item,) = body["results"]
    assert item == {
        "id": 1,
        "media_type": "tv",
        "name": "игра",
        "title": None,
        "overview": "",
        "poster_path": None,
        "backdrop_path": None,
        "first_air_date": None,
        "release_date": None,
        "vote_average": None,
    }


def test_an_empty_query_is_rejected_before_the_upstream(client, provider):
    assert client.get("/v1/search", params={"query": ""}, headers=TOKEN).status_code == 422
    assert provider.calls == 0


def test_repeating_a_request_does_not_repeat_the_upstream_call(client, provider):
    first = client.get("/v1/tv/1399", headers=TOKEN)
    second = client.get("/v1/tv/1399", headers=TOKEN)

    assert first.headers["X-Cache-Status"] == "MISS"
    assert second.headers["X-Cache-Status"] == "HIT"
    assert provider.calls == 1
    assert second.json()["name"] == "Сериал"


def test_different_queries_are_cached_apart(client, provider):
    client.get("/v1/search", params={"query": "a"}, headers=TOKEN)
    client.get("/v1/search", params={"query": "b"}, headers=TOKEN)
    assert provider.calls == 2


def test_season_zero_is_a_valid_season(client):
    body = client.get("/v1/tv/1399/season/0", headers=TOKEN).json()
    assert body["season_number"] == 0


def test_a_title_the_source_does_not_have_is_a_404(client, provider):
    provider.missing = True
    assert client.get("/v1/movie/999", headers=TOKEN).status_code == 404


def test_trending_needs_no_query(client):
    body = client.get("/v1/trending", headers=TOKEN).json()
    assert body["results"][0]["title"] == "Кино"


def test_artwork_is_served_without_a_token_and_cached(client, provider):
    first = client.get("/img/w342/abc/def.jpg")
    second = client.get("/img/w342/abc/def.jpg")

    assert first.status_code == 200
    assert first.content == b"\x89PNG-bytes"
    assert first.headers["content-type"] == "image/png"
    assert first.headers["Cache-Control"] == "public, max-age=2592000"
    assert (first.headers["X-Cache-Status"], second.headers["X-Cache-Status"]) == ("MISS", "HIT")
    assert provider.calls == 1


def test_an_unknown_image_size_never_reaches_the_provider(client, provider):
    assert client.get("/img/huge/abc.jpg").status_code == 404
    assert provider.calls == 0


def test_an_image_path_cannot_climb_out_of_the_tree(client, provider):
    # Percent-encoded, or httpx would resolve the `..` away before sending anything
    # and the request under test would never reach the route.
    assert client.get("/img/w342/a/%2e%2e/%2e%2e/etc/passwd").status_code == 404
    assert provider.calls == 0


def test_anything_outside_the_contract_is_a_404(client):
    assert client.get("/3/tv/1399").status_code == 404
    assert client.get("/v1/people/1").status_code == 404


def test_the_upstream_being_broken_is_reported_as_ours(client, provider):
    async def broken(*_):
        raise UpstreamError("upstream is down")

    provider.tv = broken
    assert client.get("/v1/tv/1", headers=TOKEN).status_code == 502


def test_a_broken_upstream_is_not_cached(client, provider):
    calls = {"n": 0}

    async def broken(*_):
        calls["n"] += 1
        raise UpstreamError("upstream is down")

    provider.tv = broken
    client.get("/v1/tv/7", headers=TOKEN)
    client.get("/v1/tv/7", headers=TOKEN)
    assert calls["n"] == 2  # retrying is what makes an outage end by itself


def test_artwork_the_source_does_not_have_is_a_404(client, provider):
    async def missing(*_):
        raise UpstreamError("no such artwork", status=404)

    provider.fetch_image = missing
    assert client.get("/img/w342/gone.jpg").status_code == 404


def test_a_missing_artwork_is_not_fetched_twice(client, provider):
    calls = {"n": 0}

    async def missing(*_):
        calls["n"] += 1
        raise UpstreamError("no such artwork", status=404)

    provider.fetch_image = missing
    client.get("/img/w342/absent.jpg")
    client.get("/img/w342/absent.jpg")
    # Otherwise /img/<anything> is an unauthenticated way to make this box hammer the
    # provider once per request, for as long as somebody cares to keep asking.
    assert calls["n"] == 1


def test_only_cache_misses_are_metered_against_the_source(client, provider, monkeypatch):
    # One request's worth of budget, and effectively no refill during the test.
    monkeypatch.setattr(
        "app.main.upstream_gate", UpstreamGate(rate_per_second=0.0001, burst=1, max_concurrency=4)
    )

    assert client.get("/v1/tv/11", headers=TOKEN).status_code == 200
    # Served from the cache, so it costs the source nothing and must not be shed.
    assert client.get("/v1/tv/11", headers=TOKEN).status_code == 200
    # A miss, with the budget already spent.
    assert client.get("/v1/tv/12", headers=TOKEN).status_code == 503


class TestUpstreamGate:
    async def test_it_sheds_once_the_budget_is_spent(self):
        gate = UpstreamGate(rate_per_second=0.0001, burst=1, max_concurrency=4)

        async with gate:
            pass
        with pytest.raises(UpstreamError) as caught:
            async with gate:
                pass
        # 503, not 429: the client's own rate is fine, we are protecting the upstream.
        assert caught.value.status == 503

    async def test_a_slot_is_returned_even_when_the_call_fails(self):
        gate = UpstreamGate(rate_per_second=1000, burst=1000, max_concurrency=1)

        with pytest.raises(RuntimeError):
            async with gate:
                raise RuntimeError("upstream blew up")

        async with gate:  # would deadlock if the semaphore leaked
            pass


class TestRateLimiter:
    def test_the_burst_is_spent_then_refused(self):
        limiter = RateLimiter(rate_per_second=1, burst=3)
        assert [limiter.allow("1.2.3.4") for _ in range(4)] == [True, True, True, False]

    def test_clients_have_their_own_bucket(self):
        limiter = RateLimiter(rate_per_second=1, burst=1)
        assert limiter.allow("1.2.3.4") and limiter.allow("5.6.7.8")

    def test_tokens_come_back_over_time(self, monkeypatch):
        now = [1000.0]
        monkeypatch.setattr("app.ratelimit.time.monotonic", lambda: now[0])
        limiter = RateLimiter(rate_per_second=2, burst=1)

        assert limiter.allow("1.2.3.4")
        assert not limiter.allow("1.2.3.4")
        now[0] += 0.5
        assert limiter.allow("1.2.3.4")

    def test_idle_clients_are_forgotten_even_while_refusing(self, monkeypatch):
        # Under a distributed flood nearly every call is a refusal. Pruning only on the
        # allowed path meant the table grew fastest exactly when it was never cleaned.
        monkeypatch.setattr("app.ratelimit._PRUNE_EVERY", 10)
        now = [1000.0]
        monkeypatch.setattr("app.ratelimit.time.monotonic", lambda: now[0])
        limiter = RateLimiter(rate_per_second=1, burst=1)

        for i in range(50):
            limiter.allow(f"10.0.0.{i}")
            limiter.allow(f"10.0.0.{i}")  # second call from each is a refusal
        assert len(limiter._buckets) == 50

        now[0] += 3600
        for _ in range(10):  # _PRUNE_EVERY, all of them refusals after the first
            limiter.allow("10.0.1.1")

        assert list(limiter._buckets) == ["10.0.1.1"]

    def test_the_limited_client_is_the_phone_not_the_proxy(self):
        assert client_ip({"x-forwarded-for": "203.0.113.7, 10.0.0.2"}, "10.0.0.1") == "203.0.113.7"
        assert client_ip({}, "10.0.0.1") == "10.0.0.1"


class TestCaches:
    async def test_json_entries_expire(self, monkeypatch):
        now = [0.0]
        monkeypatch.setattr("app.cache.time.monotonic", lambda: now[0])
        cache = JsonCache(ttl=10, max_entries=10)
        calls = {"n": 0}

        async def load():
            calls["n"] += 1
            return "value"

        assert (await cache.get_or_load("k", load))[1] == "MISS"
        assert (await cache.get_or_load("k", load))[1] == "HIT"
        now[0] = 11
        assert (await cache.get_or_load("k", load))[1] == "MISS"
        assert calls["n"] == 2

    async def test_a_missing_title_is_remembered_for_less_time(self, monkeypatch):
        now = [0.0]
        monkeypatch.setattr("app.cache.time.monotonic", lambda: now[0])
        cache = JsonCache(ttl=1000, error_ttl=10, max_entries=10)

        async def load():
            return "gone"

        await cache.get_or_load("k", load, is_error=lambda v: v == "gone")
        now[0] = 11
        assert (await cache.get_or_load("k", load, is_error=lambda v: v == "gone"))[1] == "MISS"

    async def test_the_json_cache_forgets_the_least_recently_used(self):
        cache = JsonCache(ttl=100, max_entries=2)

        async def load():
            return "v"

        for key in ("a", "b", "c"):
            await cache.get_or_load(key, load)
        assert (await cache.get_or_load("a", load))[1] == "MISS"
        assert (await cache.get_or_load("c", load))[1] == "HIT"

    async def test_artwork_survives_a_new_cache_object(self, tmp_path):
        async def load():
            return b"bytes", "image/jpeg"

        first = ImageCache(str(tmp_path), ttl=100, max_bytes=10**6)
        await first.get_or_load("w342:a.jpg", load)

        # What a redeploy looks like: same volume, new process.
        second = ImageCache(str(tmp_path), ttl=100, max_bytes=10**6)
        body, content_type, status = await second.get_or_load("w342:a.jpg", load)
        assert (body, content_type, status) == (b"bytes", "image/jpeg", "HIT")

    async def test_a_missing_artwork_is_remembered_but_not_for_long(self, tmp_path, monkeypatch):
        cache = ImageCache(str(tmp_path), ttl=10**6, max_bytes=10**6, error_ttl=10)
        calls = {"n": 0}

        async def load():
            calls["n"] += 1
            return None  # the source says there is no such image

        body, _, status = await cache.get_or_load("w342:gone.jpg", load)
        assert (body, status) == (None, "MISS")
        assert (await cache.get_or_load("w342:gone.jpg", load))[2] == "HIT"
        assert calls["n"] == 1

        # Far shorter than the 60 days a real image gets: a source that briefly answered
        # 404 for something it does have should correct itself the same day.
        later = time.time() + 11
        monkeypatch.setattr("app.cache.time.time", lambda: later)
        assert (await cache.get_or_load("w342:gone.jpg", load))[2] == "MISS"

    async def test_artwork_is_pruned_once_the_volume_is_full(self, tmp_path):
        # prune_interval=0 because in production the walk is throttled to once every few
        # minutes; here every write should be allowed to trigger it.
        cache = ImageCache(str(tmp_path), ttl=100, max_bytes=2000, prune_interval=0)

        async def load():
            return b"x" * 900, "image/jpeg"

        for i in range(4):
            await cache.get_or_load(f"w342:{i}.jpg", load)

        stored = list(tmp_path.rglob("*.bin"))
        assert sum(p.stat().st_size for p in stored) <= 2000

"""What the TMDB adapter must turn upstream JSON into.

These are the tests that stop a provider swap from silently changing the contract:
they assert the shape the app parses, never the shape TMDB sends.
"""

import pytest

from app.providers.base import UpstreamError
from app.providers.tmdb import TmdbProvider


@pytest.fixture
def provider(monkeypatch):
    made = TmdbProvider(api_key="k", language="ru-RU", include_adult=False, timeout=1)
    payloads: dict[str, dict] = {}

    async def fake_get(path, **params):
        made.last_params = params
        return payloads[path]

    monkeypatch.setattr(made, "_get", fake_get)
    made.payloads = payloads
    return made


async def test_search_drops_people_and_splits_name_from_title(provider):
    provider.payloads["/search/multi"] = {
        "page": 2,
        "total_pages": 7,
        "total_results": 130,
        "results": [
            {"id": 1399, "media_type": "tv", "name": "Игра престолов", "first_air_date": "2011-04-17"},
            {"id": 550, "media_type": "movie", "title": "Бойцовский клуб", "release_date": "1999-10-15"},
            {"id": 9, "media_type": "person", "name": "Кто-то"},
        ],
    }

    result = await provider.search("игра", page=2)

    assert [r.id for r in result.results] == [1399, 550]
    series, film = result.results
    # A series never carries `title` and a film never carries `name`: the app decides
    # which field to read from `media_type`, and a filled other field would be a trap.
    assert (series.name, series.title) == ("Игра престолов", None)
    assert (film.name, film.title) == (None, "Бойцовский клуб")
    assert series.first_air_date == "2011-04-17" and series.release_date is None
    assert film.release_date == "1999-10-15" and film.first_air_date is None
    assert (result.page, result.total_pages, result.total_results) == (2, 7, 130)


async def test_search_asks_upstream_to_filter_adult_content(provider):
    provider.payloads["/search/multi"] = {"results": []}
    await provider.search("что-нибудь", page=1)
    assert provider.last_params["include_adult"] == "false"


async def test_nulls_become_the_defaults_the_app_declares(provider):
    provider.payloads["/search/multi"] = {
        "results": [
            {
                "id": 1,
                "media_type": "movie",
                "title": None,
                "overview": None,
                "poster_path": "",
                "vote_average": None,
            }
        ]
    }

    (item,) = (await provider.search("x", page=1)).results

    assert item.overview == ""  # non-null in the app's DTO
    assert item.title is None and item.poster_path is None and item.vote_average is None


async def test_empty_listing_still_reports_a_first_page(provider):
    provider.payloads["/trending/all/week"] = {}
    result = await provider.trending()
    assert (result.page, result.total_pages, result.results) == (1, 1, [])


async def test_tv_details_keeps_only_seasons_that_have_a_number(provider):
    provider.payloads["/tv/1399"] = {
        "id": 1399,
        "name": "Игра престолов",
        "episode_run_time": [60, 0],
        "number_of_episodes": 73,
        "number_of_seasons": 8,
        "seasons": [
            {"season_number": 0, "episode_count": 5, "name": "Спецвыпуски"},
            {"season_number": 1, "episode_count": 10, "name": "Сезон 1"},
            {"episode_count": 3, "name": "Без номера"},
        ],
    }

    details = await provider.tv(1399)

    assert [s.season_number for s in details.seasons] == [0, 1]
    # A zero-minute episode length is not a length; the app would show "0 ч".
    assert details.episode_run_time == [60]
    assert (details.number_of_episodes, details.number_of_seasons) == (73, 8)


async def test_season_episodes_inherit_the_season_that_was_asked_for(provider):
    provider.payloads["/tv/1399/season/1"] = {
        "name": "Сезон 1",
        "episodes": [
            {"episode_number": 1, "name": "Зима близко", "runtime": 62},
            {"episode_number": 2, "season_number": 1, "runtime": None},
            {"name": "Без номера"},
        ],
    }

    season = await provider.season(1399, 1)

    assert season.season_number == 1
    assert [e.episode_number for e in season.episodes] == [1, 2]
    assert all(e.season_number == 1 for e in season.episodes)
    assert (season.episodes[0].runtime, season.episodes[1].runtime) == (62, None)


async def test_movie_details(provider):
    provider.payloads["/movie/550"] = {
        "id": 550,
        "title": "Бойцовский клуб",
        "runtime": 139,
        "release_date": "1999-10-15",
    }

    movie = await provider.movie(550)

    assert (movie.id, movie.title, movie.runtime) == (550, "Бойцовский клуб", 139)
    assert movie.overview == ""


async def test_a_key_is_required_to_build_the_adapter():
    with pytest.raises(ValueError):
        TmdbProvider(api_key="", language="ru-RU", include_adult=False, timeout=1)


async def test_image_url_uses_the_contract_size(provider):
    assert provider.image_url("w342", "abc.jpg") == "https://image.tmdb.org/t/p/w342/abc.jpg"


async def test_upstream_error_carries_the_status_to_answer_with():
    assert UpstreamError("gone", status=404).status == 404
    assert UpstreamError("broken").status == 502

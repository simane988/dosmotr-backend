# dosmotr-backend

Catalogue backend for the «Досмотр» Android app (`~/projects/dosmotr-app`), deployed with
Docker Compose. A FastAPI service serves the app's own `/v1/*` contract and fills it,
today, from TMDB.

It is not a proxy. Every response is built from the contract models in
`app/contract.py`, and a provider adapter is what turns an upstream's JSON into them.
That is the whole point of the indirection:

- **The app has no idea where titles come from.** It calls `/v1/search`, `/v1/tv/{id}`
  and so on and parses shapes this repo owns. Changing provider is a new adapter plus
  `CATALOG_PROVIDER` in `.env` — installed builds keep working, even if the new source
  spells everything differently.
- **The upstream key never ships.** It exists only in `.env` on the server. Anyone who
  pulls the APK apart finds a backend token, and that token is rotatable in one deploy —
  and since such a token will end up in anyone's hands eventually, what actually protects
  the TMDB key is not the token but a budget (see [below](#what-protects-the-tmdb-key)).
- **Regional blocks stop mattering.** TMDB refuses requests from Russian IPs, but the
  request it sees comes from this server, not from the phone.

Responses are cached, so repeated searches and already-seen posters never leave the box.

Russian version: [README.md](README.md).

## The contract

| Path | Auth | Returns | Cache |
|---|---|---|---|
| `GET /v1/search?query=&page=` | `X-Backend-Token` | `SearchResponse` | 6 h |
| `GET /v1/trending` | `X-Backend-Token` | `SearchResponse` | 6 h |
| `GET /v1/tv/{id}` | `X-Backend-Token` | `TvDetails` | 6 h |
| `GET /v1/tv/{id}/season/{n}` | `X-Backend-Token` | `SeasonDetails` | 6 h |
| `GET /v1/movie/{id}` | `X-Backend-Token` | `MovieDetails` | 6 h |
| `GET /img/{size}/{path}` | `X-Backend-Token` | image bytes | 60 d, on disk |
| `GET /healthz` | none | `ok` | — |
| anything else | — | 404 | — |

The models live in `app/contract.py` and mirror `data/remote/CatalogDto.kt` in the app,
field for field. Fields the app declares non-null are never serialised as null — the
adapters coerce missing upstream values into the same defaults the app would fall back
to. `X-Cache-Status: HIT|MISS` is on every `/v1` and `/img` response.

Search returns only titles: people come back from a multi-search upstream and are
dropped here rather than in the app. Series carry `name` and `first_air_date`, films
carry `title` and `release_date`, and the other field stays null, so `media_type` is the
only thing the app has to branch on.

Artwork needs the token too. No upstream key is spent fetching an image, but an open
`/img` is a way to make this backend fetch from the provider's image host with our
address and our bandwidth and store the result on our disk, as many times as anyone
likes; and an open endpoint on its own tells whoever found the domain that the rest of it
is worth probing. The app's image loader has to send `X-Backend-Token` — for Coil that is
one interceptor on the `OkHttpClient`.

Sizes are validated against the contract's list before anything is fetched, and `{path}`
is checked against the shape a catalogue path actually has: one segment, a name out of
`[A-Za-z0-9_-]`, an image extension. Checking the shape rather than blacklisting `..` is
what rejects nested paths, query strings and everything else nobody thought to list.

Two things are pinned here rather than in the app, because both are properties of the
source and not of the client: `CATALOG_LANGUAGE` (default `ru-RU`) and adult filtering.

A missing title is remembered as a 404 for 10 minutes; a *broken* upstream is not cached
at all, so an outage ends on its own instead of being pinned in front of the app for six
hours.

Rate limits are per client IP: 5 r/s (burst 20) for `/v1`, 30 r/s (burst 60) for images.
Caddy passes the real address through `X-Forwarded-For`, otherwise every bucket would be
Caddy itself. The buckets live in the process, which is also why the container runs a
single uvicorn worker: a second one would halve the cache hit rate and double the limits.

## What protects the TMDB key

The backend token ships in every build of the app, so "presented a token" and "is one of
ours" are not the same thing: whoever decompiles the APK ends up with exactly the rights a
phone has. The one thing here that cannot be restored in a single deploy is the TMDB key,
so it is guarded by a budget rather than by the token.

Only cache misses are counted — a hit costs the source nothing and is never shed. Every
miss is charged twice: to a shared budget (10 r/s, burst 40) and to the caller's own
(1 r/s, burst 15). Without the second bucket the first is worth very little: one address
asking for a fresh search term every 200ms drains the shared budget outright, everyone
else gets 503, and the source is being hammered at full rate throughout. The client bucket
is charged first, so a caller already over its share cannot take a token out of the shared
one on its way to being refused. The refusal is a 503, not a 429: the client's request
rate is fine, it is us declining to spend somebody else's quota.

Artwork gets its own budget (40 r/s, burst 120; 8 r/s, burst 60 per client) and its own
concurrency slots: a screenful of new posters is twenty misses at once, and it must
neither eat the catalogue's quota nor hold the slots `/v1` needs.

The search cache key is normalised — case and spacing are collapsed. `Игра`, `игра ` and
`игра` are one miss between them rather than three, which is exactly the difference
between an accidental flood and a deliberate one.

All of the ceilings are configurable: `UPSTREAM_*` and `IMAGE_UPSTREAM_*` in `.env`.

## Layout

```
app/
├── main.py          routes, auth, rate limiting, cache wiring
├── contract.py      the response models — the app's whole view of this service
├── config.py        settings from the environment
├── cache.py         JSON in memory (TTL + LRU + single-flight), artwork on disk
├── ratelimit.py     per-IP token buckets
├── upstream.py      the source budget — shared and per client
└── providers/
    ├── base.py      CatalogProvider — what a source has to be able to do
    └── tmdb.py      the only adapter today
tests/               mapping tests, endpoint tests against a non-TMDB stub
```

## Adding a provider

1. Write `app/providers/<name>.py` with the methods in `providers/base.py`, returning
   contract objects. Nothing outside that file may know the new source exists.
2. Register it in `build_provider`.
3. Set `CATALOG_PROVIDER=<name>` and `UPSTREAM_KEY` in `.env`, `docker compose up -d`.

Two things the app assumes and an adapter has to honour: ids are integers and stable
(they end up in Room as `tv_1399` / `movie_550`), and season 0 exists but is skipped by
the app, so it must not be renumbered.

## Where to host it

The host has to be **outside Russia** — otherwise TMDB blocks the backend itself — while
still being **reachable from Russia**. Any cheap VPS in Finland, Germany or the
Netherlands (2–3 €/mo) satisfies both. Cloudflare Workers looks tempting and is free, but
Cloudflare is throttled in Russia over ECH, which defeats the whole point.

## Deploy

DNS first: an A record for `BACKEND_DOMAIN` pointing at the host. Caddy's ACME challenge
needs port 80 to already resolve here, so do this before the first `up` — Let's Encrypt
rate-limits repeated failures.

```bash
git clone git@github.com:simane988/dosmotr-backend.git && cd dosmotr-backend
cp .env.example .env
$EDITOR .env                    # UPSTREAM_KEY, BACKEND_TOKEN, BACKEND_DOMAIN
docker compose up -d --build
```

Generate the token with `openssl rand -hex 32`.

Updating is `git pull && docker compose up -d --build`. Only the changed container is
recreated: Caddy keeps its certificate, and the `catalog-images` volume keeps the poster
cache, so a deploy does not send everyone's library back to the upstream for artwork.
The JSON cache is in memory and does start cold — it refills itself within minutes of
use. Rolling back is `git checkout <sha> && docker compose up -d --build`, which is why
the server should only ever build from a committed tree.

### Or: run the published image

CI builds `ghcr.io/simane988/dosmotr-backend` on every green push to `master`, so the
server does not have to build — worth it on a 512 MB box, where `pip install` is the
heaviest thing that ever happens on it. The host then needs only `docker-compose.yml`,
`Caddyfile` and `.env`, with no source checkout at all:

```bash
docker compose pull && docker compose up -d
```

If the repository is private, the package is too: `docker login ghcr.io` once with a
classic PAT that has `read:packages`. Pin or roll back with `CATALOG_TAG=sha-<commit>`
in `.env` — the image is tagged both `latest` and by full commit sha.

Pick one of the two flows per host and stay with it. The compose file declares both
`build` and `image`, so a host that has ever built locally will keep running that stale
build until it is told to `pull`.

Check it:

```bash
curl https://dosmotr.g3ck0-tech.ru/healthz                          # ok
curl -so /dev/null -w '%{http_code}\n' \
  "https://dosmotr.g3ck0-tech.ru/v1/search?query=breaking"           # 403 — no token
curl -H "X-Backend-Token: $BACKEND_TOKEN" \
  "https://dosmotr.g3ck0-tech.ru/v1/search?query=breaking" | head -c 200
curl -so /dev/null -w '%{http_code}\n' \
  https://dosmotr.g3ck0-tech.ru/img/w342/xyz.jpg                     # 403 — artwork too
curl -sI -H "X-Backend-Token: $BACKEND_TOKEN" \
  https://dosmotr.g3ck0-tech.ru/img/w342/xyz.jpg | grep -i x-cache-status
```

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

CI (`.github/workflows/ci.yml`) runs them on 3.12 — the version in the image — for every
push and pull request, and nothing is published to GHCR unless they pass.

`tests/test_tmdb_mapping.py` pins the mapping — the tests that catch a provider swap
quietly changing the contract. `tests/test_api.py` drives every endpoint through a stub
provider that has never heard of TMDB, which is how the routes are kept honest about
depending on the contract and not on the source.

No network is touched by either.

## Point the app at it

In the app's `local.properties` (never committed):

```properties
backend.url=https://dosmotr.g3ck0-tech.ru
backend.token=<the same BACKEND_TOKEN>
```

Then `./gradlew installRelease`. A build with no `backend.url` still compiles: search and
refresh are disabled and only manual entry works.

`X-Backend-Token` is now needed by the image loader as well, not only by Retrofit: in the
app that is an interceptor on the `OkHttpClient` handed to Coil. A build where only
Retrofit sets the header will search and open titles fine but show placeholders in place
of every poster.

## Rotating the token

```bash
$EDITOR .env && docker compose up -d
```

Then rebuild the app with the new `backend.token`. Old builds start getting 403 and show
the "поиск недоступен" empty state, and artwork goes with it — it is behind the same token
now. The library keeps working, since Room is the source of truth and only search and
refresh need the network.

## Attribution

While TMDB is the source, its terms still require the *app* to show the TMDB logo and the
line "This application uses TMDB and the TMDB APIs but is not endorsed, certified, or
otherwise approved by TMDB." Hiding the provider behind this backend does not remove that
obligation — it only removes the coupling.

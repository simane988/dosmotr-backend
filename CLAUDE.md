# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A FastAPI catalogue backend for the Android app «Досмотр» (sibling repo, `~/projects/dosmotr-app`).
It is **not** a proxy: it serves its own contract (`app/contract.py`) and fills it from
whichever upstream `CATALOG_PROVIDER` names — today TMDB. Three things follow from that and
constrain most changes:

- The upstream key never leaves the server; the app holds only `BACKEND_TOKEN`.
- Installed app builds parse exactly the contract shapes, so a provider swap must be invisible to them.
- TMDB refuses Russian IPs, so the host must sit outside Russia while staying reachable from it.

## Commands

There is no venv in the repo and the system Python is 3.14 without `ensurepip`, so tests run in
a container on the same 3.12 the image and CI use:

```bash
docker run --rm -v "$PWD":/src -w /src python:3.12-slim \
  sh -c "pip install -q -r requirements-dev.txt && pytest -q"
```

Same command with `pytest -q tests/test_api.py::test_search_returns_the_contract_shape` for a
single test, or `-k <expr>` for a selection. Nothing in the suite touches the network.

If a local 3.12 with pip is available, `pip install -r requirements-dev.txt && pytest` is what
CI runs (`.github/workflows/ci.yml`, on every push and PR; no green tests, no image published).

Running the service needs `.env` (copy `.env.example`): `docker compose up -d --build`, or
`docker compose pull && docker compose up -d` to run the published GHCR image. `docker compose
config -q` validates the compose file. There is no linter or formatter configured.

## Architecture

Request path: Caddy (TLS, timeouts, real `X-Forwarded-For`) → `app/main.py` → cache → provider.

- `app/contract.py` — the public surface. Field names mirror `data/remote/CatalogDto.kt` in the
  app, and fields the app declared non-null must never serialise as null, which is why they carry
  defaults here and adapters coerce into them. Changing this file breaks installed builds.
- `app/providers/` — `base.py` is the Protocol a source must satisfy; `tmdb.py` is the only
  adapter. All upstream-shaped JSON dies here. Adding a provider is a new file plus one line in
  `build_provider` — nothing in the routes, nothing in the app.
- `app/cache.py` — two caches because the two payloads are nothing alike. `JsonCache`: in-memory,
  TTL + LRU, single-flight per key. `ImageCache`: on a volume, survives redeploy, sha256 fan-out,
  size-capped with throttled pruning, every filesystem call on a thread. Both cache "the source
  says this does not exist" as a short-lived tombstone; neither caches a *broken* upstream, so an
  outage ends by itself.
- `app/ratelimit.py` / `app/upstream.py` — two different defences, easy to confuse:
  - `RateLimiter` (per client IP, in the HTTP middleware) protects the box. Refusal is **429**.
  - `UpstreamGate` protects the upstream key, which is the one secret a deploy cannot replace.
    It meters **cache misses only** — a hit costs the source nothing — against a shared budget
    *and* the individual caller's, the client bucket charged first. Refusal is **503**: the
    client's request rate is fine, we are declining to spend someone else's quota. `/v1` and
    `/img` have separate gates on purpose.

`BACKEND_TOKEN` ships in every APK, so it says "this is the app", never "this caller may be
trusted with the quota". Treat holding it as unauthenticated for anything the budget guards.

## Constraints worth knowing before editing

- **One uvicorn worker, deliberately.** The JSON cache and every token bucket live in the
  process; a second worker halves the hit rate and doubles the effective limits.
- **`docker-compose.yml` enumerates environment variables explicitly.** A new setting has to be
  added in three places — `app/config.py`, `.env.example`, and the compose `environment:` block —
  or it silently keeps its default in production.
- **The container is `read_only`** apart from the image-cache volume, and drops to uid 10001.
- **Tests share one process and one client IP.** Module-level limiters and gates are reset in the
  `provider` fixture in `tests/test_api.py`; without that a test fails because of how many
  requests the tests before it made.
- `tests/test_api.py` drives the routes through a stub provider that has never heard of TMDB —
  that is what proves the routes depend on the contract and not the source. `test_tmdb_mapping.py`
  pins the mapping and is what catches a provider swap changing the contract.
- **`README.md` and `README-EN.md` are the same document in two languages.** Update both.
- TMDB attribution stays the *app's* obligation while TMDB is the source; hiding the provider
  behind this backend removes the coupling, not the requirement.

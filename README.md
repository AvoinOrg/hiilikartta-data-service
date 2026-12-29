# hiilikartta-data-service

Backend service for **Hiilikartta / climate-map** that calculates vegetation + soil carbon estimates for zoning-plan areas.

The service exposes a FastAPI HTTP API that accepts a zipped vector dataset (polygons), runs a PostGIS-backed calculation asynchronously, and stores results to a “state” Postgres database. The heavy spatial work (rasters, segment aggregation) is done against a separate PostGIS **GIS database** that already contains the required datasets.

## Architecture (runtime)

- **API** (`app/main.py`, FastAPI): HTTP endpoints, plan persistence, serves results.
- **Worker** (`app/saq_worker.py`, SAQ): background jobs; calculates per-feature results and updates the state DB.
- **Redis**: SAQ job queue + distributed GIS throttling semaphore.
- **State DB** (Postgres): stores uploaded plans + calculation outputs (JSONB).
- **GIS DB** (external PostGIS): provides rasters/segments/regions needed by the calculation.

`docker-compose.*.yml` spins up everything except the GIS DB.

## Tech stack (selected)

- **Web/API**: FastAPI, Uvicorn (dev) / Gunicorn+UvicornWorker (prod)
- **Async DB**: SQLAlchemy 2.x (async) + `asyncpg`
- **Migrations**: Alembic (+ `alembic-postgresql-enum`)
- **Geo**: GeoPandas + Shapely + Rasterio stack
- **Async jobs**: SAQ + Redis
- **Auth**: Zitadel token introspection via Authlib + Requests

## API (service usage)

### Endpoints

Large payload endpoints (`GET /calculation`, `GET /plan`, `GET /plan/external`) return **gzip-compressed** bodies (`Content-Encoding: gzip`). Many HTTP clients handle this automatically; with `curl` use `--compressed`.

- `POST /calculation?id=<uuid>&visible_id=<string>&name=<string>&forestry_scenario=<1|2|3>`
  - `multipart/form-data` with field `file` (a zipped dataset readable by GeoPandas).
  - Creates/updates a plan and enqueues a background job (`calculate_piece`).
  - `forestry_scenario` is optional and defaults to `1`.
  - Auth is optional; if a valid token is provided, the plan is associated with that user.
- `GET /calculation?id=<uuid>`
  - `202` while processing, `200` when finished, `206` if the plan ended in an error state.
  - Returns the stored `forestry_scenario`; when finished it also returns `data.totals` and `data.areas` (GeoJSON stored in DB).
- `GET /plan/external?id=<uuid>`
  - Public “share” endpoint: returns `{id, name, forestry_scenario, report_data?}`.

Authenticated (Zitadel) endpoints:

- `PUT /plan?id=<uuid>&visible_id=<string>&name=<string>` (upload/replace plan data)
- `GET /plan?id=<uuid>` (fetch a user’s plan)
- `DELETE /plan?id=<uuid>`
- `GET /user/plans`

FastAPI docs: `GET /docs`

### Typical client flow

1. Send a ZIP file in the multipart field `file` to `POST /calculation`. Pass `id` (a fresh UUID), `visible_id`, `name` and optionally `forestry_scenario` in the query string. Reusing an existing ID replaces its input and starts a fresh report unless it is already processing.
2. Poll `GET /calculation?id=...` while the response is `202`. Stop on `206` (`ERROR`) or `200` (`FINISHED`).
3. Check that the number of entries in `data.areas.features` matches `total_indices` before using `data.totals`. The worker can skip a feature after a timeout or repeated failures.

Example (dev):

```bash
PLAN_ID=$(python -c 'import uuid; print(uuid.uuid4())')

curl --compressed -F "file=@tests/data/test-data-small-polygon.zip" \
  "http://localhost:8000/calculation?id=$PLAN_ID&visible_id=demo&name=Demo&forestry_scenario=1"

curl --compressed "http://localhost:8000/calculation?id=$PLAN_ID"
```

## Calculation model

Read the [calculation guide](documentation/calculation_2026_03.md) for formulas, accepted Finnish property names and a worked example. The [2025](documentation/calculation_2025.md) and [2024](documentation/calculation_2024.md) pages describe earlier versions.

A report shows **stocks** in tCO₂ and tCO₂/ha. Compare `planned` (Kaava) with `nochange` (Ilman kaavaa) for the same year. Both start at the same stock in the calculation year. The next points are the remaining five-year milestones from 2030 to 2080.

- **Forest management** applies to both series. Choose managed forest (`1`, default), no logging (`2`) or recreational forest (`3`). Only the managed model can infer a 2021 harvest. It then uses absolute regrowth stocks from that year. The inventory has no observed harvest date.
- **Soil** starts with every valid 2023 raster cell. Only matched forest changes relative to this baseline. An undisturbed field with no forest segments keeps its stock. Compare `soil_valid_area_ha` with `area / 10000` to distinguish measured zero from missing or partial observations.
- **Construction** removes both stocks on the built share from the first future point. The existing share follows its no-plan projection. New vegetation retains its share of 2023 soil after the specified loss and adds annual uptake.

### Feature inputs

Upload polygons or multipolygons already in EPSG:4326. Include `zoning_code` for every feature. Supply all four [land-use shares](documentation/calculation_2026_03.md#inputs) as percentages adding to 100, or omit all four for 100% existing cover. The optional `soil_change_new_vegetation_pct` defaults to zero. The service calculates areas in EPSG:3067.

### Data inputs

The active [GIS sources](documentation/calculation_2026_03.md#how-much-land-contributes) are the 2021 forest segment inventory (`luke_mvmisegmentit_id_kokomaa` and `luke_mvmisegmentit_muuttujat_kokomaa`), the 2023 soil raster (`hiilikartta_maaperanhiili_2023_tcha`) and the region table (`maakunta`).

Runtime data files (loaded from `/app/data` by `app/utils/data_loader.py` and warmed into curve caches on API + worker startup). In production, `/app/data` is the private `${DATA_PATH}` bind mount configured in Dokploy:

- `data/Hiilikartta_Veg_20260415.csv`
- `data/Hiilikartta_Soil_20260415.csv`
- `data/Hiilikartta_Kasvillisuuden_ja_maaperan_hiilensidonta_kayttotarkoitusluokittain_20260420.csv`

### Operational behavior (GIS throttling)

GIS operations are intentionally throttled to protect the GIS DB:

- local (per-process) semaphore: `GIS_LOCAL_MAX_CONCURRENT`
- distributed (cross-process) semaphore via Redis: `GIS_DISTRIBUTED_MAX_CONCURRENT`, `GIS_SLOT_TTL`
- Postgres `statement_timeout`: `GIS_STATEMENT_TIMEOUT_SECONDS`

Each feature needs a region lookup and a raster query. If either concurrency limit is one, the worker completes the region lookup before starting the raster query. When both limits allow at least two operations, the queries run in parallel.

When the GIS DB is at capacity, jobs are re-enqueued later (`GisRetryLaterError`). If a single feature times out, the worker skips that feature and continues.

Above 5 ha, biomass uses whole cells with centers inside the polygon or on its boundary. Soil always uses exact overlap area. When editing raw SQL in `app/db/gis.py`, prefer `CAST(:param AS type)` over `:param::type` so SQLAlchemy + `asyncpg` bind parameters correctly in worker queries.

The soil and segment rasters must share the same 16 m grid, with non-overlapping tiles within each layer. Tile edges can differ between layers. Keep the raster bounding-box predicates (`ST_ConvexHull(r.rast) && g.geom`) for GiST index use.

Each calculation logs one timing summary for the combined region and raster queries, segment variables, curve preparation, segment loop and final assembly.

## Running locally (Docker Compose)

### Prerequisites

- Docker Engine / Docker Desktop + Compose v2 (`docker compose`)
- Access to a PostGIS **GIS DB** with the required datasets
- The three private [model files](#data-inputs) in the checkout's `data/` directory. The API and worker validate these files on startup.

One-time: create the external Docker network used by `docker-compose.dev.yml`:

```bash
docker network create climate-map-network
```

### Configure env

Create your local env file:

```bash
cp .env.template .env
```

At minimum you must set the GIS connection values:

- `GIS_PG_USER`, `GIS_PG_PASSWORD`, `GIS_PG_DB`, `GIS_PG_HOST`, `GIS_PG_PORT`

Optional tuning:

- `SAQ_WORKERS_COUNT` (worker process count; dev default is 3)

Safety rails:

- Dev containers refuse to start unless `STATE_PG_DB` contains `dev`.
- Tests refuse to run unless `STATE_PG_TEST_DB` contains `test` (tests run Alembic downgrade/upgrade against the test DB).

For authenticated endpoints, also set:

- `ZITADEL_DOMAIN`, `ZITADEL_CLIENT_ID`, `ZITADEL_CLIENT_SECRET`

### Start services

```bash
docker compose up --build
```

Default URLs (from `.env.template`):

- API: `http://localhost:${APP_PORT}` (docs at `/docs`)
- Jupyter: `http://localhost:${NOTEBOOK_PORT}` (token: `NOTEBOOK_TOKEN`)
- SAQ Web UI: `http://localhost:${SAQ_WEB_PORT}`

### State DB migrations (Alembic)

The state DB schema is managed via Alembic (`alembic/`). Migrations will attempt to create the required `pgcrypto` extension (for `gen_random_uuid()`). If your DB role cannot create extensions, enable it once manually:

```bash
docker compose exec state-db-dev sh -lc \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "CREATE EXTENSION IF NOT EXISTS \"pgcrypto\";"'
```

Then run migrations:

```bash
docker compose exec app-dev poetry run alembic upgrade head
```

## Production-ish Compose

`docker-compose.prod.yml` runs the API + worker + Redis and is designed to be attached to an existing reverse-proxy network (`proxy-net`) with Traefik.

To support running multiple stacks on the same Docker host (e.g. `prod` + `test`) without Redis cross-talk, the worker + Redis live on an internal per-stack network (`app-net`), and only the API is attached to `proxy-net`.

The prod API and worker run from the built image, not from a bind-mounted repository checkout. Dokploy should rebuild the image on deploy (`pull_policy: build`, `build.no_cache: true`), while private CSV inputs are still supplied through `${DATA_PATH}:/app/data`.

By default, prod containers refuse to start if the state DB is not at the latest Alembic revision. To run migrations automatically on API startup, set `STATE_DB_MIGRATION_MODE=upgrade` (the worker is check-only and never runs migrations).

Key env vars:

- `DOMAIN` (Traefik host rule)
- `APP_PORT` (host port for the API container)
- `DATA_PATH` (private host directory mounted to `/app/data`; must contain the active Hiilikartta CSV inputs)
- `REDIS_DATA_PATH` (Redis persistence path for prod)
- `STATE_DB_MIGRATION_MODE` (`check` to refuse start; `upgrade` to run `alembic upgrade head` on API startup)

## Project structure

- `app/`: application code
  - `app/main.py`: FastAPI app + routes
  - `app/saq_worker.py`: SAQ queue + worker functions
  - `app/calculator/`: calculation implementation
  - `app/db/`: async DB engines, GIS queries, state DB access, throttling
  - `app/auth/`: Zitadel token introspection
- `alembic/`: Alembic migrations for the state DB
- `data/`: lookup tables + curve inputs used by the calculator
- `documentation/calculation_2026_03.md`: authoritative latest calculation spec
- `documentation/calculation_2025.md`: 2025 calculation snapshot
- `documentation/calculation_2024.md`: legacy calculation snapshot
- `docker-compose.*.yml`, `docker-entrypoint*.sh`: local/prod wiring
- `tests/`: integration/smoke tests
- `sql/`: reference SQL snippets (not the migration source of truth)

## Development conventions

- **Python**: 3.11 + Poetry (`pyproject.toml`)
- **Formatting**: `poetry run black .`
- **Types**: keep/extend existing type hints; avoid introducing untyped public APIs where practical
- **GIS DB safety**: use the throttled helpers in `app/db/gis.py` (don’t open raw GIS sessions without a good reason)
- **Logging**: module loggers in `app/utils/logger.py` use a single non-propagating `RichHandler`; keep propagation disabled to avoid duplicate lines under Gunicorn/SAQ/root logging

### Devcontainer

`.devcontainer/devcontainer.json` uses `docker-compose.dev.yml` and starts:
`app-dev`, `worker-dev`, `redis-dev`, `state-db-dev`, `state-db-test`.

It also configures common VS Code extensions for Python, Jupyter, Docker, and formatting.

## Tests

- [Calculator tests](tests/modules/calculator/) cover harvest timing, soil coverage, CSV rates, planned land use and aggregation.
- [GIS tests](tests/modules/db/test_gis.py) cover raster queries, including partially covered cells across a forest boundary.
- [API tests](tests/api/main_test.py) check the calculation lifecycle, outputs, retries and timeouts. The fixture calculations use 2026 as the reporting year. See [preparing test inputs](documentation/processing_gpkg_into_test_data.md).

Running tests requires:

- a running `state-db-test` (started by `docker-compose.dev.yml`), and
- a reachable GIS DB containing the required datasets (tests execute real GIS queries).

Run:

```bash
docker compose exec app-dev poetry run pytest
```

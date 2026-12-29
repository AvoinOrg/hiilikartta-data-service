# Agent Notes (hiilikartta-data-service)

This repository is a **FastAPI + background worker** service used by Hiilikartta / climate-map for carbon calculations on zoning-plan polygons.

If you change anything that affects **runtime behavior, configuration, APIs, database schema, or calculation logic**, update **both** `README.md` and `AGENTS.md` (and `documentation/calculation_2026_03.md` when the latest calculation changes).

## What the service does

- Accepts a zipped vector dataset (polygons) via `POST /calculation`
- Stores the uploaded plan, selected forestry scenario, and calculation state in a Postgres “state DB”
- Enqueues background jobs (SAQ on Redis) to compute results feature-by-feature
- Queries an external PostGIS “GIS DB” for rasters/segments/regions and combines those with curve/coefficient files under `data/`

## Runtime architecture (containers/services)

- **API**: FastAPI app (`app/main.py`)
- **Worker**: SAQ worker (`app/saq_worker.py`) running `calculate_piece`
- **Redis**: SAQ queue + distributed GIS semaphore
- **State DB**: Postgres for plans/results (schema via Alembic)
- **GIS DB**: external PostGIS with required datasets (not started by docker-compose)

Compose files:

- `docker-compose.dev.yml`: dev stack (requires external docker network `climate-map-network`)
- `docker-compose.prod.yml`: prod-ish stack (expects external `proxy-net` and Traefik labels; Redis/worker run on an internal per-stack network to avoid cross-talk)

## Quick start (dev)

1. One-time network:

```bash
docker network create climate-map-network
```

2. Configure env:

```bash
cp .env.template .env
```

You must set GIS connection values (`GIS_PG_*`). Without a working GIS DB, calculation endpoints will fail.

Safety rails:

- Dev containers refuse to start unless `STATE_PG_DB` contains `dev`.
- Tests refuse to run unless `STATE_PG_TEST_DB` contains `test`.

3. Start:

```bash
docker compose up --build
```

Default URLs:

- API: `http://localhost:${APP_PORT}` (docs at `/docs`)
- Jupyter: `http://localhost:${NOTEBOOK_PORT}` (token: `NOTEBOOK_TOKEN`)
- SAQ Web UI: `http://localhost:${SAQ_WEB_PORT}`

## Key commands (inside containers)

- Format: `docker compose exec app-dev poetry run black .`
- Tests: `docker compose exec app-dev poetry run pytest`
- Migrations: `docker compose exec app-dev poetry run alembic upgrade head`
- State DB pgcrypto (if migrations can't create it):

```bash
docker compose exec state-db-dev sh -lc \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "CREATE EXTENSION IF NOT EXISTS \"pgcrypto\";"'
```

## Configuration (env vars)

Authoritative list: `.env.template`. Highlights:

- **Ports (compose)**: `APP_PORT`, `NOTEBOOK_PORT`, `SAQ_WEB_PORT`
- **SAQ workers**: `SAQ_WORKERS_COUNT`
- **Redis**: `REDIS_HOST` (set by compose; Redis listens on `6379` inside the Docker network)
- **State DB**: `STATE_PG_*` (dev), `STATE_PG_TEST_*` (tests)
- **GIS DB**: `GIS_PG_*` (must point to a PostGIS DB with required datasets)
- **Auth (Zitadel)**: `ZITADEL_DOMAIN`, `ZITADEL_CLIENT_ID`, `ZITADEL_CLIENT_SECRET`
- **GIS throttling**: `GIS_LOCAL_MAX_CONCURRENT`, `GIS_DISTRIBUTED_MAX_CONCURRENT`, `GIS_SLOT_TTL`, `GIS_STATEMENT_TIMEOUT_SECONDS`
- **Private runtime data mount**: `DATA_PATH` (prod/Dokploy host directory mounted to `/app/data`)
- **Analytics (optional, prod)**: `UMAMI_ENABLED`, `UMAMI_HOST_URL`, `UMAMI_WEBSITE_ID`

## Data dependencies (don’t “simplify” away)

### GIS DB tables/rasters

Used by `app/db/gis.py` and described in `documentation/calculation_2026_03.md`:

- `hiilikartta_maaperanhiili_2023_tcha`
- `luke_mvmisegmentit_id_kokomaa`
- `luke_mvmisegmentit_muuttujat_kokomaa`
- `maakunta` (`geom`, `natcode`)

### Runtime files under `/app/data`

Loaded from `app/utils/data_loader.py` and warmed into curve caches on API + worker startup. In prod/Dokploy, `/app/data` is the private `${DATA_PATH}` bind mount; these CSVs are not committed public data.

- `data/Hiilikartta_Veg_20260415.csv`
- `data/Hiilikartta_Soil_20260415.csv`
- `data/Hiilikartta_Kasvillisuuden_ja_maaperan_hiilensidonta_kayttotarkoitusluokittain_20260420.csv`

## Gotchas / agent tips

- **Worker is required**: the API only enqueues jobs; without `worker-*` nothing completes.
- **Prod code comes from the image**: `docker-compose.prod.yml` intentionally does not bind-mount the repo over `/app`; Dokploy rebuilds the image, while `${DATA_PATH}` supplies private CSVs.
- **Responses are gzip**: read endpoints set `Content-Encoding: gzip`; use `curl --compressed` in examples.
- **Frontend responses include plan metadata**: `forestry_scenario` is returned at the response level and in finished-report metadata blocks.
- **Final curve tables are single files**: the selected scenario comes from the `Scen` column in `Hiilikartta_Veg_20260415.csv` / `Hiilikartta_Soil_20260415.csv`; current shipped data exposes scenarios `1..3`.
- **Biomass actual stock comes from segment data**: the latest calculation uses `luke_mvmisegmentit_muuttujat_kokomaa.Carbon` as the actual biomass stock source and for scenario-1 cut detection, not the vegetation raster.
- **Scenario 1 cut reset** applies only when both `InitAge = 0` rows are available and both cut thresholds pass. The 2021 inventory precedes the inferred cut. Use absolute biomass in tC/ha from the reset row at clamped `year - 2021`, including a zero residual at `year0`. Keep soil scaling anchored to the 2023 raster at `year2`.
- **Soil stock** starts with all valid 2023 raster cells in the polygon, including fields and unmatched segments. Add only the change from the 2023 anchor on matched forest. Report `soil_valid_area_ha` separately so valid zero and missing coverage remain distinguishable. Omit aggregate coverage when older features lack it.
- **Changed-land rates** can mix comma and dot decimals. Reject empty tables and implicit CSV indexes. Validate all four annual coefficients before caching. Keep the 44/12 conversion in the calculator.
- **Forecast years are capped at 2080**: the output years are `current_year` plus milestone years `2030..2080` that are strictly greater than `current_year`.
- **GIS is the bottleneck**: prefer the throttled helpers in `app/db/gis.py` (they apply local + Redis semaphores and `statement_timeout`).
- **Raster joins** rely on non-overlapping tiles on aligned 16 m grids. Keep the GiST predicates on both rasters. Join by region and cell location because tile edges can differ. The one-cell clip buffer prevents omitted boundary cells. Weight soil against the original polygon in both modes and simplify only biomass by center inclusion.
- **Simplified GIS SQL must use CAST binds**: when editing raw `text()` SQL for large-area/simplified queries, use `CAST(:param AS type)` instead of `:param::type` so SQLAlchemy + asyncpg bind correctly.
- **Timeouts aren’t fatal to the whole plan**: single-feature GIS timeouts are skipped and calculation continues.
- **GIS scheduling** must respect both fail-fast limits. Run the region and raster queries sequentially when either limit is one. When running in parallel, cancel and await the sibling on failure so the worker can retry with the original exception.
- **Calculation timings** group the region and raster work under `natcode_and_segment_fetch`. The other phases are `variables_fetch`, `curve_prep`, `segment_loop` and `final_assembly`. Keep a single aggregate summary per calculation.
- **Keep module loggers non-propagating**: `app/utils/logger.py` should attach one `RichHandler` and set `propagate = False`, otherwise API/worker logs get duplicated by root logging.
- **State DB schema is Alembic-managed**: update `app/db/models/*` + create migrations; don’t hand-edit `sql/state/create.sql` and expect it to be authoritative.
- **Prod startup enforces migrations**: by default, prod containers refuse to start if the state DB is not at Alembic head (`STATE_DB_MIGRATION_MODE=check`). Set `STATE_DB_MIGRATION_MODE=upgrade` for the API container to run `alembic upgrade head` on startup.

## Where to change things

- HTTP API / auth: `app/main.py`, `app/auth/validator.py`
- Worker behavior / retries: `app/saq_worker.py`, `app/db/errors.py`
- Calculation logic: `app/calculator/calculator.py` (keep `documentation/calculation_2026_03.md` in sync)
- GIS SQL: `app/db/gis.py` (be careful: performance + PostGIS semantics)
- State DB access/model: `app/db/plan.py`, `app/db/models/plan.py`, `alembic/`
- Devcontainer: `.devcontainer/devcontainer.json`

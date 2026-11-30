# API reference

The FastAPI application publishes OpenAPI at `/docs` and `/openapi.json`.
All product routes use the `/api/v1` prefix.

## Current routes

| Method | Route | Purpose |
|---|---|---|
| GET | `/health` | API and contract health |
| GET | `/readiness` | Readiness check, including configured metadata database connectivity |
| GET | `/regions` | Regions inferred from available dataset manifests |
| GET | `/datasets` | Dataset inventory from available manifests |
| GET | `/datasets/{dataset_id}` | Provenance and sample records |
| POST | `/datasets/import` | Bounded local CSV or Parquet profile import |
| GET | `/profiles/consumption` | Paginated load profile rows from canonical Parquet |
| GET | `/profiles/generation` | Paginated generation rows, optionally filtered by technology |
| POST | `/matching/evaluate` | Rust matching evaluation |
| POST | `/comparisons` | Renewable timing profile comparison |
| POST | `/impact/evaluate` | User-factor modeled impact comparison |
| POST | `/optimization/solve` | HiGHS allocation and cost frontier |
| POST | `/optimization/jobs` | Submit a bounded background optimization job |
| GET | `/optimization/jobs/{job_id}` | Read persisted job state and result |
| POST | `/optimization/jobs/{job_id}/cancel` | Cancel the active solver process |
| GET | `/optimization/jobs/{job_id}/solutions` | Retrieve the completed selected solution and frontier |
| GET | `/optimization/jobs/{job_id}/events` | Stream job state changes using server-sent events |
| GET / POST / PATCH / DELETE | `/portfolios` and `/portfolios/{portfolio_id}` | Create, list, edit, and delete saved procurement assumptions |
| POST | `/portfolios/{portfolio_id}/evaluate` | Run the saved assumptions through the optimization engine |
| GET / POST | `/scenarios` | List or save feasible local optimization scenarios |
| GET | `/scenarios/{scenario_id}` | Retrieve a saved local scenario |
| GET | `/experiments` | List implemented experiment templates |
| POST | `/experiments/{id}/run` | Execute and persist a reproducible experiment run |
| GET | `/experiment-runs` | Paginated, optionally filtered experiment run history |
| GET | `/experiment-runs/{run_id}` | Retrieve a persisted experiment run |
| POST | `/reports` | Generate a print-ready HTML report from a saved scenario |
| GET | `/reports` | Paginated report history |
| GET | `/reports/{report_id}` | Retrieve the report HTML |
| DELETE | `/reports/{report_id}` | Remove report metadata and its HTML artifact |

The current API is local single-workspace software. Scenario and experiment
records use PostgreSQL when `DATABASE_URL` is set and the Alembic migration has
been applied; otherwise they are stored as JSON files below ignored
`data/processed/` directories. Optimization execution uses an in-process bounded
thread pool; persisted metadata does not make the runner a distributed queue.
Pending work is reported as interrupted after an API process restart. The
application has no authentication or workspace isolation. Environmental profile
ingestion, scenario mutation, and scenario-specific time series routes remain
future work. `/regions` reflects manifests present in the workspace; it is not a
verified geographic registry and contains no map geometry. The web app also has
regional atlas, methodology, and local settings routes; `/matching` aliases the
overview matching explorer and `/portfolio` redirects to `/portfolios`.

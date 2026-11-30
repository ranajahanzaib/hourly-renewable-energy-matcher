# Operational metadata storage

The optional Compose service runs PostgreSQL on loopback and preserves its data
in a named Docker volume. Set a local password before starting it, then migrate:

```bash
export POSTGRES_PASSWORD='choose-a-local-password'
make docker-up
export DATABASE_URL='postgresql+psycopg://hourly:choose-a-local-password@127.0.0.1:5432/hourly'
make migrate
```

`make docker-down` stops the database container and keeps the named volume. The
PostgreSQL schema is managed by Alembic. The API normalizes `postgres://` and
`postgresql://` URLs to psycopg. The first revision creates metadata tables for datasets,
portfolios, saved scenarios, experiment runs, optimization jobs, and reports.
Analytical time series remain in Parquet rather than PostgreSQL.

When the API starts without `DATABASE_URL`, it remains in local demo mode and
stores saved scenarios and experiment runs as JSON under ignored
`data/processed/` directories. When a database URL is configured, those two
record types use PostgreSQL and require the migration to have been applied.
Dataset ingestion and inventory still use manifest files. Report metadata is
stored in PostgreSQL when enabled, while the generated HTML artifact remains a
local file. Portfolio records and optimization-job metadata also use PostgreSQL
when configured; their analytical time series and generated artifacts remain
local files.

The SQLAlchemy engine bounds its pool to five persistent connections and five
overflow connections and enables connection pre-ping. Authentication and tenant
isolation are not included; do not expose the API as a multi-user service.

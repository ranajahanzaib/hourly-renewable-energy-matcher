# Current architecture

```mermaid
flowchart LR
  UI[Next.js analysis workspaces] -->|HTTP JSON| API[FastAPI v1]
  API -->|versioned JSON stdin| CLI[Rust engine CLI]
  CLI --> CORE[Matching and greedy battery dispatch]
  CLI --> OPT[HiGHS procurement LP]
  API -->|DuckDB projected reads| DATA[Canonical Parquet profiles]
  OPSD[OPSD release] --> INGEST[Polars normalizer]
  UPLOAD[Local CSV or Parquet upload] --> INGEST
  INGEST --> DATA
  API -. synthetic profiles .-> SYN[Python illustrative generator]
  API --> JOBS[Bounded optimization worker pool]
  JOBS -->|SSE status and cancellation| UI
  API --> META{Metadata persistence}
  META -->|DATABASE_URL set| PG[PostgreSQL via SQLAlchemy]
  META -->|local mode| JSON[Ignored local JSON records]
  API --> REPORT[Print-ready HTML reports]
```

The overview defaults to a deterministic synthetic leap-year profile. `make ingest` downloads and normalizes the pinned OPSD release; users can also import bounded CSV or Parquet profiles through the data registry. DuckDB reads only the columns needed for matching and profile inspection. OPSD rows are regional grid aggregates; they are not individual project output or proof of procurement eligibility. The strategy comparison can rescale each profile to equal annual volume and reports that scale factor alongside the calculation. Cost and impact calculations use explicit user inputs and report their assumptions; they do not imply market pricing or certified emissions accounting.

The API invokes the Rust CLI per matching calculation. Feasible scenarios, portfolios, optimization jobs, six experiment templates, experiment history, and report history are persisted locally as JSON or in PostgreSQL when configured. Long optimization jobs run in a bounded in-process worker pool; SSE reports state transitions and cancellation terminates the solver process group. Interrupted jobs are marked failed on read after an API restart. Saved scenarios can generate print-ready HTML reports. The optimization lab runs a continuous HiGHS LP over normalized profile shares with hourly load and grid residuals; see [optimization methodology](./optimization-methodology.md). It does not model capacity investment, storage co-optimization, project constraints, transfers, or geographic eligibility. The application has no workspace authentication or distributed job queue. The battery implementation is a greedy renewable-only ex-post baseline; it is not an optimizer or operational forecast.

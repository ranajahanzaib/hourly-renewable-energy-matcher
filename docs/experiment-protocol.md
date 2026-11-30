# Reproducible matching experiments

The versioned API currently exposes six runnable experiment templates:

1. Annual, monthly, and hourly matching for one unchanged load and generation profile.
2. Solar versus onshore wind at identical annual generation volume.
3. Solar, onshore wind, and hybrid generation at identical annual volume.
4. Battery-capacity sensitivity using the renewable-only greedy ex-post dispatcher. Capacity is a fraction of annual complete-interval load; charge and discharge power assume a four-hour duration and both efficiencies are 90%.
5. Uniform demand-growth stress sensitivity that scales load while holding historical renewable generation fixed.
6. A train-year/test-year comparison for observed multi-year datasets. The renewable scale that equalizes complete-interval load and generation in the training year is frozen and applied unchanged in the test year.

`GET /api/v1/experiments` lists the templates. `POST /api/v1/experiments/{id}/run`
executes the calculations through the same Rust matching engine and strategy
comparison path used by the interactive pages. A completed run records its
configuration, method, UTC timestamp, Git commit when available, outputs, and
limitations. `GET /api/v1/experiment-runs/{run_id}` retrieves the persisted run;
`GET /api/v1/experiment-runs` returns a paginated run history. Runs are stored
locally under `data/processed/experiment_runs/` with atomic file replacement or
in PostgreSQL metadata when configured.

These runs are retrospective analyses of the selected dataset. They do not
estimate future performance. Experiment 06 requires both selected years in the
chosen observed dataset and does not claim weather-year forecasting. Cross-region
eligibility, environmental optimization, weather forecasts, randomized
uncertainty analysis, and dispatch-rule comparisons remain open.

# Procurement optimization model

The optimization workspace uses the Rust `hourly-optimization-engine` crate and the HiGHS LP solver. The model minimizes renewable procurement cost plus the cost of grid electricity serving residual hourly load.

## Variables and constraints

For one complete UTC calendar year, each selected generation profile `k` has `x[k]` contracted energy in MWh. For each complete interval `t`, `m[t]` is hourly matched renewable energy and `g[t]` is residual grid supply. Each cost is interpreted over that selected year. The interface excludes incomplete years at the dataset edges and exposes the year selector.

```text
minimize  Σk price[k] × x[k] + Σt grid_price × g[t]

subject to
  m[t] + g[t] = load[t]
  m[t] ≤ Σk profile_share[k,t] × x[k]
  0 ≤ m[t] ≤ load[t]
  0 ≤ g[t] ≤ load[t]
  Σt m[t] ≥ target × Σt load[t]             (optional matching target)
  Σk price[k] × x[k] ≤ budget                (optional procurement budget)
  0 ≤ x[k] ≤ 2 × complete_interval_load      (model bound)
  x[k] ≤ user_cap[k]                         (optional technology cap)
```

Each technology profile is normalized to sum to one over the common complete intervals. It expresses the timing of a contracted MWh, not capacity factor or installed capacity. The OPSD source is a regional generation aggregate, so the decisions are modeled energy allocations and cannot be interpreted as commitments from an individual asset or evidence of eligibility.

The UI solves the selected target and target levels from 0% through 100%. This epsilon-constraint sweep exposes cost versus hourly matching. Optional user-entered annual caps can tighten, but not raise, the global two-times-load model bound. A non-optimal solver status is returned without a decision vector or cost values. The response includes HiGHS status, elapsed solve time, complete interval count, factor inputs, and model assumptions. Long runs can be submitted as cancellable jobs; job updates are streamed over SSE.

## Scope limits

The current LP has continuous energy-volume variables. It does not include discrete projects, capacity investment, fixed contract fees, geographic transfer constraints, storage, losses, outages, curtailment revenue, multi-year terms, time-varying prices, or environmental factors. The user supplies all cost assumptions and must use consistent currency and energy units. This scenario is not a procurement quote or investment recommendation.

## Saved scenarios

An optimal solution can be saved through `POST /api/v1/scenarios` and listed or retrieved through the matching `GET` endpoints. Portfolios separately preserve editable costs, caps, source, year, and target assumptions and can be re-evaluated through `/api/v1/portfolios/{id}/evaluate`. Without `DATABASE_URL`, records are written atomically below `data/processed/`; when PostgreSQL is configured, they use the metadata tables. This is local single-workspace persistence.

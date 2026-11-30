# Scope and limitations

## Data

- The OPSD integration uses the historical `2020-10-06` package and regional aggregates. It does not provide facility-level output or a live feed.
- The optional ENTSO-E adapter requires an API token and caller-supplied area EIC. The adapter does not validate the relationship between the region label and EIC. It omits cross-border flows, installed capacity, day-ahead prices, and subhourly responses.
- User imports accept UTC one-hour energy in MWh. Power units, subhourly intervals, resampling, and geographic identifiers beyond user-entered region IDs are not supported.
- Imported data provenance and reuse statements are supplied by the user and are not independently verified. Source terms may restrict redistribution.

## Analysis

- Demonstration profiles are deterministic synthetic data. OPSD regional aggregates are profile proxies, not individual project output or evidence of procurement eligibility.
- The matching calculation excludes intervals with missing input values. It does not interpolate gaps, convert power to energy, enforce source quality flags, or validate complete temporal coverage.
- The procurement optimizer is a continuous energy-volume LP. It does not model discrete projects, capacity investment, contract dates, storage co-optimization, geographic transfer, project availability, or time-varying prices.
- Cost and impact calculations depend on user-supplied assumptions. They are not market quotations, complete utility bills, certified sustainability claims, or marginal avoided-emissions estimates.
- Battery dispatch is a greedy renewable-only ex-post baseline, not an optimizer or real-time controller. The current API and interface do not expose the Rust battery configuration.
- Research experiments are retrospective analyses of selected data. They do not estimate future performance or provide weather forecasting or randomized uncertainty analysis.
- The regional atlas reports manifest region identifiers and profile metrics. It does not include verified boundary geometry, project locations, or interconnection data.

## Operations

- The application is designed for a local, single-workspace deployment. It has no authentication, tenant isolation, or account management and should not be exposed as a public multi-user service without additional controls.
- Optimization jobs use a bounded in-process worker pool rather than a distributed queue. Pending work is marked interrupted after an API process restart.
- PostgreSQL stores operational metadata when configured; analytical time series remain in Parquet files. The local JSON fallback and uploaded files are not shared across users.
- Reports are self-contained HTML that can be printed to PDF in a browser; the server does not generate PDF files.
- CI runs automated code checks and builds. Browser-based end-to-end and accessibility checks are not currently included.

No live market price, certified procurement claim, current observation, or future performance claim should be inferred from demonstration or historical data.

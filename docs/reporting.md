# Print-ready scenario reports

`POST /api/v1/reports` accepts a saved `scenario_id` and creates a self-contained
HTML report. The report includes dataset provenance labels, scenario inputs,
modeled cost, matching coverage, contract allocation, grid residual, assumptions,
and a print button. It can be printed or saved to PDF in the browser. The
application does not produce a server-side PDF artifact. `GET /api/v1/reports`
provides paginated report history; `DELETE /api/v1/reports/{report_id}` removes
its metadata and HTML file.

Text originating from scenario and source metadata is HTML-escaped before it is
written. Report HTML is stored below `data/processed/reports/`; report metadata
uses PostgreSQL when configured; local mode writes an atomic JSON sidecar next to
the HTML artifact. Reports are scenario analyses and do not constitute market
quotes, procurement commitments, certified sustainability claims, or
investment advice.

# Historical source integration

## Open Power System Data time series

The importer targets the immutable OPSD `2020-10-06` package release rather than its moving `latest` URL. The [release page](https://data.open-power-system.org/time_series/2020-10-06/) describes hourly load, wind, solar, and price data aggregated by country, control area, and bidding zone, covering 32 European countries and primary TSO/exchange observations from 2015 through 2020. The 60-minute single-index CSV is approximately 124 MiB. The DE_LU normalized extract spans 2014-12-31 23:00 UTC through 2020-09-30 23:00 UTC. It is historical and is not a live or continuously updated feed.

Run `make ingest` to download that pinned CSV and normalize the `DE_LU` region to `data/processed/opsd/`. For an already-downloaded copy, run:

```bash
uv run python -m python.ingestion.opsd \
  --input data/raw/opsd/time_series_60min_singleindex.csv \
  --region DE_LU
```

The importer selects actual load and actual solar/onshore/offshore generation fields when present. OPSD documents these fields in MW and timestamps in UTC; hourly mean power is converted to MWh with `MW × 1 hour`. Null observations remain null, negative values receive review flags, and duplicate or missing intervals are not silently repaired. The adapter outputs canonical long-form Parquet and a sidecar JSON manifest with source version, region, coverage, retrieval timestamp, missing percentage, processing notes, and source-file SHA-256.

Day-ahead prices are intentionally not normalized in this release adapter: OPSD's field documentation labels them in EUR but does not state a denominator in the field description. The application therefore does not silently assume EUR/MWh. Add them only with an explicit verified unit contract.

The OPSD package aggregates third-party datasets. Rights can vary by underlying source, and the source CSV is not included in this repository. Review the [OPSD release documentation](https://data.open-power-system.org/time_series/2020-10-06/README.md) and the upstream terms associated with each field before redistributing imported files. Cite the package as `Open Power System Data. 2020. Data Package Time series. Version 2020-10-06. DOI: 10.25832/time_series/2020-10-06`.

The API can read the normalized Parquet manifest after ingestion. The overview evaluates the selected region's aggregate renewable generation against load, while the strategy workspace can compare available technologies and normalize them to equal annual volume. A regional aggregate is a profile proxy; it is not output from a single facility, a contract allocation, or evidence of geographic eligibility. The battery workspace uses the selected series as scenario-eligible supply and does not establish contractual eligibility.

## ENTSO-E Transparency Platform API

An opt-in adapter is available through `python -m python.ingestion.entsoe` or
`make entsoe`. Set `ENTSOE_API_TOKEN` in the shell, then pass the calendar year,
workspace region label, and the area's EIC code:

```bash
export ENTSOE_API_TOKEN='your-token'
make entsoe ENTSOE_YEAR=2024 ENTSOE_REGION_ID=DE_LU ENTSOE_DOMAIN_EIC=10Y1001A1001A83F
```

The adapter requests Actual Total Load (`A65`, realised `A16`, business type
`A04`) and Actual Generation per Type (`A75`, realised `A16`) one UTC month at
a time. It identifies solar, offshore wind, and onshore wind from response
PSR type codes `B16`, `B18`, and `B19`. It accepts hourly `PT60M` observations,
normalizes `MAW` power to one-hour MWh, retains `MWH`, and fills the calendar
with explicit nulls where the source has no value. The official [ENTSO-E data
extraction guide](https://transparency.entsoe.eu/content/static_content/download?path=%2FStatic+content%2Fweb+api%2FIG-for-TP-data-extraction-process.pdf)
defines the `A65`/`A04` load query, generation query fields, EIC area identifiers,
negative acknowledgements, and time-window limits. The [ENTSO-E STA code
list](https://www.entsoe.eu/Documents/EDI/Library/cim_based/STA_ImplementationGuide_V2.2.pdf)
defines the production type identifiers.

The adapter does not ship or log a token. It does not maintain an EIC-to-region
registry, so the caller-supplied label and EIC are not independently verified.
Live retrieval requires an API token and a known published area. The automated
tests use mocked responses rather than the live service. The adapter omits cross-border flows, installed capacity,
day-ahead prices, and subhourly responses. Each retrieved file has a manifest
with retrieval time, request-response digest, coverage, and explicit data gaps.

## Synthetic demonstration profiles

Run `make demo` to generate a full leap year of explicitly synthetic load, solar, and wind data, write a Parquet dataset and provenance manifest, and calculate annual, monthly, and hourly matching outputs through the Rust engine. Generated files live under `data/demo/generated/` and are ignored by Git. The deterministic formulas are for software exploration and are not observations, forecasts, or empirical findings.

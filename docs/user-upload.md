# User supplied energy profiles

The local API accepts CSV and Parquet uploads at `POST /api/v1/datasets/import`.
The body is streamed to a generated directory under `data/processed/user_uploads/`;
the submitted filename is used only to select the file format and is never a path.
The maximum body size is 50 MiB and the maximum row count is one million.
Parquet row counts and row-group counts are checked from footer metadata before
the file is materialized; files may contain at most 4,096 row groups.

Each import requires a source name, release/version, region ID, observation
classification (`observed`, `estimated`, `modeled`, or `synthetic`), and a license
or reuse note. A source URL is optional. These statements are recorded verbatim
as user-supplied provenance and are not independently verified. The original
file checksum is recorded in the manifest. Uploaded data remains local to this
workspace; this application does not currently provide accounts or multi-user
workspace isolation.

## Accepted profiles

CSV wide profiles require `timestamp_utc`, `consumption_mwh`, and at least one
`<technology>_generation_mwh` column, for example `solar_generation_mwh`.
Timestamps must include `Z` or a zero UTC offset. Every row represents one hour;
energy columns contain MWh for that hour. Blank cells are preserved as missing.
CSV timestamps must be unique.

Canonical Parquet (or long-form CSV) includes `timestamp_utc`,
`interval_duration_hours`, `region_id`, `asset_id`, `technology`, `metric`,
`value`, `unit`, `source_id`, `quality_flag`, and `observation_type`. Metrics
are `consumption` or `generation`, units are `MWh`, and durations must be one
hour. Region values must match the import metadata. Missing source values remain
null; no interpolation or zero filling is performed. Power values, sub-hourly
profiles, and timezone-naive timestamps are rejected instead of converted.

After import, the dataset appears in the local provenance registry and is
available to analysis routes that consume observed datasets. Review its source
classification and known limitations before using results externally.

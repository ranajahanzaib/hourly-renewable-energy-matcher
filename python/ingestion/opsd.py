from __future__ import annotations

import argparse
import csv
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import polars as pl

from python.ingestion.contracts import DatasetManifest

OPSD_VERSION = "2020-10-06"
OPSD_SOURCE_URL = f"https://data.open-power-system-data.org/time_series/{OPSD_VERSION}/time_series_60min_singleindex.csv"
OPSD_PAGE_URL = f"https://data.open-power-system-data.org/time_series/{OPSD_VERSION}/"
SOURCE_ID = f"opsd.time_series.{OPSD_VERSION}"

# OPSD publishes actual values in MW in this release. Convert hourly mean power
# to interval energy with P[MW] * 1 h. Leave any price series out until its
# currency denominator is explicitly represented in source metadata.
TECHNOLOGY_FIELDS = {
    "load_actual_entsoe_transparency": ("grid", "consumption", "MWh", "consumption"),
    "solar_generation_actual": ("solar", "generation", "MWh", "generation"),
    "wind_onshore_generation_actual": ("wind_onshore", "generation", "MWh", "generation"),
    "wind_offshore_generation_actual": ("wind_offshore", "generation", "MWh", "generation"),
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_opsd(destination: Path) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_suffix(destination.suffix + ".part")
    timeout = httpx.Timeout(connect=20.0, read=120.0, write=30.0, pool=20.0)
    try:
        with httpx.stream(
            "GET", OPSD_SOURCE_URL, follow_redirects=True, timeout=timeout
        ) as response:
            response.raise_for_status()
            with partial.open("wb") as output:
                for chunk in response.iter_bytes():
                    output.write(chunk)
        partial.replace(destination)
    except Exception:
        partial.unlink(missing_ok=True)
        raise
    return destination


def _column_map(columns: list[str], region: str) -> dict[str, tuple[str, str, str, str]]:
    found = {}
    for source_name in columns:
        prefix = f"{region}_"
        if not source_name.startswith(prefix):
            continue
        variable = source_name[len(prefix) :]
        if variable in TECHNOLOGY_FIELDS:
            found[source_name] = TECHNOLOGY_FIELDS[variable]
    if not any(metric == "consumption" for _, metric, _, _ in found.values()):
        raise ValueError(
            f"OPSD release {OPSD_VERSION} has no actual load column for region {region!r}"
        )
    if not any(metric == "generation" for _, metric, _, _ in found.values()):
        raise ValueError(
            f"OPSD release {OPSD_VERSION} has no actual renewable generation columns for region {region!r}"
        )
    return found


def normalize_opsd_csv(
    source_path: Path, output_dir: Path, region: str = "DE_LU"
) -> DatasetManifest:
    """Normalize one OPSD single-index CSV region into canonical Parquet + manifest."""
    if not source_path.is_file():
        raise FileNotFoundError(source_path)
    with source_path.open("r", encoding="utf-8-sig", newline="") as stream:
        columns = next(csv.reader(stream))
    if "utc_timestamp" not in columns:
        raise ValueError(
            "OPSD input is missing utc_timestamp; expected the pinned singleindex format"
        )
    field_map = _column_map(columns, region)

    selected = ["utc_timestamp", *field_map]
    overrides = {field: pl.Float64 for field in field_map}
    frame = (
        pl.scan_csv(
            source_path,
            schema_overrides=overrides,
            null_values=["", "NA", "NaN"],
            infer_schema_length=1000,
            low_memory=True,
        )
        .select(selected)
        .with_columns(
            pl.col("utc_timestamp")
            .cast(pl.String)
            .str.to_datetime("%Y-%m-%dT%H%M%SZ", time_zone="UTC", strict=False)
            .alias("timestamp_utc")
        )
    )

    long_frames = []
    for source_column, (technology, metric, unit, class_name) in field_map.items():
        value = pl.col(source_column)
        # This OPSD file is the 60-minute package, so MW denotes MWh per interval
        # after multiplying by its one-hour interval duration.
        energy = value * 1.0 if unit == "MWh" else value
        quality = (
            pl.when(value.is_null())
            .then(pl.lit("missing_source_value"))
            .when((class_name == "generation") & (value < 0))
            .then(pl.lit("negative_generation_review"))
            .when((class_name == "consumption") & (value < 0))
            .then(pl.lit("negative_consumption_review"))
            .otherwise(pl.lit("source_reported"))
        )
        long_frames.append(
            frame.select(
                pl.col("timestamp_utc"),
                pl.lit(1.0).alias("interval_duration_hours"),
                pl.lit(region).alias("region_id"),
                pl.lit(f"{region}:{technology}:{metric}").alias("asset_id"),
                pl.lit(technology).alias("technology"),
                pl.lit(metric).alias("metric"),
                energy.alias("value"),
                pl.lit(unit).alias("unit"),
                pl.lit(SOURCE_ID).alias("source_id"),
                quality.alias("quality_flag"),
                pl.lit("observed").alias("observation_type"),
            )
        )
    normalized = (
        pl.concat(long_frames, how="vertical_relaxed")
        .sort(["timestamp_utc", "metric", "technology"])
        .collect()
    )
    if normalized.get_column("timestamp_utc").null_count():
        raise ValueError(
            "OPSD input contains timestamps that do not match its documented UTC format"
        )

    output_dir.mkdir(parents=True, exist_ok=True)
    parquet_path = output_dir / f"opsd_{region}_{OPSD_VERSION}.parquet"
    normalized.write_parquet(parquet_path, compression="zstd", statistics=True)
    values = normalized.get_column("value")
    missing_pct = 100.0 * values.null_count() / max(normalized.height, 1)
    start = normalized.get_column("timestamp_utc").min()
    end = normalized.get_column("timestamp_utc").max()
    manifest = DatasetManifest(
        dataset_id=f"{SOURCE_ID}.{region}",
        source_name="Open Power System Data — Time series",
        source_url=OPSD_PAGE_URL,
        source_version=OPSD_VERSION,
        source_license=(
            "Source-specific terms may apply; this package aggregates third-party series. "
            "Review the OPSD release documentation and each upstream source before redistribution."
        ),
        retrieved_at_utc=datetime.now(UTC),
        region_id=region,
        temporal_coverage_start_utc=start,
        temporal_coverage_end_utc=end,
        original_resolution_minutes=60,
        processing_method=(
            "Selected one region from the OPSD 60-minute singleindex CSV; interpreted UTC timestamps; "
            "converted hourly mean power in MW to MWh with MW × 1 h; unpivoted actual load and actual "
            "solar/onshore/offshore wind fields; preserved nulls; flagged negative generation for review. "
            "Day-ahead prices are omitted because the source README labels them EUR without a per-MWh denominator."
        ),
        sha256=sha256_file(source_path),
        record_count=normalized.height,
        missing_value_percentage=missing_pct,
        observation_type="observed",
        known_limitations=[
            "This version was updated in 2020 and its time series end around mid-2020; it is not a current feed.",
            "OPSD aggregates series from multiple upstream sources; check source-specific reuse terms before redistribution.",
            "The normalized rows are regional aggregate grid series, not output from a specific renewable facility.",
            "Missing observations are preserved and no interpolation or zero-filling is performed.",
            "OPSD 60-minute data represent source intervals; sub-hourly details are not reconstructed.",
        ],
    )
    (output_dir / f"opsd_{region}_{OPSD_VERSION}.manifest.json").write_text(
        manifest.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Import pinned OPSD historical time series to canonical Parquet"
    )
    parser.add_argument(
        "--input", type=Path, help="Path to the downloaded OPSD 60-minute singleindex CSV"
    )
    parser.add_argument(
        "--download",
        action="store_true",
        help="Download the fixed 2020-10-06 release (about 124 MB)",
    )
    parser.add_argument("--region", default="DE_LU", help="OPSD region prefix such as DE_LU or NL")
    parser.add_argument("--output-dir", type=Path, default=Path("data/processed/opsd"))
    args = parser.parse_args()
    if args.download == bool(args.input):
        parser.error("provide exactly one of --input PATH or --download")
    source = (
        args.input
        if args.input
        else download_opsd(Path("data/raw/opsd/time_series_60min_singleindex.csv"))
    )
    manifest = normalize_opsd_csv(source, args.output_dir, args.region)
    print(json.dumps(manifest.model_dump(mode="json"), indent=2))


if __name__ == "__main__":
    main()

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq

from python.ingestion.contracts import DatasetManifest

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_UPLOAD_ROWS = 1_000_000
CANONICAL_COLUMNS = {
    "timestamp_utc",
    "interval_duration_hours",
    "region_id",
    "asset_id",
    "technology",
    "metric",
    "value",
    "unit",
    "source_id",
    "quality_flag",
    "observation_type",
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_source(path: Path) -> pl.DataFrame:
    if path.suffix.lower() == ".csv":
        return pl.read_csv(
            path,
            null_values=["", "NA", "NaN", "null"],
            infer_schema_length=10_000,
            try_parse_dates=False,
        )
    if path.suffix.lower() == ".parquet":
        try:
            metadata = pq.ParquetFile(path).metadata
        except (pa.ArrowException, OSError) as exc:
            raise ValueError("The Parquet file footer could not be read.") from exc
        if metadata.num_rows > MAX_UPLOAD_ROWS:
            raise ValueError(f"A maximum of {MAX_UPLOAD_ROWS:,} source rows is allowed.")
        if metadata.num_row_groups > 4096:
            raise ValueError("Parquet uploads may contain at most 4,096 row groups.")
        return pl.read_parquet(path)
    raise ValueError("Choose a CSV or Parquet file.")


def _utc_datetimes(frame: pl.DataFrame) -> pl.Series:
    if "timestamp_utc" not in frame.columns:
        raise ValueError("The profile must include a timestamp_utc column.")
    values = frame.get_column("timestamp_utc").cast(pl.String).to_list()
    normalized = []
    for index, value in enumerate(values, 1):
        if value is None:
            raise ValueError(f"timestamp_utc is missing at source row {index}.")
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"Invalid ISO-8601 timestamp at source row {index}.") from exc
        if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
            raise ValueError(
                f"timestamp_utc must include a UTC offset (Z or +00:00); source row {index} does not."
            )
        normalized.append(parsed.astimezone(UTC))
    return pl.Series("timestamp_utc", normalized, dtype=pl.Datetime("us", "UTC"))


def _hourly_duration(frame: pl.DataFrame) -> pl.Series:
    if "interval_duration_hours" in frame.columns:
        duration = frame.get_column("interval_duration_hours").cast(pl.Float64, strict=False)
    else:
        duration = pl.Series("interval_duration_hours", [1.0] * frame.height)
    if duration.null_count() or not duration.is_finite().all() or not duration.eq(1.0).all():
        raise ValueError(
            "Uploads currently require one-hour MWh intervals; sub-hourly data must be normalized first."
        )
    return duration.rename("interval_duration_hours")


def _canonical_frame(
    source: pl.DataFrame,
    *,
    dataset_id: str,
    region_id: str,
    observation_type: str,
) -> tuple[pl.DataFrame, str]:
    missing_columns = CANONICAL_COLUMNS - set(source.columns)
    if missing_columns:
        raise ValueError(
            "Canonical Parquet/long-form input is missing columns: "
            + ", ".join(sorted(missing_columns))
        )
    if source.height > MAX_UPLOAD_ROWS:
        raise ValueError(f"A maximum of {MAX_UPLOAD_ROWS:,} source rows is allowed.")
    regions = source.get_column("region_id").drop_nulls().unique().to_list()
    if not regions or set(regions) != {region_id}:
        raise ValueError("Every row region_id must match the region supplied with the upload.")
    metrics = set(source.get_column("metric").drop_nulls().unique().to_list())
    if not metrics or not metrics <= {"consumption", "generation"}:
        raise ValueError("metric must contain consumption and/or generation rows only.")
    units = set(source.get_column("unit").drop_nulls().unique().to_list())
    if units != {"MWh"}:
        raise ValueError("Canonical uploaded energy values must use MWh units.")
    duration = _hourly_duration(source)
    timestamps = _utc_datetimes(source)
    if source.get_column("technology").null_count() or source.get_column("asset_id").null_count():
        raise ValueError("technology and asset_id must be populated on every canonical row.")
    raw_values = source.get_column("value")
    values = raw_values.cast(pl.Float64, strict=False)
    if raw_values.is_not_null().sum() != values.is_not_null().sum():
        raise ValueError("Non-empty canonical value cells must contain numbers.")
    if values.drop_nulls().is_empty():
        raise ValueError("At least one numeric energy value is required.")
    if not values.drop_nulls().is_finite().all():
        raise ValueError("Energy values must be finite numbers or null.")
    quality = (
        source.get_column("quality_flag").cast(pl.String, strict=False).fill_null("user_uploaded")
    )
    result = pl.DataFrame(
        {
            "timestamp_utc": timestamps,
            "interval_duration_hours": duration,
            "region_id": pl.Series([region_id] * source.height),
            "asset_id": source.get_column("asset_id").cast(pl.String),
            "technology": source.get_column("technology").cast(pl.String),
            "metric": source.get_column("metric").cast(pl.String),
            "value": values,
            "unit": pl.Series(["MWh"] * source.height),
            "source_id": pl.Series([dataset_id] * source.height),
            "quality_flag": quality,
            "observation_type": pl.Series([observation_type] * source.height),
        }
    )
    return result.sort(
        ["timestamp_utc", "metric", "technology", "asset_id"]
    ), "canonical long-form rows"


def _wide_frame(
    source: pl.DataFrame,
    *,
    dataset_id: str,
    region_id: str,
    observation_type: str,
) -> tuple[pl.DataFrame, str]:
    if "consumption_mwh" not in source.columns:
        raise ValueError("Wide hourly CSVs must include a consumption_mwh column.")
    generation_columns = sorted(
        column for column in source.columns if column.endswith("_generation_mwh")
    )
    if not generation_columns:
        raise ValueError("Wide hourly CSVs must include at least one *_generation_mwh column.")
    if source.height > MAX_UPLOAD_ROWS:
        raise ValueError(f"A maximum of {MAX_UPLOAD_ROWS:,} source rows is allowed.")
    timestamps = _utc_datetimes(source)
    duration = _hourly_duration(source)
    duplicate_times = timestamps.is_duplicated().any()
    if duplicate_times:
        raise ValueError(
            "Wide hourly CSV timestamps must be unique; combine same-hour assets before upload."
        )
    columns = [("consumption_mwh", "grid", "consumption")]
    columns.extend(
        (column, re.sub(r"_generation_mwh$", "", column), "generation")
        for column in generation_columns
    )
    frames = []
    for column, technology, metric in columns:
        if not technology or technology == "grid" and metric == "generation":
            raise ValueError(f"Invalid generation profile column {column!r}.")
        raw_value = source.get_column(column)
        value = raw_value.cast(pl.Float64, strict=False)
        if raw_value.is_not_null().sum() != value.is_not_null().sum():
            raise ValueError(f"{column} contains a non-numeric non-empty cell.")
        if not value.drop_nulls().is_finite().all():
            raise ValueError(f"{column} must contain finite numeric values or blank cells.")
        quality = pl.Series(
            "quality_flag",
            [
                "missing_source_value" if item is None else "user_uploaded"
                for item in value.to_list()
            ],
        )
        frames.append(
            pl.DataFrame(
                {
                    "timestamp_utc": timestamps,
                    "interval_duration_hours": duration,
                    "region_id": pl.Series([region_id] * source.height),
                    "asset_id": pl.Series([f"user:{technology}:{metric}"] * source.height),
                    "technology": pl.Series([technology] * source.height),
                    "metric": pl.Series([metric] * source.height),
                    "value": value,
                    "unit": pl.Series(["MWh"] * source.height),
                    "source_id": pl.Series([dataset_id] * source.height),
                    "quality_flag": quality,
                    "observation_type": pl.Series([observation_type] * source.height),
                }
            )
        )
    result = pl.concat(frames, how="vertical_relaxed").sort(
        ["timestamp_utc", "metric", "technology", "asset_id"]
    )
    if result.get_column("value").drop_nulls().is_empty():
        raise ValueError("At least one numeric energy value is required.")
    return result, "wide hourly CSV converted to canonical long-form MWh rows"


def normalize_user_upload(
    source_path: Path,
    output_dir: Path,
    *,
    dataset_id: str,
    source_name: str,
    source_url: str,
    source_version: str,
    source_license: str,
    region_id: str,
    observation_type: str,
) -> DatasetManifest:
    """Normalize one local CSV or Parquet energy profile and write its provenance manifest."""
    frame = _read_source(source_path)
    if not frame.height or frame.width < 2:
        raise ValueError("The upload contains no usable profile rows.")
    if frame.height > MAX_UPLOAD_ROWS:
        raise ValueError(f"A maximum of {MAX_UPLOAD_ROWS:,} source rows is allowed.")
    if CANONICAL_COLUMNS <= set(frame.columns):
        normalized, source_shape = _canonical_frame(
            frame,
            dataset_id=dataset_id,
            region_id=region_id,
            observation_type=observation_type,
        )
    else:
        normalized, source_shape = _wide_frame(
            frame,
            dataset_id=dataset_id,
            region_id=region_id,
            observation_type=observation_type,
        )
    output_dir.mkdir(parents=True, exist_ok=True)
    parquet_path = output_dir / f"{dataset_id}.parquet"
    normalized.write_parquet(parquet_path, compression="zstd", statistics=True)
    values = normalized.get_column("value")
    start = normalized.get_column("timestamp_utc").min()
    end = normalized.get_column("timestamp_utc").max()
    manifest = DatasetManifest(
        dataset_id=dataset_id,
        source_name=source_name,
        source_url=source_url or "user-upload://local-workspace",
        source_version=source_version,
        source_license=source_license,
        retrieved_at_utc=datetime.now(UTC),
        region_id=region_id,
        temporal_coverage_start_utc=start,
        temporal_coverage_end_utc=end,
        original_resolution_minutes=60,
        processing_method=(
            f"Imported user-supplied {source_path.suffix.lower()} ({source_shape}); "
            "required UTC timestamps, one-hour interval duration, and MWh energy values; "
            "preserved null readings and did not fill gaps; stored canonical long-form Parquet."
        ),
        sha256=sha256_file(source_path),
        record_count=normalized.height,
        missing_value_percentage=100.0 * values.null_count() / max(normalized.height, 1),
        observation_type=observation_type,  # type: ignore[arg-type]
        known_limitations=[
            "Source identity, reuse rights, measurement quality, and observation classification are user-supplied and not independently verified.",
            "This importer accepts one-hour interval energy in MWh; it does not resample sub-hourly or convert power profiles.",
            "This dataset is stored only in the local workspace and is not shared with other users.",
            "Missing intervals remain missing; no interpolation or zero-filling is performed.",
        ],
    )
    (output_dir / f"{dataset_id}.manifest.json").write_text(
        manifest.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
    return manifest

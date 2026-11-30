from __future__ import annotations

import csv
import json
from pathlib import Path

import polars as pl
import pytest
from pydantic import ValidationError

from python.ingestion.contracts import CanonicalEnergyRecord
from python.ingestion.opsd import normalize_opsd_csv


def _write_opsd_fixture(path: Path) -> None:
    columns = [
        "utc_timestamp",
        "DE_LU_load_actual_entsoe_transparency",
        "DE_LU_solar_generation_actual",
        "DE_LU_wind_onshore_generation_actual",
        "DE_LU_price_day_ahead",
    ]
    rows = [
        ["2020-10-25T000000Z", "10", "2", "3", "-5"],
        ["2020-10-25T010000Z", "11", "", "-1", "-3"],
    ]
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(columns)
        writer.writerows(rows)


def test_opsd_import_converts_mw_to_hourly_mwh_and_preserves_missing(tmp_path: Path):
    source = tmp_path / "source.csv"
    _write_opsd_fixture(source)
    manifest = normalize_opsd_csv(source, tmp_path / "out", "DE_LU")

    parquet = pl.read_parquet(tmp_path / "out" / "opsd_DE_LU_2020-10-06.parquet")
    assert parquet.height == 6
    assert "UTC" in str(parquet.schema["timestamp_utc"])
    assert parquet.filter(pl.col("metric") == "consumption").get_column("value").to_list() == [
        10,
        11,
    ]
    solar = parquet.filter(pl.col("technology") == "solar").sort("timestamp_utc")
    assert solar.get_column("value").to_list() == [2, None]
    assert solar.get_column("quality_flag").to_list() == ["source_reported", "missing_source_value"]
    negative_wind = parquet.filter(pl.col("technology") == "wind_onshore").sort("timestamp_utc")
    assert negative_wind.get_column("value").to_list() == [3, -1]
    assert negative_wind.get_column("quality_flag").to_list() == [
        "source_reported",
        "negative_generation_review",
    ]
    assert manifest.record_count == 6
    assert manifest.missing_value_percentage == pytest.approx(100 / 6)
    assert manifest.sha256
    saved_manifest = json.loads(
        (tmp_path / "out" / "opsd_DE_LU_2020-10-06.manifest.json").read_text()
    )
    assert saved_manifest["schema_version"] == "hourly.energy.dataset.v1"
    assert saved_manifest["observation_type"] == "observed"


def test_canonical_contract_rejects_naive_timestamps():
    with pytest.raises(ValidationError):
        CanonicalEnergyRecord(
            timestamp_utc="2024-01-01T00:00:00",
            interval_duration_hours=1,
            region_id="DE_LU",
            asset_id="asset",
            technology="solar",
            metric="generation",
            value=1.0,
            unit="MWh",
            source_id="fixture",
            quality_flag="source_reported",
            observation_type="observed",
        )


def test_canonical_contract_rejects_nonfinite_values():
    with pytest.raises(ValidationError):
        CanonicalEnergyRecord(
            timestamp_utc="2024-01-01T00:00:00Z",
            interval_duration_hours=1,
            region_id="DE_LU",
            asset_id="asset",
            technology="solar",
            metric="generation",
            value=float("inf"),
            unit="MWh",
            source_id="fixture",
            quality_flag="source_reported",
            observation_type="observed",
        )

from __future__ import annotations

from datetime import datetime
from math import isfinite
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class CanonicalEnergyRecord(BaseModel):
    """Version 1 long-form canonical time-series row."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    timestamp_utc: datetime
    interval_duration_hours: float = Field(gt=0, allow_inf_nan=False)
    region_id: str
    asset_id: str
    technology: str
    metric: str
    value: float | None
    unit: str
    source_id: str
    quality_flag: str
    observation_type: Literal["observed", "modeled", "estimated", "synthetic"]

    @field_validator("timestamp_utc")
    @classmethod
    def timestamp_must_be_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamp_utc must be timezone-aware")
        if value.utcoffset().total_seconds() != 0:
            raise ValueError("timestamp_utc must be normalized to UTC")
        return value

    @field_validator("value")
    @classmethod
    def measurement_must_be_finite(cls, value: float | None) -> float | None:
        if value is not None and not isfinite(value):
            raise ValueError("value must be finite when present")
        return value


class DatasetManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["hourly.energy.dataset.v1"] = "hourly.energy.dataset.v1"
    dataset_id: str
    source_name: str
    source_url: str
    source_version: str
    source_license: str
    retrieved_at_utc: datetime
    region_id: str
    temporal_coverage_start_utc: datetime | None
    temporal_coverage_end_utc: datetime | None
    original_resolution_minutes: int
    processing_method: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    record_count: int = Field(ge=0)
    missing_value_percentage: float = Field(ge=0, le=100)
    observation_type: Literal["observed", "modeled", "estimated", "synthetic"]
    known_limitations: list[str]

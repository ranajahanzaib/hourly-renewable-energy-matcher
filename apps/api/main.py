from __future__ import annotations

import asyncio
import html
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from math import isfinite
from pathlib import Path
from time import monotonic

import polars as pl
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from python.ingestion.contracts import DatasetManifest
from python.ingestion.demo import demo_intervals, generate_profiles
from python.ingestion.user_upload import MAX_UPLOAD_BYTES, normalize_user_upload
from python.storage.analytics import matching_intervals, profile_rows
from python.storage.database import database_url, session_factory
from python.storage.database import engine as metadata_engine
from python.storage.models import (
    DatasetMetadata,
    ExperimentRun,
    OptimizationJob,
    Portfolio,
    Scenario,
)
from python.storage.models import Report as ReportRecord

ROOT = Path(__file__).resolve().parents[2]
app = FastAPI(title="Hourly Energy Intelligence API", version="1.0.0")
_optimization_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="hourly-optimization")
_optimization_lock = threading.RLock()
_optimization_cancel: dict[str, threading.Event] = {}
_optimization_live: dict[str, dict] = {}


def _database_unavailable(exc: SQLAlchemyError) -> HTTPException:
    return HTTPException(
        503,
        "Metadata database is unavailable; verify DATABASE_URL and run `make migrate`.",
    )


def _engine_command() -> list[str]:
    configured = os.environ.get("HOURLY_ENGINE_BIN", "").strip()
    if configured:
        return [configured]
    cargo_bin = shutil.which("cargo")
    if cargo_bin and any(p in cargo_bin for p in ("tmp", "temp", "pytest", "folders")):
        return ["cargo", "run", "--quiet", "-p", "hourly-engine"]
    for candidate in [
        ROOT / "target" / "release" / "hourly-engine",
        ROOT / "target" / "debug" / "hourly-engine",
    ]:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return [str(candidate)]
    return ["cargo", "run", "--quiet", "-p", "hourly-engine"]


app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        os.environ.get("FRONTEND_ORIGIN", "http://localhost:3000"),
        "http://localhost:3000",
        "http://localhost:3001",
        "http://127.0.0.1:3000",
        "http://127.0.0.1:3001",
    ],
    allow_methods=["*"],
    allow_headers=["*"],
)


class BatteryConfig(BaseModel):
    capacity_mwh: float = Field(ge=0, allow_inf_nan=False)
    charge_power_mw: float = Field(ge=0, allow_inf_nan=False)
    discharge_power_mw: float = Field(ge=0, allow_inf_nan=False)
    charge_efficiency: float = Field(gt=0, le=1, allow_inf_nan=False)
    discharge_efficiency: float = Field(gt=0, le=1, allow_inf_nan=False)
    initial_soc_mwh: float = Field(default=0, ge=0, le=0, allow_inf_nan=False)
    final_soc_mwh: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class Evaluation(BaseModel):
    window: str = "hourly"
    reporting_timezone: str = "UTC"
    dataset_id: str | None = None
    generation_technology: str | None = None
    battery: BatteryConfig | None = None


class Comparison(BaseModel):
    window: str = "hourly"
    reporting_timezone: str = "UTC"
    dataset_id: str | None = None
    comparison_basis: str = "identical_annual_volume"
    technologies: list[str] = Field(
        default_factory=lambda: ["solar", "wind_onshore", "wind_offshore", "hybrid"]
    )


class ImpactScenario(BaseModel):
    dataset_id: str | None = None
    generation_technology: str | None = None
    reporting_timezone: str = "UTC"
    grid_factor_kg_co2e_per_mwh: float = Field(ge=0, allow_inf_nan=False)
    renewable_factor_kg_co2e_per_mwh: float = Field(ge=0, allow_inf_nan=False)
    grid_factor_source: str = Field(min_length=2, max_length=300)
    renewable_factor_source: str = Field(min_length=2, max_length=300)
    assessment_boundary: str = Field(min_length=2, max_length=300)


class OptimizationScenario(BaseModel):
    dataset_id: str | None = None
    year: int = Field(default=2024, ge=2000, le=2100)
    currency: str = Field(min_length=3, max_length=12)
    matching_target_pct: float = Field(ge=0, le=100, allow_inf_nan=False)
    grid_cost_per_mwh: float = Field(ge=0, allow_inf_nan=False)
    solar_cost_per_mwh: float = Field(ge=0, allow_inf_nan=False)
    wind_onshore_cost_per_mwh: float = Field(ge=0, allow_inf_nan=False)
    wind_offshore_cost_per_mwh: float = Field(ge=0, allow_inf_nan=False)
    procurement_budget: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    max_contract_mwh_by_technology: dict[str, float] = Field(default_factory=dict)

    @field_validator("max_contract_mwh_by_technology")
    @classmethod
    def valid_technology_contract_caps(cls, values: dict[str, float]) -> dict[str, float]:
        allowed = {"solar", "wind_onshore", "wind_offshore"}
        if set(values) - allowed:
            raise ValueError("contract caps may only use solar, wind_onshore, or wind_offshore")
        if any(
            not isfinite(value) or value < 0 or value > 1_000_000_000 for value in values.values()
        ):
            raise ValueError("contract caps must be finite values between 0 and 1,000,000,000 MWh")
        return values


class ScenarioSave(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    result: dict
    request: dict


class SavedScenario(BaseModel):
    scenario_id: str
    name: str
    created_at_utc: datetime
    result: dict
    request: dict


class ExperimentRunRequest(BaseModel):
    dataset_id: str | None = None
    reporting_timezone: str = Field(default="UTC", min_length=1, max_length=80)
    storage_capacity_fractions: list[float] = Field(
        default_factory=lambda: [0, 0.0005, 0.001, 0.002, 0.005], min_length=1, max_length=8
    )
    demand_growth_pct: list[float] = Field(
        default_factory=lambda: [0, 5, 10, 20], min_length=1, max_length=8
    )
    training_year: int | None = Field(default=None, ge=2000, le=2100)
    testing_year: int | None = Field(default=None, ge=2000, le=2100)

    @field_validator("storage_capacity_fractions")
    @classmethod
    def valid_storage_capacity_fractions(cls, values: list[float]) -> list[float]:
        if any(not 0 <= value <= 0.05 for value in values):
            raise ValueError("storage capacity fractions must be between 0 and 0.05 of annual load")
        if len(set(values)) != len(values):
            raise ValueError("storage capacity fractions must be unique")
        return values

    @field_validator("demand_growth_pct")
    @classmethod
    def valid_demand_growth_rates(cls, values: list[float]) -> list[float]:
        if any(not 0 <= value <= 100 for value in values):
            raise ValueError("demand growth rates must be between 0 and 100 percent")
        if len(set(values)) != len(values):
            raise ValueError("demand growth rates must be unique")
        return values


class ReportRequest(BaseModel):
    scenario_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class PortfolioCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    region_id: str = Field(min_length=1, max_length=80)
    configuration: OptimizationScenario


class PortfolioPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    region_id: str | None = Field(default=None, min_length=1, max_length=80)
    configuration: OptimizationScenario | None = None


class SavedPortfolio(BaseModel):
    portfolio_id: str
    name: str
    region_id: str
    configuration: dict
    created_at_utc: datetime
    updated_at_utc: datetime


class ReportSummary(BaseModel):
    report_id: str
    status: str
    scenario_id: str
    created_at_utc: datetime
    url: str


class ExperimentRunSummary(BaseModel):
    run_id: str
    experiment_id: str
    name: str
    created_at_utc: datetime
    software_commit: str | None


class OptimizationJobRecord(BaseModel):
    job_id: str
    status: str
    configuration: dict
    result: dict | None = None
    error: str | None = None
    created_at_utc: datetime
    updated_at_utc: datetime


class DatasetSummary(BaseModel):
    dataset_id: str
    source_name: str
    source_version: str
    region_id: str
    temporal_coverage_start_utc: datetime | None
    temporal_coverage_end_utc: datetime | None
    observation_type: str
    record_count: int
    missing_value_percentage: float


class DatasetDetail(BaseModel):
    manifest: DatasetManifest
    parquet_artifact: str | None
    columns: list[str]
    quality_flag_counts: dict[str, int]
    sample_rows: list[dict]


class ProfileResponse(BaseModel):
    dataset_id: str
    region_id: str
    observation_type: str
    metric: str
    technology: str | None
    rows: list[dict]
    truncated: bool


def _dataset_manifests() -> list[tuple[Path, DatasetManifest]]:
    manifests = []
    roots = (ROOT / "data" / "demo" / "generated", ROOT / "data" / "processed")
    for root in roots:
        if not root.exists():
            continue
        for manifest_path in root.rglob("*.manifest.json"):
            try:
                manifest = DatasetManifest.model_validate_json(
                    manifest_path.read_text(encoding="utf-8")
                )
            except (OSError, ValueError):
                continue
            manifests.append((manifest_path, manifest))
    return sorted(manifests, key=lambda entry: entry[1].dataset_id)


@app.get("/api/v1/health")
def health():
    return {"status": "ok", "engine": "Rust", "contract": "hourly.energy.matching.v1"}


@app.get("/api/v1/readiness")
def readiness():
    configured = database_url() is not None
    if not configured:
        return {"status": "ready", "metadata_storage": "local_file_mode"}
    try:
        db_engine = metadata_engine()
        if db_engine is None:
            raise SQLAlchemyError("DATABASE_URL is set but no database engine was created")
        with db_engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(503, "Metadata database is not ready.") from exc
    return {"status": "ready", "metadata_storage": "postgresql"}


@app.get("/api/v1/regions")
def regions():
    by_region: dict[str, list[DatasetManifest]] = {}
    for _, manifest in _dataset_manifests():
        by_region.setdefault(manifest.region_id, []).append(manifest)
    return [
        {
            "region_id": region_id,
            "dataset_count": len(manifests),
            "dataset_ids": sorted(item.dataset_id for item in manifests),
            "classifications": sorted({item.observation_type for item in manifests}),
            "coverage_start_utc": min(
                (
                    item.temporal_coverage_start_utc
                    for item in manifests
                    if item.temporal_coverage_start_utc
                ),
                default=None,
            ),
            "coverage_end_utc": max(
                (
                    item.temporal_coverage_end_utc
                    for item in manifests
                    if item.temporal_coverage_end_utc
                ),
                default=None,
            ),
        }
        for region_id, manifests in sorted(by_region.items())
    ]


def _validate_portfolio_region(region_id: str, configuration: OptimizationScenario) -> None:
    if configuration.dataset_id:
        manifest = next(
            (
                item[1]
                for item in _dataset_manifests()
                if item[1].dataset_id == configuration.dataset_id
            ),
            None,
        )
        if manifest is None:
            raise HTTPException(404, "portfolio dataset not found")
        if manifest.region_id != region_id:
            raise HTTPException(422, "portfolio region must match the selected dataset region")
    elif region_id != "DE_LU":
        raise HTTPException(422, "the synthetic profile is available for region DE_LU only")
    elif configuration.year != 2024:
        raise HTTPException(422, "the synthetic demonstration profile is available for 2024 only")


def _portfolio_directory() -> Path:
    return ROOT / "data" / "processed" / "portfolios"


def _portfolio_path(portfolio_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", portfolio_id):
        raise HTTPException(404, "portfolio not found")
    return _portfolio_directory() / f"{portfolio_id}.json"


def _file_portfolio(portfolio_id: str) -> SavedPortfolio:
    try:
        return SavedPortfolio.model_validate_json(_portfolio_path(portfolio_id).read_text("utf-8"))
    except (OSError, ValueError) as exc:
        raise HTTPException(404, "portfolio not found") from exc


@app.get("/api/v1/portfolios", response_model=list[SavedPortfolio])
def list_portfolios():
    factory = session_factory()
    if factory is not None:
        try:
            with factory() as session:
                rows = session.query(Portfolio).order_by(Portfolio.updated_at_utc.desc()).all()
                return [
                    SavedPortfolio(
                        portfolio_id=row.portfolio_id,
                        name=row.name,
                        region_id=row.region_id,
                        configuration=row.configuration,
                        created_at_utc=row.created_at_utc,
                        updated_at_utc=row.updated_at_utc,
                    )
                    for row in rows
                ]
        except SQLAlchemyError as exc:
            raise _database_unavailable(exc) from exc
    directory = _portfolio_directory()
    portfolios = []
    if directory.exists():
        for path in directory.glob("*.json"):
            try:
                portfolios.append(SavedPortfolio.model_validate_json(path.read_text("utf-8")))
            except (OSError, ValueError):
                continue
    return sorted(portfolios, key=lambda item: item.updated_at_utc, reverse=True)


@app.post("/api/v1/portfolios", response_model=SavedPortfolio, status_code=201)
def create_portfolio(config: PortfolioCreate):
    name = config.name.strip()
    if not name:
        raise HTTPException(422, "Portfolio name must contain a non-space character.")
    _validate_portfolio_region(config.region_id, config.configuration)
    payload = config.configuration.model_dump(mode="json")
    if len(json.dumps(payload, separators=(",", ":"))) > 64 * 1024:
        raise HTTPException(413, "Portfolio configuration must be smaller than 64 KiB.")
    now = datetime.now(UTC)
    record = SavedPortfolio(
        portfolio_id=uuid.uuid4().hex,
        name=name,
        region_id=config.region_id,
        configuration=payload,
        created_at_utc=now,
        updated_at_utc=now,
    )
    factory = session_factory()
    if factory is not None:
        try:
            with factory() as session:
                session.add(
                    Portfolio(
                        portfolio_id=record.portfolio_id,
                        name=record.name,
                        region_id=record.region_id,
                        configuration=payload,
                        created_at_utc=now,
                        updated_at_utc=now,
                    )
                )
                session.commit()
        except SQLAlchemyError as exc:
            raise _database_unavailable(exc) from exc
    else:
        directory = _portfolio_directory()
        directory.mkdir(parents=True, exist_ok=True)
        target = _portfolio_path(record.portfolio_id)
        temporary = directory / f".{record.portfolio_id}.{uuid.uuid4().hex}.tmp"
        temporary.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8")
        temporary.replace(target)
    return record


@app.get("/api/v1/portfolios/{portfolio_id}", response_model=SavedPortfolio)
def get_portfolio(portfolio_id: str):
    _portfolio_path(portfolio_id)
    factory = session_factory()
    if factory is not None:
        try:
            with factory() as session:
                row = session.get(Portfolio, portfolio_id)
                if row is None:
                    raise HTTPException(404, "portfolio not found")
                return SavedPortfolio(
                    portfolio_id=row.portfolio_id,
                    name=row.name,
                    region_id=row.region_id,
                    configuration=row.configuration,
                    created_at_utc=row.created_at_utc,
                    updated_at_utc=row.updated_at_utc,
                )
        except SQLAlchemyError as exc:
            raise _database_unavailable(exc) from exc
    return _file_portfolio(portfolio_id)


@app.patch("/api/v1/portfolios/{portfolio_id}", response_model=SavedPortfolio)
def update_portfolio(portfolio_id: str, patch: PortfolioPatch):
    _portfolio_path(portfolio_id)
    existing = get_portfolio(portfolio_id)
    name = patch.name.strip() if patch.name is not None else existing.name
    if not name:
        raise HTTPException(422, "Portfolio name must contain a non-space character.")
    region_id = patch.region_id if patch.region_id is not None else existing.region_id
    configuration = (
        patch.configuration
        if patch.configuration is not None
        else OptimizationScenario.model_validate(existing.configuration)
    )
    _validate_portfolio_region(region_id, configuration)
    payload = configuration.model_dump(mode="json")
    now = datetime.now(UTC)
    record = SavedPortfolio(
        portfolio_id=portfolio_id,
        name=name,
        region_id=region_id,
        configuration=payload,
        created_at_utc=existing.created_at_utc,
        updated_at_utc=now,
    )
    factory = session_factory()
    if factory is not None:
        try:
            with factory() as session:
                row = session.get(Portfolio, portfolio_id)
                if row is None:
                    raise HTTPException(404, "portfolio not found")
                row.name, row.region_id, row.configuration, row.updated_at_utc = (
                    name,
                    region_id,
                    payload,
                    now,
                )
                session.commit()
        except SQLAlchemyError as exc:
            raise _database_unavailable(exc) from exc
    else:
        directory = _portfolio_directory()
        temporary = directory / f".{portfolio_id}.{uuid.uuid4().hex}.tmp"
        temporary.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8")
        temporary.replace(_portfolio_path(portfolio_id))
    return record


@app.delete("/api/v1/portfolios/{portfolio_id}", status_code=204)
def delete_portfolio(portfolio_id: str):
    path = _portfolio_path(portfolio_id)
    factory = session_factory()
    if factory is not None:
        try:
            with factory() as session:
                row = session.get(Portfolio, portfolio_id)
                if row is None:
                    raise HTTPException(404, "portfolio not found")
                session.delete(row)
                session.commit()
        except SQLAlchemyError as exc:
            raise _database_unavailable(exc) from exc
    elif not path.is_file():
        raise HTTPException(404, "portfolio not found")
    else:
        path.unlink()


@app.post("/api/v1/portfolios/{portfolio_id}/evaluate")
def evaluate_portfolio(portfolio_id: str):
    portfolio = get_portfolio(portfolio_id)
    configuration = OptimizationScenario.model_validate(portfolio.configuration)
    result = optimize_portfolio(configuration)
    result["portfolio"] = {
        "portfolio_id": portfolio.portfolio_id,
        "name": portfolio.name,
        "region_id": portfolio.region_id,
    }
    return result


@app.get("/api/v1/demo")
def demo():
    return {
        "classification": "synthetic_illustrative",
        "source": "Hourly deterministic demo generator",
        "year": 2024,
        "interval_count": len(demo_intervals()),
        "intervals": demo_intervals(),
    }


@app.get("/api/v1/datasets", response_model=list[DatasetSummary])
def datasets(limit: int = 100, offset: int = 0):
    if limit < 1 or limit > 500 or offset < 0:
        raise HTTPException(422, "limit must be 1–500 and offset must be non-negative")
    return [
        DatasetSummary(
            dataset_id=manifest.dataset_id,
            source_name=manifest.source_name,
            source_version=manifest.source_version,
            region_id=manifest.region_id,
            temporal_coverage_start_utc=manifest.temporal_coverage_start_utc,
            temporal_coverage_end_utc=manifest.temporal_coverage_end_utc,
            observation_type=manifest.observation_type,
            record_count=manifest.record_count,
            missing_value_percentage=manifest.missing_value_percentage,
        )
        for _, manifest in _dataset_manifests()[offset : offset + limit]
    ]


@app.post("/api/v1/datasets/import", response_model=DatasetSummary, status_code=201)
async def import_dataset(request: Request):
    """Import a bounded local CSV or Parquet profile with explicit provenance metadata."""
    filename = request.headers.get("x-upload-filename", "").lower()
    suffix = Path(filename).suffix
    if suffix not in {".csv", ".parquet"}:
        raise HTTPException(415, "Upload filename must end in .csv or .parquet.")
    metadata = {
        "source_name": request.headers.get("x-source-name", "").strip(),
        "source_version": request.headers.get("x-source-version", "").strip(),
        "source_license": request.headers.get("x-source-license", "").strip(),
        "source_url": request.headers.get("x-source-url", "").strip(),
        "region_id": request.headers.get("x-region-id", "").strip(),
        "observation_type": request.headers.get("x-observation-type", "").strip(),
    }
    for key in ("source_name", "source_version", "source_license", "region_id", "observation_type"):
        if not metadata[key] or len(metadata[key]) > 300:
            raise HTTPException(422, f"{key} is required and must be at most 300 characters.")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", metadata["region_id"]):
        raise HTTPException(
            422, "region_id may contain only letters, numbers, underscore, and hyphen."
        )
    if metadata["observation_type"] not in {"observed", "estimated", "modeled", "synthetic"}:
        raise HTTPException(
            422, "observation_type must be observed, estimated, modeled, or synthetic."
        )
    if len(metadata["source_url"]) > 1000:
        raise HTTPException(422, "source_url must be at most 1000 characters.")
    content_type = request.headers.get("content-type", "").split(";", 1)[0].lower()
    if suffix == ".csv" and content_type not in {"text/csv", "application/octet-stream"}:
        raise HTTPException(415, "CSV uploads must use text/csv content type.")
    if suffix == ".parquet" and content_type not in {
        "application/vnd.apache.parquet",
        "application/octet-stream",
    }:
        raise HTTPException(
            415, "Parquet uploads must use the Parquet or octet-stream content type."
        )

    dataset_id = f"user.upload.{uuid.uuid4().hex}"
    target_dir = ROOT / "data" / "processed" / "user_uploads" / dataset_id
    target_dir.mkdir(parents=True, exist_ok=False)
    source_path = target_dir / f"original{suffix}"
    total = 0
    try:
        with source_path.open("wb") as sink:
            async for chunk in request.stream():
                total += len(chunk)
                if total > MAX_UPLOAD_BYTES:
                    raise HTTPException(413, "Upload exceeds the 50 MiB limit.")
                sink.write(chunk)
        if total == 0:
            raise HTTPException(422, "Upload body is empty.")
        manifest = normalize_user_upload(
            source_path,
            target_dir,
            dataset_id=dataset_id,
            source_name=metadata["source_name"],
            source_url=metadata["source_url"],
            source_version=metadata["source_version"],
            source_license=metadata["source_license"],
            region_id=metadata["region_id"],
            observation_type=metadata["observation_type"],
        )
    except HTTPException:
        shutil.rmtree(target_dir, ignore_errors=True)
        raise
    except (ValueError, pl.exceptions.PolarsError, OSError) as exc:
        shutil.rmtree(target_dir, ignore_errors=True)
        raise HTTPException(422, f"Could not import dataset: {exc}") from exc
    return DatasetSummary(
        dataset_id=manifest.dataset_id,
        source_name=manifest.source_name,
        source_version=manifest.source_version,
        region_id=manifest.region_id,
        temporal_coverage_start_utc=manifest.temporal_coverage_start_utc,
        temporal_coverage_end_utc=manifest.temporal_coverage_end_utc,
        observation_type=manifest.observation_type,
        record_count=manifest.record_count,
        missing_value_percentage=manifest.missing_value_percentage,
    )


@app.get("/api/v1/datasets/{dataset_id}", response_model=DatasetDetail)
def dataset_detail(dataset_id: str):
    match = next((item for item in _dataset_manifests() if item[1].dataset_id == dataset_id), None)
    if match is None:
        raise HTTPException(404, "dataset not found")
    manifest_path, manifest = match
    parquet_path = manifest_path.with_name(
        manifest_path.name.removesuffix(".manifest.json") + ".parquet"
    )
    if not parquet_path.is_file():
        return DatasetDetail(
            manifest=manifest,
            parquet_artifact=None,
            columns=[],
            quality_flag_counts={},
            sample_rows=[],
        )
    lazy = pl.scan_parquet(parquet_path)
    schema = lazy.collect_schema()
    if "quality_flag" in schema:
        quality_rows = lazy.group_by("quality_flag").len().collect().to_dict(as_series=False)
        quality_counts = dict(zip(quality_rows["quality_flag"], quality_rows["len"], strict=True))
    else:
        quality_counts = {}
    sample = lazy.limit(50).collect().to_dicts()
    return DatasetDetail(
        manifest=manifest,
        parquet_artifact=str(parquet_path.relative_to(ROOT)),
        columns=schema.names(),
        quality_flag_counts=quality_counts,
        sample_rows=sample,
    )


def _profile_response(
    dataset_id: str, metric: str, technology: str | None, limit: int
) -> ProfileResponse:
    match = next((item for item in _dataset_manifests() if item[1].dataset_id == dataset_id), None)
    if match is None:
        raise HTTPException(404, "dataset not found")
    manifest_path, manifest = match
    parquet_path = manifest_path.with_name(
        manifest_path.name.removesuffix(".manifest.json") + ".parquet"
    )
    if not parquet_path.is_file():
        raise HTTPException(409, "dataset manifest exists but its Parquet artifact is missing")
    rows = profile_rows(parquet_path, metric, technology, limit + 1)
    return ProfileResponse(
        dataset_id=dataset_id,
        region_id=manifest.region_id,
        observation_type=manifest.observation_type,
        metric=metric,
        technology=technology,
        rows=rows[:limit],
        truncated=len(rows) > limit,
    )


@app.get("/api/v1/profiles/consumption", response_model=ProfileResponse)
def consumption_profile(dataset_id: str, limit: int = Query(default=1000, ge=1, le=100_000)):
    return _profile_response(dataset_id, "consumption", None, limit)


@app.get("/api/v1/profiles/generation", response_model=ProfileResponse)
def generation_profile(
    dataset_id: str,
    technology: str | None = None,
    limit: int = Query(default=1000, ge=1, le=100_000),
):
    return _profile_response(dataset_id, "generation", technology, limit)


def _observed_intervals(
    dataset_id: str, generation_technology: str | None
) -> tuple[list[dict], DatasetManifest]:
    match = next((item for item in _dataset_manifests() if item[1].dataset_id == dataset_id), None)
    if match is None:
        raise HTTPException(404, "dataset not found")
    manifest_path, manifest = match
    parquet_path = manifest_path.with_name(
        manifest_path.name.removesuffix(".manifest.json") + ".parquet"
    )
    if not parquet_path.is_file():
        raise HTTPException(409, "dataset manifest exists but its Parquet artifact is missing")

    intervals = matching_intervals(parquet_path, generation_technology)
    if not intervals:
        raise HTTPException(422, "dataset contains no energy intervals")
    return intervals, manifest


@app.post("/api/v1/matching/evaluate")
def evaluate(config: Evaluation):
    manifest = None
    intervals = demo_intervals()
    if config.dataset_id:
        intervals, manifest = _observed_intervals(config.dataset_id, config.generation_technology)
    request = {
        "contract": "hourly.energy.matching.v1",
        "window": config.window,
        "reporting_timezone": config.reporting_timezone,
        "intervals": intervals,
    }
    if config.battery is not None:
        request["battery"] = config.battery.model_dump()
    try:
        proc = subprocess.run(
            _engine_command(),
            cwd=ROOT,
            input=json.dumps(request),
            text=True,
            capture_output=True,
            timeout=90,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HTTPException(503, f"Rust engine unavailable: {exc}") from exc
    if proc.returncode:
        raise HTTPException(422, proc.stderr.strip())
    try:
        result = json.loads(proc.stdout)
        if manifest is not None:
            result["dataset"] = {
                "dataset_id": manifest.dataset_id,
                "source_name": manifest.source_name,
                "source_version": manifest.source_version,
                "region_id": manifest.region_id,
                "observation_type": manifest.observation_type,
                "temporal_coverage_start_utc": manifest.temporal_coverage_start_utc,
                "temporal_coverage_end_utc": manifest.temporal_coverage_end_utc,
                "sha256": manifest.sha256,
                "generation_technology": config.generation_technology,
            }
        else:
            result["dataset"] = {
                "dataset_id": "hourly.synthetic_demo.2024.DE_LU",
                "source_name": "Hourly deterministic illustrative profile generator",
                "observation_type": "synthetic",
                "region_id": "DE_LU",
                "generation_technology": config.generation_technology,
            }
        return result
    except json.JSONDecodeError as exc:
        raise HTTPException(500, "Rust engine returned invalid JSON") from exc


class OptimizationCancelled(Exception):
    pass


def _signal_engine_group(process: subprocess.Popen, termination_signal: int) -> None:
    try:
        os.killpg(process.pid, termination_signal)
    except ProcessLookupError:
        pass


def _run_engine(request: dict, cancel_event: threading.Event | None = None) -> dict:
    command = _engine_command()
    encoded_request = json.dumps(request)
    if cancel_event is not None:
        try:
            process = subprocess.Popen(
                command,
                cwd=ROOT,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            if process.stdin is None:
                raise OSError("could not open the Rust engine input")
            process.stdin.write(encoded_request)
            process.stdin.close()
            process.stdin = None
            deadline = monotonic() + 120
            while process.poll() is None:
                if cancel_event.wait(0.1):
                    _signal_engine_group(process, signal.SIGTERM)
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        _signal_engine_group(process, signal.SIGKILL)
                        process.wait(timeout=2)
                    process.communicate()
                    raise OptimizationCancelled
                if monotonic() >= deadline:
                    _signal_engine_group(process, signal.SIGTERM)
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        _signal_engine_group(process, signal.SIGKILL)
                        process.wait(timeout=2)
                    process.communicate()
                    raise HTTPException(503, "Rust optimization exceeded the 120 second limit")
            stdout, stderr = process.communicate()
        except OptimizationCancelled:
            raise
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise HTTPException(503, f"Rust engine unavailable: {exc}") from exc
        if process.returncode:
            raise HTTPException(422, stderr.strip())
        try:
            return json.loads(stdout)
        except json.JSONDecodeError as exc:
            raise HTTPException(500, "Rust engine returned invalid JSON") from exc
    try:
        process = subprocess.run(
            command,
            cwd=ROOT,
            input=encoded_request,
            text=True,
            capture_output=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HTTPException(503, f"Rust engine unavailable: {exc}") from exc
    if process.returncode:
        raise HTTPException(422, process.stderr.strip())
    try:
        return json.loads(process.stdout)
    except json.JSONDecodeError as exc:
        raise HTTPException(500, "Rust engine returned invalid JSON") from exc


def _demo_technology_intervals(technology: str) -> list[dict]:
    timestamps, load, solar, wind = generate_profiles()
    if technology == "solar":
        generation = solar
    elif technology == "wind_onshore":
        generation = wind
    elif technology == "hybrid":
        generation = solar + wind
    else:
        raise HTTPException(422, f"technology {technology!r} is unavailable in the synthetic demo")
    return [
        {
            "timestamp": timestamp.isoformat(),
            "duration_hours": 1.0,
            "consumption_mwh": float(demand),
            "renewable_mwh": float(supply),
        }
        for timestamp, demand, supply in zip(timestamps, load, generation, strict=True)
    ]


@app.post("/api/v1/comparisons")
def compare_strategies(config: Comparison):
    if config.comparison_basis not in {"identical_annual_volume", "as_recorded"}:
        raise HTTPException(422, "comparison_basis must be identical_annual_volume or as_recorded")
    if not config.technologies or len(config.technologies) > 8:
        raise HTTPException(422, "provide between 1 and 8 technologies")

    outputs = []
    for technology in config.technologies:
        if config.dataset_id:
            generation_technology = None if technology == "hybrid" else technology
            try:
                intervals, manifest = _observed_intervals(config.dataset_id, generation_technology)
            except HTTPException as exc:
                outputs.append(
                    {
                        "technology": technology,
                        "status": "unavailable",
                        "reason": exc.detail
                        if isinstance(exc.detail, str)
                        else "Technology unavailable.",
                    }
                )
                continue
        else:
            try:
                intervals = _demo_technology_intervals(technology)
            except HTTPException as exc:
                outputs.append(
                    {
                        "technology": technology,
                        "status": "unavailable",
                        "reason": exc.detail
                        if isinstance(exc.detail, str)
                        else "Technology unavailable in synthetic demo.",
                    }
                )
                continue
            manifest = None
        complete = [
            item
            for item in intervals
            if item["consumption_mwh"] is not None and item["renewable_mwh"] is not None
        ]
        load_volume = sum(item["consumption_mwh"] for item in complete)
        generation_volume = sum(item["renewable_mwh"] for item in complete)
        if generation_volume <= 0:
            outputs.append(
                {
                    "technology": technology,
                    "status": "unavailable",
                    "reason": "No non-missing generation observations are available.",
                }
            )
            continue
        scale = (
            load_volume / generation_volume
            if config.comparison_basis == "identical_annual_volume"
            else 1.0
        )
        if scale != 1.0:
            intervals = [
                {**item, "renewable_mwh": item["renewable_mwh"] * scale}
                if item["consumption_mwh"] is not None and item["renewable_mwh"] is not None
                else item
                for item in intervals
            ]
        result = _run_engine(
            {
                "contract": "hourly.energy.matching.v1",
                "window": config.window,
                "reporting_timezone": config.reporting_timezone,
                "intervals": intervals,
            }
        )
        outputs.append(
            {
                "technology": technology,
                "status": "calculated",
                "scale_factor": scale,
                "comparison_basis": config.comparison_basis,
                "source_generation_mwh": generation_volume,
                "comparison_generation_mwh": generation_volume * scale,
                "matching": result,
                "dataset_id": manifest.dataset_id
                if manifest
                else "hourly.synthetic_demo.2024.DE_LU",
                "observation_type": manifest.observation_type if manifest else "synthetic",
            }
        )
    return {
        "window": config.window,
        "reporting_timezone": config.reporting_timezone,
        "comparison_basis": config.comparison_basis,
        "scenarios": outputs,
    }


@app.post("/api/v1/impact/evaluate")
def evaluate_impact(config: ImpactScenario):
    manifest = None
    intervals = demo_intervals()
    if config.dataset_id:
        intervals, manifest = _observed_intervals(config.dataset_id, config.generation_technology)
    matching = _run_engine(
        {
            "contract": "hourly.energy.matching.v1",
            "window": "hourly",
            "reporting_timezone": config.reporting_timezone,
            "intervals": intervals,
        }
    )
    all_known_load_mwh = sum(
        interval["consumption_mwh"]
        for interval in intervals
        if interval["consumption_mwh"] is not None
    )
    complete_load_mwh = matching["total_consumption_mwh"]
    location_all = all_known_load_mwh * config.grid_factor_kg_co2e_per_mwh
    location_complete = complete_load_mwh * config.grid_factor_kg_co2e_per_mwh
    attributed = (
        matching["matched_mwh"] * config.renewable_factor_kg_co2e_per_mwh
        + matching["unmatched_mwh"] * config.grid_factor_kg_co2e_per_mwh
    )
    return {
        "impact_category": "global_warming_potential",
        "unit": "kg CO2e",
        "dataset": {
            "dataset_id": manifest.dataset_id if manifest else "hourly.synthetic_demo.2024.DE_LU",
            "source_name": manifest.source_name
            if manifest
            else "Hourly deterministic illustrative profile generator",
            "observation_type": manifest.observation_type if manifest else "synthetic",
            "region_id": manifest.region_id if manifest else "DE_LU",
        },
        "factors": {
            "grid_kg_co2e_per_mwh": config.grid_factor_kg_co2e_per_mwh,
            "grid_source": config.grid_factor_source,
            "renewable_lifecycle_kg_co2e_per_mwh": config.renewable_factor_kg_co2e_per_mwh,
            "renewable_source": config.renewable_factor_source,
            "assessment_boundary": config.assessment_boundary,
        },
        "coverage": {
            "complete_intervals": matching["complete_intervals"],
            "excluded_intervals": matching["excluded_intervals"],
            "all_known_load_mwh": all_known_load_mwh,
            "complete_interval_load_mwh": complete_load_mwh,
        },
        "location_based_all_known_load_kg_co2e": location_all,
        "location_based_complete_interval_kg_co2e": location_complete,
        "modeled_procurement_attribution_complete_interval_kg_co2e": attributed,
        "matching_coverage_pct": matching["matching_coverage_pct"],
        "methodology": "Average grid factor for location-based load; user-supplied renewable life-cycle factor for hourly matched energy and grid factor for hourly unmatched energy. Comparison is limited to complete intervals. This is modeled attribution, not marginal avoided emissions or certified reporting.",
    }


def optimize_portfolio(config: OptimizationScenario, cancel_event: threading.Event | None = None):
    excluded_intervals = 0
    if config.dataset_id:
        source_intervals: dict[str, list[dict]] = {}
        manifest = None
        for technology in ("solar", "wind_onshore", "wind_offshore"):
            try:
                intervals, source_manifest = _observed_intervals(config.dataset_id, technology)
            except HTTPException as exc:
                if exc.status_code == 404:
                    raise
                continue
            if any(item["renewable_mwh"] is not None for item in intervals):
                source_intervals[technology] = [
                    item for item in intervals if item["timestamp"].startswith(f"{config.year}-")
                ]
                manifest = source_manifest
        if not source_intervals:
            raise HTTPException(422, "dataset has no supported renewable profile")
        by_technology = {
            technology: {item["timestamp"]: item for item in intervals}
            for technology, intervals in source_intervals.items()
        }
        common_timestamps = set.intersection(*(set(index) for index in by_technology.values()))
        excluded_intervals = len(common_timestamps)
        profile_rows = []
        for timestamp in sorted(common_timestamps):
            rows = [index[timestamp] for index in by_technology.values()]
            load = rows[0]["consumption_mwh"]
            supplies = {
                tech: index[timestamp]["renewable_mwh"] for tech, index in by_technology.items()
            }
            if load is not None and all(value is not None for value in supplies.values()):
                profile_rows.append(
                    (float(load), {tech: float(value) for tech, value in supplies.items()})
                )
        excluded_intervals -= len(profile_rows)
    else:
        if config.year != 2024:
            raise HTTPException(
                422, "the synthetic demonstration profile is available for 2024 only"
            )
        _timestamps, loads, solar, wind = generate_profiles()
        profile_rows = [
            (float(load), {"solar": float(solar_value), "wind_onshore": float(wind_value)})
            for load, solar_value, wind_value in zip(loads, solar, wind, strict=True)
        ]
        excluded_intervals = 0
        manifest = None

    if not profile_rows:
        raise HTTPException(422, "no common complete load and generation intervals are available")
    total_load = sum(load for load, _ in profile_rows)
    if total_load <= 0:
        raise HTTPException(422, "complete intervals have no electricity consumption")
    technology_names = list(profile_rows[0][1])
    technology_costs = {
        "solar": config.solar_cost_per_mwh,
        "wind_onshore": config.wind_onshore_cost_per_mwh,
        "wind_offshore": config.wind_offshore_cost_per_mwh,
    }
    profiles = []
    for technology in technology_names:
        volume = sum(supplies[technology] for _, supplies in profile_rows)
        if volume <= 0:
            continue
        profiles.append(
            {
                "technology": technology,
                "interval_shares": [supplies[technology] / volume for _, supplies in profile_rows],
                "cost_per_mwh": technology_costs[technology],
                "max_contract_mwh": min(
                    2.0 * total_load,
                    config.max_contract_mwh_by_technology.get(technology, 2.0 * total_load),
                ),
            }
        )
    request = {
        "contract": "hourly.energy.optimization.v1",
        "load_mwh": [load for load, _ in profile_rows],
        "technologies": profiles,
        "grid_cost_per_mwh": config.grid_cost_per_mwh,
        "matching_target_pct": config.matching_target_pct,
        "procurement_budget": config.procurement_budget,
        "max_contract_mwh_by_technology": config.max_contract_mwh_by_technology,
        "frontier_targets_pct": sorted(
            {0.0, 20.0, 40.0, 60.0, 80.0, 100.0, config.matching_target_pct}
        ),
    }
    result = _run_engine(request, cancel_event=cancel_event)
    result["dataset"] = {
        "dataset_id": manifest.dataset_id if manifest else "hourly.synthetic_demo.2024.DE_LU",
        "source_name": manifest.source_name
        if manifest
        else "Hourly deterministic illustrative profile generator",
        "region_id": manifest.region_id if manifest else "DE_LU",
        "observation_type": manifest.observation_type if manifest else "synthetic",
        "year": config.year,
        "source_version": manifest.source_version if manifest else "deterministic-2024",
        "sha256": manifest.sha256 if manifest else None,
        "temporal_coverage_start_utc": manifest.temporal_coverage_start_utc if manifest else None,
        "temporal_coverage_end_utc": manifest.temporal_coverage_end_utc if manifest else None,
        "complete_intervals": len(profile_rows),
        "excluded_intervals": excluded_intervals,
    }
    result["currency"] = config.currency.upper()
    result["factor_inputs"] = {
        "solar_cost_per_mwh": config.solar_cost_per_mwh,
        "wind_onshore_cost_per_mwh": config.wind_onshore_cost_per_mwh,
        "wind_offshore_cost_per_mwh": config.wind_offshore_cost_per_mwh,
        "grid_cost_per_mwh": config.grid_cost_per_mwh,
        "matching_target_pct": config.matching_target_pct,
        "procurement_budget": config.procurement_budget,
    }
    result["assumptions"] = result["selected"]["assumptions"]
    if config.max_contract_mwh_by_technology:
        cap_summary = ", ".join(
            f"{technology} ≤ {cap:,.2f} MWh"
            for technology, cap in sorted(config.max_contract_mwh_by_technology.items())
        )
        cap_assumption = f"User-entered annual contract caps: {cap_summary}."
        for solution in [result["selected"], *result.get("pareto_frontier", [])]:
            assumptions = solution.setdefault("assumptions", [])
            if cap_assumption not in assumptions:
                assumptions.append(cap_assumption)
    return result


@app.post("/api/v1/optimization/solve")
def solve_optimization(config: OptimizationScenario):
    return optimize_portfolio(config)


def _job_directory() -> Path:
    return ROOT / "data" / "processed" / "optimization_jobs"


def _job_path(job_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", job_id):
        raise HTTPException(404, "optimization job not found")
    return _job_directory() / f"{job_id}.json"


def _persist_job(record: dict) -> None:
    factory = session_factory()
    if factory is not None:
        try:
            with factory() as session:
                row = session.get(OptimizationJob, record["job_id"])
                if row is None:
                    row = OptimizationJob(
                        job_id=record["job_id"],
                        status=record["status"],
                        configuration=record["configuration"],
                        result=record["result"],
                        error=record["error"],
                        created_at_utc=datetime.fromisoformat(record["created_at_utc"]),
                        updated_at_utc=datetime.fromisoformat(record["updated_at_utc"]),
                    )
                    session.add(row)
                else:
                    row.status = record["status"]
                    row.configuration = record["configuration"]
                    row.result = record["result"]
                    row.error = record["error"]
                    row.updated_at_utc = datetime.fromisoformat(record["updated_at_utc"])
                session.commit()
        except SQLAlchemyError as exc:
            raise _database_unavailable(exc) from exc
        return
    directory = _job_directory()
    directory.mkdir(parents=True, exist_ok=True)
    path = _job_path(record["job_id"])
    temporary = directory / f".{record['job_id']}.{uuid.uuid4().hex}.tmp"
    temporary.write_text(json.dumps(record, indent=2, default=str) + "\n", encoding="utf-8")
    temporary.replace(path)


def _update_job(job_id: str, **changes) -> dict:
    with _optimization_lock:
        record = _optimization_live.get(job_id)
        if record is None:
            raise HTTPException(404, "optimization job not found")
        record.update(changes)
        record["updated_at_utc"] = datetime.now(UTC).isoformat()
        snapshot = dict(record)
    _persist_job(snapshot)
    return snapshot


def _job_record(record: dict) -> OptimizationJobRecord:
    return OptimizationJobRecord.model_validate(record)


def _load_job(job_id: str) -> OptimizationJobRecord:
    _job_path(job_id)
    with _optimization_lock:
        live = _optimization_live.get(job_id)
        if live is not None:
            return _job_record(dict(live))
    factory = session_factory()
    if factory is not None:
        try:
            with factory() as session:
                row = session.get(OptimizationJob, job_id)
                if row is None:
                    raise HTTPException(404, "optimization job not found")
                if row.status in {"queued", "running", "cancelling"}:
                    row.status = "failed"
                    row.error = "API process restarted before this optimization completed."
                    row.updated_at_utc = datetime.now(UTC)
                    session.commit()
                return OptimizationJobRecord(
                    job_id=row.job_id,
                    status=row.status,
                    configuration=row.configuration,
                    result=row.result,
                    error=row.error,
                    created_at_utc=row.created_at_utc,
                    updated_at_utc=row.updated_at_utc,
                )
        except SQLAlchemyError as exc:
            raise _database_unavailable(exc) from exc
    try:
        record = json.loads(_job_path(job_id).read_text("utf-8"))
    except (OSError, ValueError) as exc:
        raise HTTPException(404, "optimization job not found") from exc
    if record["status"] in {"queued", "running", "cancelling"}:
        record["status"] = "failed"
        record["error"] = "API process restarted before this optimization completed."
        record["updated_at_utc"] = datetime.now(UTC).isoformat()
        _persist_job(record)
    return OptimizationJobRecord.model_validate(record)


def _run_optimization_job(job_id: str, cancel_event: threading.Event) -> None:
    try:
        if cancel_event.is_set():
            _update_job(job_id, status="cancelled", error="Cancelled before the solver started.")
            return
        _update_job(job_id, status="running", error=None)
        with _optimization_lock:
            configuration = dict(_optimization_live[job_id]["configuration"])
        result = optimize_portfolio(
            OptimizationScenario.model_validate(configuration), cancel_event
        )
        _update_job(job_id, status="completed", result=result, error=None)
    except OptimizationCancelled:
        _update_job(job_id, status="cancelled", error="The Rust solver process was cancelled.")
    except HTTPException as exc:
        _update_job(job_id, status="failed", error=str(exc.detail))
    except Exception as exc:  # noqa: BLE001 - worker boundary must persist unexpected failures.
        _update_job(job_id, status="failed", error=f"Optimization failed: {type(exc).__name__}")
    finally:
        with _optimization_lock:
            _optimization_cancel.pop(job_id, None)
            record = _optimization_live.get(job_id)
            if record is not None and record["status"] in {"completed", "failed", "cancelled"}:
                _optimization_live.pop(job_id, None)


@app.post("/api/v1/optimization/jobs", status_code=202, response_model=OptimizationJobRecord)
def submit_optimization_job(config: OptimizationScenario):
    with _optimization_lock:
        active = sum(
            record["status"] in {"queued", "running", "cancelling"}
            for record in _optimization_live.values()
        )
        if active >= 4:
            raise HTTPException(429, "The local optimizer is at its four-job limit.")
        now = datetime.now(UTC).isoformat()
        job_id = uuid.uuid4().hex
        record = {
            "job_id": job_id,
            "status": "queued",
            "configuration": config.model_dump(mode="json"),
            "result": None,
            "error": None,
            "created_at_utc": now,
            "updated_at_utc": now,
        }
        cancel_event = threading.Event()
        _optimization_live[job_id] = record
        _optimization_cancel[job_id] = cancel_event
    try:
        _persist_job(dict(record))
    except HTTPException:
        with _optimization_lock:
            _optimization_live.pop(job_id, None)
            _optimization_cancel.pop(job_id, None)
        raise
    _optimization_pool.submit(_run_optimization_job, job_id, cancel_event)
    return _job_record(record)


@app.get("/api/v1/optimization/jobs/{job_id}", response_model=OptimizationJobRecord)
def get_optimization_job(job_id: str):
    return _load_job(job_id)


@app.post("/api/v1/optimization/jobs/{job_id}/cancel", response_model=OptimizationJobRecord)
def cancel_optimization_job(job_id: str):
    current = _load_job(job_id)
    if current.status not in {"queued", "running", "cancelling"}:
        raise HTTPException(409, f"Cannot cancel a job in {current.status} state.")
    with _optimization_lock:
        event = _optimization_cancel.get(job_id)
        if event is None:
            raise HTTPException(409, "This job is not active in the current API process.")
        event.set()
        record = _optimization_live.get(job_id)
        if record is None:
            raise HTTPException(404, "optimization job not found")
        record.update(status="cancelling")
        record["updated_at_utc"] = datetime.now(UTC).isoformat()
        snapshot = dict(record)
        _persist_job(snapshot)
    return _job_record(snapshot)


@app.get("/api/v1/optimization/jobs/{job_id}/solutions")
def optimization_job_solutions(job_id: str):
    job = _load_job(job_id)
    if job.status != "completed" or job.result is None:
        raise HTTPException(
            409, f"Optimization solutions are unavailable while job is {job.status}."
        )
    return {
        "job_id": job.job_id,
        "selected": job.result.get("selected"),
        "pareto_frontier": job.result.get("pareto_frontier", []),
    }


@app.get("/api/v1/optimization/jobs/{job_id}/events")
async def optimization_job_events(job_id: str, request: Request):
    _load_job(job_id)

    async def updates():
        last_updated = None
        last_heartbeat = monotonic()
        while True:
            if await request.is_disconnected():
                break
            job = _load_job(job_id)
            updated = job.updated_at_utc.isoformat()
            if updated != last_updated:
                yield f"event: update\ndata: {job.model_dump_json()}\n\n"
                last_updated = updated
                if job.status in {"completed", "failed", "cancelled"}:
                    break
            elif monotonic() - last_heartbeat >= 15:
                yield ": keep-alive\n\n"
                last_heartbeat = monotonic()
            await asyncio.sleep(0.25)

    return StreamingResponse(
        updates(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/v1/scenarios", response_model=list[SavedScenario])
def list_scenarios():
    factory = session_factory()
    if factory is not None:
        try:
            with factory() as session:
                rows = session.query(Scenario).order_by(Scenario.created_at_utc.desc()).all()
                return [
                    SavedScenario(
                        scenario_id=row.scenario_id,
                        name=row.name,
                        created_at_utc=row.created_at_utc,
                        result=row.result,
                        request=row.request,
                    )
                    for row in rows
                ]
        except SQLAlchemyError as exc:
            raise _database_unavailable(exc) from exc
    directory = ROOT / "data" / "processed" / "scenarios"
    saved = []
    if directory.exists():
        for path in directory.glob("*.json"):
            try:
                saved.append(SavedScenario.model_validate_json(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
    return sorted(saved, key=lambda item: item.created_at_utc, reverse=True)


@app.get("/api/v1/scenarios/{scenario_id}", response_model=SavedScenario)
def get_scenario(scenario_id: str):
    if not re.fullmatch(r"[0-9a-f]{32}", scenario_id):
        raise HTTPException(404, "scenario not found")
    factory = session_factory()
    if factory is not None:
        try:
            with factory() as session:
                row = session.get(Scenario, scenario_id)
                if row is None:
                    raise HTTPException(404, "scenario not found")
                return SavedScenario(
                    scenario_id=row.scenario_id,
                    name=row.name,
                    created_at_utc=row.created_at_utc,
                    result=row.result,
                    request=row.request,
                )
        except SQLAlchemyError as exc:
            raise _database_unavailable(exc) from exc
    path = ROOT / "data" / "processed" / "scenarios" / f"{scenario_id}.json"
    try:
        return SavedScenario.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HTTPException(404, "scenario not found") from exc


@app.post("/api/v1/scenarios", response_model=SavedScenario, status_code=201)
def save_scenario(config: ScenarioSave):
    if len(json.dumps(config.model_dump(), separators=(",", ":"))) > 2 * 1024 * 1024:
        raise HTTPException(413, "A saved scenario must be smaller than 2 MiB.")
    if not config.name.strip():
        raise HTTPException(422, "Scenario name must contain a non-space character.")
    selected = config.result.get("selected")
    if not isinstance(selected, dict) or selected.get("status") != "optimal":
        raise HTTPException(422, "Only feasible optimal solutions can be saved as scenarios.")
    scenario_id = uuid.uuid4().hex
    record = SavedScenario(
        scenario_id=scenario_id,
        name=config.name.strip(),
        created_at_utc=datetime.now(UTC),
        result=config.result,
        request=config.request,
    )
    factory = session_factory()
    if factory is not None:
        requested_dataset_id = config.request.get("dataset_id")
        dataset_id = None
        with factory() as session:
            if isinstance(requested_dataset_id, str) and requested_dataset_id != "demo":
                match = next(
                    (
                        item
                        for item in _dataset_manifests()
                        if item[1].dataset_id == requested_dataset_id
                    ),
                    None,
                )
                if match is not None:
                    dataset_id = requested_dataset_id
                if match is not None and session.get(DatasetMetadata, requested_dataset_id) is None:
                    manifest = match[1]
                    session.add(
                        DatasetMetadata(
                            dataset_id=manifest.dataset_id,
                            source_name=manifest.source_name,
                            source_url=manifest.source_url,
                            source_version=manifest.source_version,
                            source_license=manifest.source_license,
                            region_id=manifest.region_id,
                            observation_type=manifest.observation_type,
                            sha256=manifest.sha256,
                            manifest=manifest.model_dump(mode="json"),
                        )
                    )
            session.add(
                Scenario(
                    scenario_id=scenario_id,
                    name=record.name,
                    dataset_id=dataset_id,
                    request=config.request,
                    result=config.result,
                    created_at_utc=record.created_at_utc,
                )
            )
            session.commit()
        return record
    directory = ROOT / "data" / "processed" / "scenarios"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{scenario_id}.json"
    temporary = directory / f".{scenario_id}.{uuid.uuid4().hex}.tmp"
    temporary.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8")
    temporary.replace(target)
    return record


EXPERIMENTS = {
    "01": {
        "experiment_id": "01",
        "name": "Annual versus monthly versus hourly matching",
        "methodology": "Evaluate one fixed load and generation profile at three nested time windows.",
        "limitations": "This is retrospective matching on the selected dataset; it is not a forecast.",
    },
    "02": {
        "experiment_id": "02",
        "name": "Solar versus wind at equal annual volume",
        "methodology": "Scale each supported profile to the same complete-interval annual generation volume, then compare hourly matching.",
        "limitations": "Regional aggregate profiles are timing proxies, not individual project output or procurement contracts.",
    },
    "03": {
        "experiment_id": "03",
        "name": "Solar and wind complementarity",
        "methodology": "Compare solar, onshore wind, and combined generation under the same annual-volume basis.",
        "limitations": "The hybrid comparison sums available technology records and does not model project capacity, geography, or contract eligibility.",
    },
    "04": {
        "experiment_id": "04",
        "name": "Battery capacity sensitivity",
        "methodology": "Run the same hourly profile through the renewable-only greedy ex-post battery dispatch at a bounded set of storage capacities, with four-hour charge and discharge power and 90% charge/discharge efficiency.",
        "limitations": "This is a dispatch-rule sensitivity, not storage co-optimization, a forecast, or a battery investment case. Capacity fractions are relative to complete-interval annual demand.",
    },
    "05": {
        "experiment_id": "05",
        "name": "Demand growth sensitivity",
        "methodology": "Scale each known hourly load value by the stated demand growth rate while holding historical renewable generation fixed, then recalculate hourly matching.",
        "limitations": "Uniform demand scaling is a stress scenario, not an electricity-demand forecast. Generation timing and weather are held fixed.",
    },
    "06": {
        "experiment_id": "06",
        "name": "Out-of-sample profile year comparison",
        "methodology": "Set a renewable volume scale from complete training-year load and generation, freeze that scale, then apply it unchanged to a distinct later test year.",
        "limitations": "The scale is calibrated on a historical training year and the test-year aggregate is a regional timing proxy. This does not establish project performance or predict future conditions.",
    },
}


@app.get("/api/v1/experiments")
def list_experiments():
    return list(EXPERIMENTS.values())


def _out_of_sample_experiment(config: ExperimentRunRequest) -> dict:
    training_year = config.training_year
    testing_year = config.testing_year
    assert training_year is not None and testing_year is not None
    points = []
    manifest = None
    for technology in ("solar", "wind_onshore", "wind_offshore"):
        try:
            intervals, source_manifest = _observed_intervals(config.dataset_id or "", technology)
        except HTTPException as exc:
            if exc.status_code == 404:
                raise
            continue
        manifest = source_manifest

        def in_year(item: dict, year: int) -> bool:
            timestamp = datetime.fromisoformat(str(item["timestamp"]))
            return timestamp.year == year

        training = [item for item in intervals if in_year(item, training_year)]
        testing = [item for item in intervals if in_year(item, testing_year)]
        train_pairs = [
            item
            for item in training
            if item["consumption_mwh"] is not None and item["renewable_mwh"] is not None
        ]
        train_load = sum(float(item["consumption_mwh"]) for item in train_pairs)
        train_generation = sum(float(item["renewable_mwh"]) for item in train_pairs)
        if train_load <= 0 or train_generation <= 0:
            continue
        scale = train_load / train_generation
        scaled_test = [
            {
                **item,
                "renewable_mwh": (
                    None if item["renewable_mwh"] is None else float(item["renewable_mwh"]) * scale
                ),
            }
            for item in testing
        ]
        test_pairs = [
            item
            for item in scaled_test
            if item["consumption_mwh"] is not None and item["renewable_mwh"] is not None
        ]
        if not test_pairs:
            continue
        result = _run_engine(
            {
                "contract": "hourly.energy.matching.v1",
                "window": "hourly",
                "reporting_timezone": config.reporting_timezone,
                "intervals": scaled_test,
            }
        )
        points.append(
            {
                "technology": technology,
                "training_year": training_year,
                "testing_year": testing_year,
                "training_complete_intervals": len(train_pairs),
                "testing_complete_intervals": result["complete_intervals"],
                "training_load_mwh": train_load,
                "training_generation_mwh": train_generation,
                "frozen_generation_scale": scale,
                "testing_matching_coverage_pct": result["matching_coverage_pct"],
                "testing_unmatched_mwh": result["unmatched_mwh"],
                "testing_surplus_mwh": result["surplus_mwh"],
                "testing_total_load_mwh": result["total_consumption_mwh"],
            }
        )
    if not points:
        raise HTTPException(
            422,
            "selected dataset must contain supported generation and complete load in both requested years",
        )
    return {
        "dataset": {
            "dataset_id": manifest.dataset_id if manifest else config.dataset_id,
            "source_name": manifest.source_name if manifest else "Unknown source",
            "source_version": manifest.source_version if manifest else "unknown",
            "observation_type": manifest.observation_type if manifest else "unknown",
            "region_id": manifest.region_id if manifest else "unknown",
            "sha256": manifest.sha256 if manifest else None,
        },
        "points": points,
    }


@app.post("/api/v1/experiments/{experiment_id}/run")
def run_experiment(experiment_id: str, config: ExperimentRunRequest):
    if experiment_id not in EXPERIMENTS:
        raise HTTPException(404, "experiment not found")
    common = {"dataset_id": config.dataset_id, "reporting_timezone": config.reporting_timezone}
    try:
        if experiment_id == "01":
            outputs = {
                window: evaluate(Evaluation(window=window, **common))
                for window in ("annual", "monthly", "hourly")
            }
        elif experiment_id in {"02", "03"}:
            technologies = ["solar", "wind_onshore"]
            if experiment_id == "03":
                technologies.append("hybrid")
            outputs = compare_strategies(
                Comparison(
                    window="hourly",
                    comparison_basis="identical_annual_volume",
                    technologies=technologies,
                    **common,
                )
            )
        elif experiment_id == "04":
            intervals, manifest = (
                _observed_intervals(config.dataset_id, None)
                if config.dataset_id
                else (demo_intervals(), None)
            )
            complete_load = [
                float(item["consumption_mwh"])
                for item in intervals
                if item["consumption_mwh"] is not None and item["renewable_mwh"] is not None
            ]
            annual_load = sum(complete_load)
            if annual_load <= 0:
                raise HTTPException(422, "storage sweep has no complete consumption intervals")
            outputs = {"capacity_fraction_basis": "fraction of complete-interval annual load"}
            outputs["points"] = []
            for fraction in config.storage_capacity_fractions:
                capacity = annual_load * fraction
                result = _run_engine(
                    {
                        "contract": "hourly.energy.matching.v1",
                        "window": "hourly",
                        "reporting_timezone": config.reporting_timezone,
                        "intervals": intervals,
                        "battery": {
                            "capacity_mwh": capacity,
                            "charge_power_mw": capacity / 4,
                            "discharge_power_mw": capacity / 4,
                            "charge_efficiency": 0.9,
                            "discharge_efficiency": 0.9,
                            "initial_soc_mwh": 0,
                            "final_soc_mwh": None,
                        },
                    }
                )
                storage = result.get("storage", {})
                storage.pop("dispatch", None)
                outputs["points"].append(
                    {
                        "capacity_fraction_annual_load": fraction,
                        "capacity_mwh": capacity,
                        "four_hour_power_mw": capacity / 4,
                        "complete_intervals": result["complete_intervals"],
                        "baseline_matching_coverage_pct": result["matching_coverage_pct"],
                        "storage": storage,
                    }
                )
            outputs["dataset"] = {
                "dataset_id": manifest.dataset_id
                if manifest
                else "hourly.synthetic_demo.2024.DE_LU",
                "source_name": manifest.source_name if manifest else "Synthetic illustrative 2024",
                "observation_type": manifest.observation_type if manifest else "synthetic",
                "region_id": manifest.region_id if manifest else "DE_LU",
            }
        elif experiment_id == "05":
            intervals, manifest = (
                _observed_intervals(config.dataset_id, None)
                if config.dataset_id
                else (demo_intervals(), None)
            )
            outputs = {"points": []}
            for growth in config.demand_growth_pct:
                multiplier = 1 + growth / 100
                adjusted = [
                    {
                        **item,
                        "consumption_mwh": (
                            None
                            if item["consumption_mwh"] is None
                            else float(item["consumption_mwh"]) * multiplier
                        ),
                    }
                    for item in intervals
                ]
                result = _run_engine(
                    {
                        "contract": "hourly.energy.matching.v1",
                        "window": "hourly",
                        "reporting_timezone": config.reporting_timezone,
                        "intervals": adjusted,
                    }
                )
                outputs["points"].append(
                    {
                        "demand_growth_pct": growth,
                        "load_multiplier": multiplier,
                        "matching_coverage_pct": result["matching_coverage_pct"],
                        "unmatched_mwh": result["unmatched_mwh"],
                        "surplus_mwh": result["surplus_mwh"],
                        "total_consumption_mwh": result["total_consumption_mwh"],
                        "complete_intervals": result["complete_intervals"],
                    }
                )
            outputs["dataset"] = {
                "dataset_id": manifest.dataset_id
                if manifest
                else "hourly.synthetic_demo.2024.DE_LU",
                "source_name": manifest.source_name if manifest else "Synthetic illustrative 2024",
                "observation_type": manifest.observation_type if manifest else "synthetic",
                "region_id": manifest.region_id if manifest else "DE_LU",
            }
        else:
            if not config.dataset_id:
                raise HTTPException(
                    422, "out-of-sample analysis requires an observed multi-year dataset"
                )
            if config.training_year is None or config.testing_year is None:
                raise HTTPException(
                    422, "training_year and testing_year are required for experiment 06"
                )
            if config.training_year == config.testing_year:
                raise HTTPException(422, "training and test years must be distinct")
            outputs = _out_of_sample_experiment(config)
    except HTTPException:
        raise
    except (OSError, ValueError, TypeError) as exc:
        raise HTTPException(422, f"Experiment could not be computed: {exc}") from exc
    run_id = uuid.uuid4().hex
    commit = None
    try:
        revision = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        if revision.returncode == 0:
            commit = revision.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    record = {
        "run_id": run_id,
        **EXPERIMENTS[experiment_id],
        "configuration": config.model_dump(),
        "created_at_utc": datetime.now(UTC).isoformat(),
        "software_commit": commit,
        "random_seed": None,
        "outputs": outputs,
        "status": "completed",
    }
    factory = session_factory()
    if factory is not None:
        with factory() as session:
            session.add(
                ExperimentRun(
                    run_id=run_id,
                    experiment_id=experiment_id,
                    name=EXPERIMENTS[experiment_id]["name"],
                    configuration=config.model_dump(mode="json"),
                    outputs=jsonable_encoder(outputs),
                    methodology=EXPERIMENTS[experiment_id]["methodology"],
                    limitations=EXPERIMENTS[experiment_id]["limitations"],
                    software_commit=commit,
                    created_at_utc=datetime.fromisoformat(record["created_at_utc"]),
                )
            )
            session.commit()
        return record
    directory = ROOT / "data" / "processed" / "experiment_runs"
    directory.mkdir(parents=True, exist_ok=True)
    temporary = directory / f".{run_id}.{uuid.uuid4().hex}.tmp"
    target = directory / f"{run_id}.json"
    serializable_record = jsonable_encoder(record)
    temporary.write_text(
        json.dumps(serializable_record, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    temporary.replace(target)
    return serializable_record


@app.get("/api/v1/experiment-runs", response_model=list[ExperimentRunSummary])
def list_experiment_runs(limit: int = 50, offset: int = 0, experiment_id: str | None = None):
    if limit < 1 or limit > 100 or offset < 0:
        raise HTTPException(422, "limit must be 1–100 and offset must be non-negative")
    factory = session_factory()
    if factory is not None:
        try:
            with factory() as session:
                query = session.query(ExperimentRun)
                if experiment_id is not None:
                    if experiment_id not in EXPERIMENTS:
                        raise HTTPException(404, "experiment not found")
                    query = query.filter(ExperimentRun.experiment_id == experiment_id)
                rows = (
                    query.order_by(ExperimentRun.created_at_utc.desc())
                    .offset(offset)
                    .limit(limit)
                    .all()
                )
                return [
                    ExperimentRunSummary(
                        run_id=row.run_id,
                        experiment_id=row.experiment_id,
                        name=row.name,
                        created_at_utc=row.created_at_utc,
                        software_commit=row.software_commit,
                    )
                    for row in rows
                ]
        except SQLAlchemyError as exc:
            raise _database_unavailable(exc) from exc
    directory = ROOT / "data" / "processed" / "experiment_runs"
    if not directory.exists():
        return []
    rows = []
    for path in directory.glob("*.json"):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if experiment_id is not None and record.get("experiment_id") != experiment_id:
                continue
            rows.append(ExperimentRunSummary.model_validate(record))
        except (OSError, ValueError):
            continue
    rows.sort(key=lambda item: item.created_at_utc, reverse=True)
    return rows[offset : offset + limit]


@app.get("/api/v1/experiment-runs/{run_id}")
def get_experiment_run(run_id: str):
    if not re.fullmatch(r"[0-9a-f]{32}", run_id):
        raise HTTPException(404, "experiment run not found")
    factory = session_factory()
    if factory is not None:
        with factory() as session:
            row = session.get(ExperimentRun, run_id)
            if row is None:
                raise HTTPException(404, "experiment run not found")
            return {
                "run_id": row.run_id,
                "experiment_id": row.experiment_id,
                "name": row.name,
                "configuration": row.configuration,
                "outputs": row.outputs,
                "methodology": row.methodology,
                "limitations": row.limitations,
                "software_commit": row.software_commit,
                "created_at_utc": row.created_at_utc,
            }
    path = ROOT / "data" / "processed" / "experiment_runs" / f"{run_id}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HTTPException(404, "experiment run not found") from exc


@app.post("/api/v1/reports", status_code=201)
def create_report(config: ReportRequest):
    scenario = get_scenario(config.scenario_id)
    result = scenario.result
    selected = result.get("selected", {})
    dataset = result.get("dataset", {})
    technologies = selected.get("technologies") or []
    allocation_html = "".join(
        "<tr><td>"
        + html.escape(str(item.get("technology", "")))
        + "</td><td>"
        + html.escape(f"{float(item.get('contracted_energy_mwh', 0)):,.2f}")
        + " MWh</td><td>"
        + html.escape(f"{float(item.get('annual_cost', 0)):,.2f}")
        + "</td></tr>"
        for item in technologies
    )
    if selected.get("unmatched_mwh") is not None:
        allocation_html += (
            "<tr><td>Residual grid supply</td><td>"
            + html.escape(f"{float(selected['unmatched_mwh']):,.2f}")
            + " MWh</td><td>"
            + html.escape(f"{float(selected.get('grid_cost') or 0):,.2f}")
            + "</td></tr>"
        )
    assumptions = "".join(
        "<li>" + html.escape(str(item)) + "</li>" for item in (result.get("assumptions") or [])
    )
    created_at = datetime.now(UTC)
    report_id = uuid.uuid4().hex
    html_document = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{html.escape(scenario.name)} — Hourly analysis report</title><style>
body{{font:15px/1.6 system-ui,sans-serif;color:#1b2a21;max-width:900px;margin:48px auto;padding:0 24px}}
h1,h2{{font-family:system-ui,sans-serif}}h1{{font-size:32px;line-height:1.2}}.meta,.method{{color:#59685e}}.metrics{{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin:24px 0}}
.metric{{border:1px solid #dfe6dd;border-radius:8px;padding:14px}}.metric small{{display:block;color:#68776d}}.metric b{{font-size:21px}}
table{{border-collapse:collapse;width:100%;margin:20px 0}}th,td{{text-align:left;padding:10px;border-bottom:1px solid #dfe6dd}}th{{background:#f2f5ef}}
@media print{{body{{margin:12mm auto}}button{{display:none}}}}@media(max-width:600px){{.metrics{{grid-template-columns:1fr}}}}
</style></head><body><p class="meta">HOURLY · ANALYSIS REPORT · {created_at.isoformat()}</p>
<h1>{html.escape(scenario.name)}</h1><p class="meta">{html.escape(str(dataset.get("source_name", "Unknown dataset")))} · {html.escape(str(dataset.get("region_id", "")))} · {html.escape(str(dataset.get("observation_type", "")))} · {html.escape(str(dataset.get("year", "")))}</p>
<p class="method">Saved scenario {html.escape(scenario.scenario_id)} · modeled with {html.escape(str(selected.get("solver", "HiGHS")))} · currency {html.escape(str(result.get("currency", "")))}</p>
<section class="metrics"><div class="metric"><small>Hourly matching</small><b>{float(selected.get("matching_coverage_pct") or 0):.2f}%</b></div><div class="metric"><small>Modeled total cost</small><b>{float(selected.get("total_cost") or 0):,.2f} {html.escape(str(result.get("currency", "")))}</b></div><div class="metric"><small>Complete intervals</small><b>{int(selected.get("modeled_intervals") or 0):,}</b></div></section>
<h2>Modeled annual allocation</h2><table><thead><tr><th>Supply</th><th>Contracted energy</th><th>Modeled cost</th></tr></thead><tbody>{allocation_html}</tbody></table>
<h2>Inputs and assumptions</h2><p>{html.escape(json.dumps(scenario.request, sort_keys=True))}</p><ul>{assumptions}</ul>
<p class="method">This is a modeled scenario based on user-entered costs and the cited profile. It is not a market quotation, a procurement commitment, or certified emissions reporting. Review source provenance and limitations before external use.</p>
<button onclick="window.print()">Print or save as PDF</button></body></html>"""
    directory = ROOT / "data" / "processed" / "reports"
    directory.mkdir(parents=True, exist_ok=True)
    temporary = directory / f".{report_id}.{uuid.uuid4().hex}.tmp"
    artifact = directory / f"{report_id}.html"
    temporary.write_text(html_document, encoding="utf-8")
    temporary.replace(artifact)
    factory = session_factory()
    if factory is not None:
        try:
            with factory() as session:
                session.add(
                    ReportRecord(
                        report_id=report_id,
                        status="completed",
                        configuration={"scenario_id": scenario.scenario_id},
                        artifact_path=str(artifact.relative_to(ROOT)),
                    )
                )
                session.commit()
        except SQLAlchemyError as exc:
            artifact.unlink(missing_ok=True)
            raise _database_unavailable(exc) from exc
    else:
        sidecar = directory / f"{report_id}.json"
        sidecar_tmp = directory / f".{report_id}.{uuid.uuid4().hex}.json.tmp"
        sidecar_tmp.write_text(
            json.dumps(
                {
                    "report_id": report_id,
                    "status": "completed",
                    "scenario_id": scenario.scenario_id,
                    "created_at_utc": created_at.isoformat(),
                    "url": f"/api/v1/reports/{report_id}",
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        sidecar_tmp.replace(sidecar)
    return {
        "report_id": report_id,
        "status": "completed",
        "created_at_utc": created_at,
        "url": f"/api/v1/reports/{report_id}",
    }


@app.get("/api/v1/reports", response_model=list[ReportSummary])
def list_reports(limit: int = 100, offset: int = 0):
    if limit < 1 or limit > 500 or offset < 0:
        raise HTTPException(422, "limit must be 1–500 and offset must be non-negative")
    factory = session_factory()
    if factory is not None:
        try:
            with factory() as session:
                rows = (
                    session.query(ReportRecord)
                    .order_by(ReportRecord.created_at_utc.desc())
                    .offset(offset)
                    .limit(limit)
                    .all()
                )
                return [
                    ReportSummary(
                        report_id=row.report_id,
                        status=row.status,
                        scenario_id=str(row.configuration.get("scenario_id", "")),
                        created_at_utc=row.created_at_utc,
                        url=f"/api/v1/reports/{row.report_id}",
                    )
                    for row in rows
                ]
        except SQLAlchemyError as exc:
            raise _database_unavailable(exc) from exc
    directory = ROOT / "data" / "processed" / "reports"
    if not directory.exists():
        return []
    records = []
    for path in directory.glob("*.json"):
        try:
            record = ReportSummary.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        records.append(record)
    records.sort(key=lambda item: item.created_at_utc, reverse=True)
    return records[offset : offset + limit]


@app.delete("/api/v1/reports/{report_id}", status_code=204)
def delete_report(report_id: str):
    if not re.fullmatch(r"[0-9a-f]{32}", report_id):
        raise HTTPException(404, "report not found")
    directory = ROOT / "data" / "processed" / "reports"
    html_path = directory / f"{report_id}.html"
    sidecar_path = directory / f"{report_id}.json"
    factory = session_factory()
    if factory is not None:
        try:
            with factory() as session:
                row = session.get(ReportRecord, report_id)
                if row is None:
                    raise HTTPException(404, "report not found")
                if row.artifact_path:
                    artifact_path = (ROOT / row.artifact_path).resolve()
                    if artifact_path.parent != directory.resolve():
                        raise HTTPException(500, "report artifact path is invalid")
                    artifact_path.unlink(missing_ok=True)
                session.delete(row)
                session.commit()
        except SQLAlchemyError as exc:
            raise _database_unavailable(exc) from exc
    elif not html_path.is_file():
        raise HTTPException(404, "report not found")
    else:
        html_path.unlink(missing_ok=True)
        sidecar_path.unlink(missing_ok=True)


@app.get("/api/v1/reports/{report_id}")
def get_report(report_id: str):
    if not re.fullmatch(r"[0-9a-f]{32}", report_id):
        raise HTTPException(404, "report not found")
    path = ROOT / "data" / "processed" / "reports" / f"{report_id}.html"
    if not path.is_file():
        raise HTTPException(404, "report not found")
    return FileResponse(path, media_type="text/html")

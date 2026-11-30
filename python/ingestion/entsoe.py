from __future__ import annotations

import argparse
import hashlib
import os
import re
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import polars as pl

from python.ingestion.contracts import DatasetManifest
from python.ingestion.opsd import sha256_file

API_URL = "https://web-api.tp.entsoe.eu/api"
SOURCE_URL = "https://transparency.entsoe.eu/"
TECHNOLOGIES = {
    "solar": "B16",
    "wind_offshore": "B18",
    "wind_onshore": "B19",
}


def _local_name(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _children_text(element: ET.Element) -> dict[str, str]:
    return {
        _local_name(child): (child.text or "").strip()
        for child in element.iter()
        if child is not element and child.text and child.text.strip()
    }


def _parse_series_by_psr(
    payload: bytes, *, resolution_hours: float = 1.0
) -> dict[str, dict[datetime, float]]:
    """Parse one XML response, preserving the production-type series key."""
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise ValueError("ENTSO-E returned malformed XML") from exc
    root_name = _local_name(root)
    if root_name == "Acknowledgement_MarketDocument":
        messages = [values.get("text", "") for values in (_children_text(item) for item in root)]
        message = next((value for value in messages if value), "request was not acknowledged")
        if "no matching data" in message.lower() or "no data found" in message.lower():
            return {}
        raise ValueError(f"ENTSO-E rejected the query: {message[:300]}")
    result: dict[str, dict[datetime, float]] = {}
    found_series = False
    for series in (element for element in root.iter() if _local_name(element) == "TimeSeries"):
        found_series = True
        series_fields = _children_text(series)
        unit = series_fields.get("quantity_Measure_Unit.name", "").upper()
        psr_type = series_fields.get("psrType", "aggregate")
        series_values = result.setdefault(psr_type, {})
        for period in (element for element in series.iter() if _local_name(element) == "Period"):
            fields = _children_text(period)
            start_text = fields.get("start")
            resolution = fields.get("resolution")
            if not start_text or resolution not in {"PT60M", "PT1H"}:
                raise ValueError("ENTSO-E series must provide a valid start and PT60M resolution")
            start = datetime.fromisoformat(start_text)
            if start.tzinfo is None or start.utcoffset() != timedelta(0):
                raise ValueError("ENTSO-E timestamps must be UTC")
            for point in (element for element in period.iter() if _local_name(element) == "Point"):
                point_fields = _children_text(point)
                try:
                    position = int(point_fields["position"])
                    quantity = float(point_fields["quantity"])
                except (KeyError, ValueError) as exc:
                    raise ValueError("ENTSO-E point has an invalid position or quantity") from exc
                if position < 1 or not (quantity >= 0 and quantity < float("inf")):
                    raise ValueError("ENTSO-E point energy must be finite and non-negative")
                timestamp = start + timedelta(hours=position - 1)
                if unit == "MAW":
                    energy_mwh = quantity * resolution_hours
                elif unit == "MWH":
                    energy_mwh = quantity
                else:
                    raise ValueError(f"ENTSO-E uses unsupported quantity unit {unit!r}")
                series_values[timestamp] = series_values.get(timestamp, 0.0) + energy_mwh
    if not found_series:
        raise ValueError("ENTSO-E response contains no time series")
    return result


def parse_market_document(
    payload: bytes, *, resolution_hours: float = 1.0
) -> dict[datetime, float]:
    """Parse and sum time series into hourly interval energy in MWh."""
    values: dict[datetime, float] = {}
    for series in _parse_series_by_psr(payload, resolution_hours=resolution_hours).values():
        for timestamp, value in series.items():
            values[timestamp] = values.get(timestamp, 0.0) + value
    return values


def parse_generation_by_psr(payload: bytes) -> dict[str, dict[datetime, float]]:
    """Parse aggregate generation by the platform's PSR production-type code."""
    return _parse_series_by_psr(payload)


def _query_month(
    client: httpx.Client,
    token: str,
    domain_eic: str,
    document_type: str,
    start: datetime,
    end: datetime,
) -> bytes:
    params = {
        "securityToken": token,
        "documentType": document_type,
        "processType": "A16",
        "periodStart": start.strftime("%Y%m%d%H%M"),
        "periodEnd": end.strftime("%Y%m%d%H%M"),
    }
    if document_type == "A65":
        params["outBiddingZone_Domain"] = domain_eic
        params["businessType"] = "A04"
    else:
        params["in_Domain"] = domain_eic
    try:
        response = client.get(API_URL, params=params)
    except httpx.HTTPError as exc:
        raise RuntimeError(
            "ENTSO-E request failed; check network availability and API status"
        ) from exc
    if response.status_code != 200:
        raise RuntimeError(
            f"ENTSO-E returned HTTP {response.status_code} for {document_type}; "
            "verify the API token, EIC area, and published data item"
        )
    return response.content


def ingest_entsoe_year(
    *,
    token: str,
    domain_eic: str,
    region_id: str,
    year: int,
    output_dir: Path,
    client: httpx.Client | None = None,
) -> DatasetManifest:
    if not token.strip():
        raise ValueError("ENTSOE_API_TOKEN must be set")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", region_id):
        raise ValueError("region_id may contain only letters, numbers, underscore, and hyphen")
    if not re.fullmatch(r"[A-Za-z0-9-]{8,32}", domain_eic):
        raise ValueError("domain_eic must be an EIC-like identifier supplied by the user")
    if not 2000 <= year <= 2100:
        raise ValueError("year must be between 2000 and 2100")

    start = datetime(year, 1, 1, tzinfo=UTC)
    end = datetime(year + 1, 1, 1, tzinfo=UTC)
    own_client = client is None
    client = client or httpx.Client(
        timeout=httpx.Timeout(connect=15, read=90, write=30, pool=15),
        follow_redirects=True,
        headers={"User-Agent": "hourly-renewable-energy-matcher/0.1"},
    )
    observations: dict[str, dict[datetime, float]] = {
        "consumption": {},
        **{technology: {} for technology in TECHNOLOGIES},
    }
    response_digest = hashlib.sha256()
    try:
        technology_by_psr = {code: technology for technology, code in TECHNOLOGIES.items()}
        for month in range(1, 13):
            month_start = datetime(year, month, 1, tzinfo=UTC)
            month_end = (
                datetime(year + 1, 1, 1, tzinfo=UTC)
                if month == 12
                else datetime(year, month + 1, 1, tzinfo=UTC)
            )
            load_content = _query_month(client, token, domain_eic, "A65", month_start, month_end)
            response_digest.update(load_content)
            for timestamp, value in parse_market_document(load_content).items():
                observations["consumption"][timestamp] = (
                    observations["consumption"].get(timestamp, 0.0) + value
                )

            generation_content = _query_month(
                client, token, domain_eic, "A75", month_start, month_end
            )
            response_digest.update(generation_content)
            for psr_type, series in parse_generation_by_psr(generation_content).items():
                technology = technology_by_psr.get(psr_type)
                if technology is None:
                    continue
                for timestamp, value in series.items():
                    observations[technology][timestamp] = (
                        observations[technology].get(timestamp, 0.0) + value
                    )
    finally:
        if own_client:
            client.close()

    if not observations["consumption"]:
        raise ValueError("ENTSO-E returned no actual total load for the selected area and year")
    timestamps = []
    current = start
    while current < end:
        timestamps.append(current)
        current += timedelta(hours=1)
    rows = []
    for metric_name, values in observations.items():
        metric = "consumption" if metric_name == "consumption" else "generation"
        technology = "grid" if metric_name == "consumption" else metric_name
        for timestamp in timestamps:
            value = values.get(timestamp)
            rows.append(
                {
                    "timestamp_utc": timestamp,
                    "interval_duration_hours": 1.0,
                    "region_id": region_id,
                    "asset_id": f"entsoe:{region_id}:{technology}",
                    "technology": technology,
                    "metric": metric,
                    "value": value,
                    "unit": "MWh",
                    "source_id": f"entsoe.transparency.{year}",
                    "quality_flag": "source_reported"
                    if value is not None
                    else "missing_source_value",
                    "observation_type": "observed",
                }
            )

    dataset_id = f"entsoe.transparency.{year}.{region_id}"
    output_dir.mkdir(parents=True, exist_ok=True)
    parquet_path = output_dir / f"{dataset_id}.parquet"
    pl.DataFrame(rows).write_parquet(parquet_path, compression="zstd", statistics=True)
    missing = sum(row["value"] is None for row in rows)
    manifest = DatasetManifest(
        dataset_id=dataset_id,
        source_name="ENTSO-E Transparency Platform",
        source_url=SOURCE_URL,
        source_version=f"API retrieval {year}",
        source_license=(
            "Retrieved through the ENTSO-E Transparency Platform API. Respect the platform's "
            "current terms and attribution conditions; source values remain attributed to ENTSO-E."
        ),
        retrieved_at_utc=datetime.now(UTC),
        region_id=region_id,
        temporal_coverage_start_utc=start,
        temporal_coverage_end_utc=end - timedelta(hours=1),
        original_resolution_minutes=60,
        processing_method=(
            f"Queried actual total load (A65) and actual generation per production type (A75) "
            f"for caller-provided area EIC {domain_eic}, one UTC month per request. "
            "Actual load uses BusinessType A04; actual generation is split by response PSR type "
            "B16 solar, B18 offshore wind, and B19 onshore wind. "
            "Only PT60M series are accepted; MW is converted to interval MWh and MWh is retained. "
            "The complete hourly UTC calendar is materialized and absent observations remain null."
        ),
        sha256=response_digest.hexdigest(),
        record_count=len(rows),
        missing_value_percentage=100 * missing / max(1, len(rows)),
        observation_type="observed",
        known_limitations=[
            "The area label and EIC code are supplied by the operator and are not validated against a geography registry.",
            "API availability and the presence of each production type vary by area and year.",
            "Subhourly responses, installed capacity, cross-border flows, and day-ahead prices are not normalized by this adapter.",
            "Regional observed values do not represent a specific project or procurement contract.",
        ],
    )
    manifest_path = output_dir / f"{dataset_id}.manifest.json"
    manifest_path.write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
    # Persist the artifact hash separately in metadata, preserving the source-response hash in the manifest.
    parquet_hash = sha256_file(parquet_path)
    (output_dir / f"{dataset_id}.parquet.sha256").write_text(parquet_hash + "\n", encoding="ascii")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Ingest one ENTSO-E hourly profile year")
    parser.add_argument("--year", type=int, required=True)
    parser.add_argument(
        "--region-id", required=True, help="Workspace region label, not a verified geometry"
    )
    parser.add_argument("--domain-eic", required=True, help="ENTSO-E bidding-zone EIC code")
    parser.add_argument("--output", type=Path, default=Path("data/processed/entsoe"))
    args = parser.parse_args()
    try:
        manifest = ingest_entsoe_year(
            token=os.environ.get("ENTSOE_API_TOKEN", ""),
            domain_eic=args.domain_eic,
            region_id=args.region_id,
            year=args.year,
            output_dir=args.output,
        )
    except (httpx.HTTPError, OSError, RuntimeError, ValueError) as exc:
        parser.error(str(exc))
    print(manifest.model_dump_json(indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

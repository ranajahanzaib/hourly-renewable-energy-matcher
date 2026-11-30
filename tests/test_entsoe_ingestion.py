from __future__ import annotations

from datetime import UTC, datetime

import httpx
import polars as pl
import pytest

from python.ingestion.entsoe import ingest_entsoe_year, parse_market_document


def test_parse_entsoe_market_document_converts_power_to_hourly_energy():
    xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <GL_MarketDocument xmlns="urn:iec62325.351:tc57wg16:451-6:generationload_document:3:0">
      <TimeSeries><quantity_Measure_Unit.name>MAW</quantity_Measure_Unit.name>
        <Period><timeInterval><start>2024-01-01T00:00Z</start><end>2024-01-01T02:00Z</end></timeInterval>
          <resolution>PT60M</resolution>
          <Point><position>1</position><quantity>12.5</quantity></Point>
          <Point><position>2</position><quantity>10</quantity></Point>
        </Period>
      </TimeSeries>
    </GL_MarketDocument>"""
    result = parse_market_document(xml)
    assert result[datetime(2024, 1, 1, tzinfo=UTC)] == 12.5
    assert result[datetime(2024, 1, 1, 1, tzinfo=UTC)] == 10


def test_parse_entsoe_market_document_preserves_mwh_and_empty_acknowledgement():
    xml = b"""<GL_MarketDocument><TimeSeries><quantity_Measure_Unit.name>MWH</quantity_Measure_Unit.name>
    <Period><timeInterval><start>2024-01-01T00:00Z</start></timeInterval><resolution>PT60M</resolution>
    <Point><position>1</position><quantity>20</quantity></Point></Period></TimeSeries></GL_MarketDocument>"""
    assert list(parse_market_document(xml).values()) == [20]
    assert (
        parse_market_document(
            b"<Acknowledgement_MarketDocument><Reason><text>No matching data found</text></Reason></Acknowledgement_MarketDocument>"
        )
        == {}
    )
    with pytest.raises(ValueError, match="rejected"):
        parse_market_document(
            b"<Acknowledgement_MarketDocument><Reason><text>Invalid token</text></Reason></Acknowledgement_MarketDocument>"
        )


def test_entsoe_year_ingestion_records_missing_hours_and_provenance(tmp_path):
    request_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        params = request.url.params
        month_start = datetime.strptime(params["periodStart"], "%Y%m%d%H%M").replace(tzinfo=UTC)
        if params["documentType"] == "A65":
            assert params["businessType"] == "A04"
            xml = f"""<GL_MarketDocument><TimeSeries><quantity_Measure_Unit.name>MAW</quantity_Measure_Unit.name>
            <Period><timeInterval><start>{month_start:%Y-%m-%dT%H:%MZ}</start></timeInterval><resolution>PT60M</resolution>
            <Point><position>1</position><quantity>100</quantity></Point></Period></TimeSeries></GL_MarketDocument>"""
        else:
            xml = "<GL_MarketDocument>"
            for psr_type in ("B16", "B18", "B19"):
                xml += f"""<TimeSeries><MktPSRType><psrType>{psr_type}</psrType></MktPSRType>
                <quantity_Measure_Unit.name>MWH</quantity_Measure_Unit.name>
                <Period><timeInterval><start>{month_start:%Y-%m-%dT%H:%MZ}</start></timeInterval><resolution>PT60M</resolution>
                <Point><position>1</position><quantity>25</quantity></Point></Period></TimeSeries>"""
            xml += "</GL_MarketDocument>"
        return httpx.Response(200, text=xml)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        manifest = ingest_entsoe_year(
            token="test-token",
            domain_eic="10Y1001A1001A83F",
            region_id="DE_LU",
            year=2024,
            output_dir=tmp_path,
            client=client,
        )
    parquet_path = tmp_path / "entsoe.transparency.2024.DE_LU.parquet"
    manifest_path = tmp_path / "entsoe.transparency.2024.DE_LU.manifest.json"
    assert parquet_path.is_file()
    assert manifest_path.is_file()
    assert manifest.record_count == 8784 * 4
    assert request_count == 24
    assert manifest.missing_value_percentage > 99
    assert manifest.sha256 and len(manifest.sha256) == 64
    frame = pl.read_parquet(parquet_path)
    first_hour = frame.filter(pl.col("timestamp_utc") == datetime(2024, 1, 1, tzinfo=UTC))
    actual_load = first_hour.filter(pl.col("metric") == "consumption").item(0, "value")
    assert actual_load == 100
    assert first_hour.filter(pl.col("technology") == "solar").item(0, "value") == 25


def test_entsoe_ingestion_validates_token_area_and_year(tmp_path):
    with pytest.raises(ValueError, match="TOKEN"):
        ingest_entsoe_year(
            token="",
            domain_eic="10Y1001A1001A83F",
            region_id="DE_LU",
            year=2024,
            output_dir=tmp_path,
        )
    with pytest.raises(ValueError, match="domain_eic"):
        ingest_entsoe_year(
            token="token",
            domain_eic="bad",
            region_id="DE_LU",
            year=2024,
            output_dir=tmp_path,
        )
    with pytest.raises(ValueError, match="year"):
        ingest_entsoe_year(
            token="token",
            domain_eic="10Y1001A1001A83F",
            region_id="DE_LU",
            year=1800,
            output_dir=tmp_path,
        )

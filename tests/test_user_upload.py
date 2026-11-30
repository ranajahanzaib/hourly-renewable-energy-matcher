from datetime import UTC, datetime

import polars as pl
import pytest
from fastapi.testclient import TestClient

from apps.api import main as api
from python.ingestion import user_upload
from python.ingestion.user_upload import normalize_user_upload
from python.storage.analytics import matching_intervals
from python.storage.database import database_url


def test_wide_csv_normalizes_to_hourly_canonical_parquet(tmp_path):
    source = tmp_path / "hourly.csv"
    pl.DataFrame(
        {
            "timestamp_utc": ["2024-01-01T00:00:00Z", "2024-01-01T01:00:00Z"],
            "consumption_mwh": [1.0, 1.0],
            "solar_generation_mwh": [0.0, 0.5],
        }
    ).write_csv(source)
    output = tmp_path / "out"
    manifest = normalize_user_upload(
        source,
        output,
        dataset_id="user.upload.test",
        source_name="Test",
        source_url="",
        source_version="v1",
        source_license="CC0",
        region_id="DE-LU",
        observation_type="observed",
    )
    result = pl.read_parquet(output / "user.upload.test.parquet")
    assert result.height == 4
    assert result.get_column("timestamp_utc").min() == datetime(2024, 1, 1, tzinfo=UTC)
    assert manifest.record_count == 4
    assert manifest.sha256


@pytest.mark.parametrize("timestamp", ["2024-01-01 00:00:00", "2024-01-01T00:00:00+02:00"])
def test_rejects_non_utc_timestamps(tmp_path, timestamp):
    source = tmp_path / "bad.csv"
    pl.DataFrame(
        {
            "timestamp_utc": [timestamp],
            "consumption_mwh": [1.0],
            "solar_generation_mwh": [1.0],
        }
    ).write_csv(source)
    with pytest.raises(ValueError, match="UTC offset"):
        normalize_user_upload(
            source,
            tmp_path / "out",
            dataset_id="user.upload.test",
            source_name="Test",
            source_url="",
            source_version="v1",
            source_license="CC0",
            region_id="DE-LU",
            observation_type="observed",
        )


def test_rejects_nonnumeric_energy_cells_instead_of_treating_them_as_gaps(tmp_path):
    source = tmp_path / "invalid-values.csv"
    source.write_text(
        "timestamp_utc,consumption_mwh,solar_generation_mwh\n2024-01-01T00:00:00Z,oops,0\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="non-numeric"):
        normalize_user_upload(
            source,
            tmp_path / "out",
            dataset_id="user.upload.test",
            source_name="Test",
            source_url="",
            source_version="v1",
            source_license="CC0",
            region_id="DE-LU",
            observation_type="observed",
        )


def test_rejects_subhourly_or_non_mwh_canonical_rows(tmp_path):
    source = tmp_path / "canonical.parquet"
    pl.DataFrame(
        {
            "timestamp_utc": [datetime(2024, 1, 1, tzinfo=UTC)],
            "interval_duration_hours": [0.5],
            "region_id": ["DE-LU"],
            "asset_id": ["solar-1"],
            "technology": ["solar"],
            "metric": ["generation"],
            "value": [1.0],
            "unit": ["MWh"],
            "source_id": ["source"],
            "quality_flag": ["measured"],
            "observation_type": ["observed"],
        }
    ).write_parquet(source)
    with pytest.raises(ValueError, match="one-hour"):
        normalize_user_upload(
            source,
            tmp_path / "out",
            dataset_id="user.upload.test",
            source_name="Test",
            source_url="",
            source_version="v1",
            source_license="CC0",
            region_id="DE-LU",
            observation_type="observed",
        )


def test_parquet_row_limit_is_checked_from_footer_before_materializing(tmp_path, monkeypatch):
    source = tmp_path / "too-many.parquet"
    pl.DataFrame({"timestamp_utc": ["2024-01-01T00:00:00Z"] * 2, "x": [1, 2]}).write_parquet(source)
    monkeypatch.setattr(user_upload, "MAX_UPLOAD_ROWS", 1)
    with pytest.raises(ValueError, match="maximum of 1 source rows"):
        normalize_user_upload(
            source,
            tmp_path / "out",
            dataset_id="user.upload.test",
            source_name="Test",
            source_url="",
            source_version="v1",
            source_license="CC0",
            region_id="DE-LU",
            observation_type="observed",
        )


def test_api_import_records_upload_and_registers_dataset(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "ROOT", tmp_path)
    client = TestClient(api.app)
    body = (
        "timestamp_utc,consumption_mwh,solar_generation_mwh\n"
        "2024-01-01T00:00:00Z,1,0\n"
        "2024-01-01T01:00:00Z,1,1\n"
    )
    response = client.post(
        "/api/v1/datasets/import",
        content=body,
        headers={
            "content-type": "text/csv",
            "x-upload-filename": "profile.csv",
            "x-source-name": "API import test",
            "x-source-version": "v1",
            "x-source-license": "CC0",
            "x-region-id": "DE-LU",
            "x-observation-type": "observed",
        },
    )
    assert response.status_code == 201, response.text
    dataset_id = response.json()["dataset_id"]
    assert client.get("/api/v1/datasets").json()[0]["dataset_id"] == dataset_id
    assert client.get(f"/api/v1/datasets/{dataset_id}").json()["manifest"]["sha256"]
    regions = client.get("/api/v1/regions").json()
    assert regions[0]["region_id"] == "DE-LU"
    assert dataset_id in regions[0]["dataset_ids"]


def test_local_readiness_and_database_url_normalization(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert api.readiness() == {"status": "ready", "metadata_storage": "local_file_mode"}
    monkeypatch.setenv("DATABASE_URL", "postgres://hourly:pass@localhost/hourly")
    assert database_url() == "postgresql+psycopg://hourly:pass@localhost/hourly"


def test_duckdb_aggregation_keeps_partial_generation_missing(tmp_path):
    source = tmp_path / "profiles.parquet"
    pl.DataFrame(
        {
            "timestamp_utc": [
                datetime(2024, 1, 1, tzinfo=UTC),
                datetime(2024, 1, 1, tzinfo=UTC),
                datetime(2024, 1, 1, 1, tzinfo=UTC),
                datetime(2024, 1, 1, 1, tzinfo=UTC),
            ],
            "metric": ["consumption", "generation", "consumption", "generation"],
            "technology": ["grid", "solar", "grid", "solar"],
            "value": [1.0, 0.5, 1.0, None],
        }
    ).write_parquet(source)
    all_technologies = matching_intervals(source, None)
    solar = matching_intervals(source, "solar")
    assert [item["renewable_mwh"] for item in all_technologies] == [0.5, None]
    assert [item["consumption_mwh"] for item in solar] == [1.0, 1.0]
    assert [item["renewable_mwh"] for item in solar] == [0.5, None]


def test_imported_dataset_flows_into_observed_analysis(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "ROOT", tmp_path)
    source = tmp_path / "profile.csv"
    source.write_text(
        "timestamp_utc,consumption_mwh,solar_generation_mwh\n"
        "2024-01-01T00:00:00Z,1.0,0.5\n"
        "2024-01-01T01:00:00Z,1.0,\n",
        encoding="utf-8",
    )
    dataset_id = "user.upload.analysisfixture"
    output = tmp_path / "data" / "processed" / "user_uploads" / dataset_id
    normalize_user_upload(
        source,
        output,
        dataset_id=dataset_id,
        source_name="Analysis fixture",
        source_url="",
        source_version="v1",
        source_license="Synthetic test only",
        region_id="TEST",
        observation_type="observed",
    )
    intervals, _ = api._observed_intervals(dataset_id, "solar")
    assert len(intervals) == 2
    assert intervals[0]["consumption_mwh"] == 1.0
    assert intervals[0]["renewable_mwh"] == 0.5
    assert intervals[1]["consumption_mwh"] == 1.0
    assert intervals[1]["renewable_mwh"] is None
    client = TestClient(api.app)
    profile = client.get(
        "/api/v1/profiles/generation",
        params={"dataset_id": dataset_id, "technology": "solar", "limit": 1},
    )
    assert profile.status_code == 200
    assert profile.json()["rows"][0]["value"] == 0.5
    assert profile.json()["truncated"] is True


def test_scenarios_persist_only_feasible_optimization_results(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "ROOT", tmp_path)
    client = TestClient(api.app)
    payload = {
        "name": "Annual <script>alert(1)</script>",
        "request": {"year": 2024},
        "result": {"selected": {"status": "optimal"}},
    }
    rejected = client.post(
        "/api/v1/scenarios", json={**payload, "result": {"selected": {"status": "infeasible"}}}
    )
    assert rejected.status_code == 422
    response = client.post("/api/v1/scenarios", json=payload)
    assert response.status_code == 201, response.text
    assert response.json()["name"] == "Annual <script>alert(1)</script>"
    listed = client.get("/api/v1/scenarios")
    assert listed.status_code == 200
    assert listed.json()[0]["scenario_id"] == response.json()["scenario_id"]
    detail = client.get(f"/api/v1/scenarios/{response.json()['scenario_id']}")
    assert detail.status_code == 200
    assert detail.json()["request"]["year"] == 2024
    assert client.get("/api/v1/scenarios/../../etc/passwd").status_code == 404
    report = client.post("/api/v1/reports", json={"scenario_id": response.json()["scenario_id"]})
    assert report.status_code == 201, report.text
    report_html = client.get(report.json()["url"])
    assert report_html.status_code == 200
    assert "Print or save as PDF" in report_html.text
    assert "<script>alert(1)</script>" not in report_html.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in report_html.text


def test_experiment_runs_save_method_and_computed_outputs(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "ROOT", tmp_path)
    monkeypatch.setattr(
        api,
        "evaluate",
        lambda config: {
            "window": config.window,
            "matching_coverage_pct": 42,
            "dataset": {"temporal_coverage_start_utc": datetime(2024, 1, 1, tzinfo=UTC)},
        },
    )
    client = TestClient(api.app)
    assert {item["experiment_id"] for item in client.get("/api/v1/experiments").json()} == {
        "01",
        "02",
        "03",
        "04",
        "05",
        "06",
    }
    response = client.post("/api/v1/experiments/01/run", json={"reporting_timezone": "UTC"})
    assert response.status_code == 200, response.text
    record = response.json()
    assert list(record["outputs"]) == ["annual", "monthly", "hourly"]
    assert record["outputs"]["hourly"]["matching_coverage_pct"] == 42
    assert record["outputs"]["hourly"]["dataset"]["temporal_coverage_start_utc"].startswith(
        "2024-01-01"
    )
    assert (
        client.get(f"/api/v1/experiment-runs/{record['run_id']}").json()["methodology"]
        == record["methodology"]
    )
    assert client.get("/api/v1/experiment-runs").json()[0]["run_id"] == record["run_id"]

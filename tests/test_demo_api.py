from fastapi.testclient import TestClient

from apps.api import main as api
from apps.api.main import (
    DatasetSummary,
    Evaluation,
    dataset_detail,
    datasets,
    demo,
    demo_intervals,
    evaluate,
)
from python.ingestion.demo import run_demo


def test_demo_is_a_complete_leap_year_and_labeled_synthetic():
    payload = demo()
    assert payload["classification"] == "synthetic_illustrative"
    assert payload["interval_count"] == len(payload["intervals"]) == 8784


def test_matching_api_uses_rust_contract():
    payload = evaluate(Evaluation(window="hourly", reporting_timezone="Europe/Berlin"))
    assert payload["complete_intervals"] == 8784
    assert 0 <= payload["matching_coverage_pct"] <= 100
    assert payload["procurement_volume_ratio_pct"] > 100
    assert payload["matching_coverage_pct"] < 100

    annual = evaluate(Evaluation(window="annual", reporting_timezone="Europe/Berlin"))
    assert annual["matching_coverage_pct"] == 100
    assert annual["unmatched_mwh"] == 0


def test_demo_generator_is_deterministic():
    assert demo_intervals() == demo_intervals()


def test_demo_command_materializes_dataset_and_computed_matching_outputs(tmp_path):
    output = run_demo(tmp_path)
    assert output["intervals"] == 8784
    assert output["summary"]["annual"]["matching_coverage_pct"] == 100
    assert output["summary"]["hourly"]["matching_coverage_pct"] < 100
    assert (tmp_path / "hourly_demo_2024.parquet").is_file()
    assert (tmp_path / "hourly_demo_2024.manifest.json").is_file()
    assert (tmp_path / "matching_results.json").is_file()


def test_dataset_registry_exposes_generated_provenance():
    summary = datasets()
    demo_summary = next(
        row for row in summary if row.dataset_id == "hourly.synthetic_demo.2024.DE_LU"
    )
    assert isinstance(demo_summary, DatasetSummary)
    detail = dataset_detail(demo_summary.dataset_id)
    assert detail.manifest.observation_type == "synthetic"
    assert detail.parquet_artifact.endswith("hourly_demo_2024.parquet")
    assert "quality_flag" in detail.columns
    assert len(detail.sample_rows) <= 50


def test_portfolio_crud_and_evaluation_are_real_and_path_safe(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "_portfolio_directory", lambda: tmp_path)
    client = TestClient(api.app)
    body = {
        "name": "  Winter cover  ",
        "region_id": "DE_LU",
        "configuration": {
            "year": 2024,
            "currency": "EUR",
            "matching_target_pct": 60,
            "grid_cost_per_mwh": 120,
            "solar_cost_per_mwh": 70,
            "wind_onshore_cost_per_mwh": 85,
            "wind_offshore_cost_per_mwh": 100,
            "max_contract_mwh_by_technology": {"solar": 0},
        },
    }
    created = client.post("/api/v1/portfolios", json=body)
    assert created.status_code == 201, created.text
    portfolio = created.json()
    portfolio_id = portfolio["portfolio_id"]
    assert portfolio["name"] == "Winter cover"
    assert client.get("/api/v1/portfolios").json()[0]["portfolio_id"] == portfolio_id

    evaluated = client.post(f"/api/v1/portfolios/{portfolio_id}/evaluate")
    assert evaluated.status_code == 200, evaluated.text
    assert evaluated.json()["portfolio"]["name"] == "Winter cover"
    assert evaluated.json()["selected"]["status"] == "optimal"
    solar = next(
        item
        for item in evaluated.json()["selected"]["technologies"]
        if item["technology"] == "solar"
    )
    assert solar["contracted_energy_mwh"] == 0

    updated = client.patch(f"/api/v1/portfolios/{portfolio_id}", json={"name": "Winter plus"})
    assert updated.status_code == 200
    assert updated.json()["name"] == "Winter plus"
    assert client.get("/api/v1/portfolios/../escape").status_code == 404
    assert client.delete(f"/api/v1/portfolios/{portfolio_id}").status_code == 204
    assert client.get(f"/api/v1/portfolios/{portfolio_id}").status_code == 404


def test_portfolio_rejects_region_mismatch(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "_portfolio_directory", lambda: tmp_path)
    client = TestClient(api.app)
    response = client.post(
        "/api/v1/portfolios",
        json={
            "name": "Wrong region",
            "region_id": "FR",
            "configuration": {
                "year": 2024,
                "currency": "EUR",
                "matching_target_pct": 80,
                "grid_cost_per_mwh": 100,
                "solar_cost_per_mwh": 50,
                "wind_onshore_cost_per_mwh": 60,
                "wind_offshore_cost_per_mwh": 80,
            },
        },
    )
    assert response.status_code == 422


def test_reports_have_workspace_history_and_delete_generated_artifacts(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "ROOT", tmp_path)
    client = TestClient(api.app)
    scenario = client.post(
        "/api/v1/scenarios",
        json={
            "name": "Report lifecycle",
            "request": {"dataset_id": "demo"},
            "result": {
                "selected": {
                    "status": "optimal",
                    "solver": "HiGHS",
                    "matching_coverage_pct": 80,
                    "total_cost": 42,
                    "modeled_intervals": 4,
                    "technologies": [],
                    "assumptions": ["Illustrative test"],
                },
                "dataset": {"source_name": "Synthetic", "region_id": "DE_LU", "year": 2024},
                "currency": "EUR",
            },
        },
    )
    assert scenario.status_code == 201, scenario.text
    report_response = client.post(
        "/api/v1/reports", json={"scenario_id": scenario.json()["scenario_id"]}
    )
    assert report_response.status_code == 201, report_response.text
    report = report_response.json()
    report_id = report["report_id"]
    assert client.get("/api/v1/reports").json()[0]["report_id"] == report_id
    assert client.get(f"/api/v1/reports/{report_id}").status_code == 200
    assert client.delete(f"/api/v1/reports/{report_id}").status_code == 204
    assert client.get(f"/api/v1/reports/{report_id}").status_code == 404
    assert client.get("/api/v1/reports").json() == []


def test_optimization_job_persists_result_and_streams_terminal_update(tmp_path, monkeypatch):
    import time

    monkeypatch.setattr(api, "_job_directory", lambda: tmp_path)
    client = TestClient(api.app)
    response = client.post(
        "/api/v1/optimization/jobs",
        json={
            "year": 2024,
            "currency": "EUR",
            "matching_target_pct": 60,
            "grid_cost_per_mwh": 120,
            "solar_cost_per_mwh": 70,
            "wind_onshore_cost_per_mwh": 85,
            "wind_offshore_cost_per_mwh": 100,
        },
    )
    assert response.status_code == 202, response.text
    job_id = response.json()["job_id"]
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        job = client.get(f"/api/v1/optimization/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed", "cancelled"}:
            break
        time.sleep(0.15)
    assert job["status"] == "completed", job
    solutions = client.get(f"/api/v1/optimization/jobs/{job_id}/solutions")
    assert solutions.status_code == 200
    assert solutions.json()["selected"]["status"] == "optimal"
    events = client.get(f"/api/v1/optimization/jobs/{job_id}/events")
    assert events.status_code == 200
    assert "event: update" in events.text
    assert client.get(f"/api/v1/optimization/jobs/{job_id}/../../x").status_code == 404


def test_optimization_job_cancellation_stops_active_runner(tmp_path, monkeypatch):
    import time

    monkeypatch.setattr(api, "_job_directory", lambda: tmp_path)

    def wait_until_cancelled(config, cancel_event):
        assert cancel_event.wait(5)
        raise api.OptimizationCancelled

    monkeypatch.setattr(api, "optimize_portfolio", wait_until_cancelled)
    client = TestClient(api.app)
    response = client.post(
        "/api/v1/optimization/jobs",
        json={
            "year": 2024,
            "currency": "EUR",
            "matching_target_pct": 80,
            "grid_cost_per_mwh": 100,
            "solar_cost_per_mwh": 60,
            "wind_onshore_cost_per_mwh": 75,
            "wind_offshore_cost_per_mwh": 90,
        },
    )
    job_id = response.json()["job_id"]
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        status = client.get(f"/api/v1/optimization/jobs/{job_id}").json()["status"]
        if status == "running":
            break
        time.sleep(0.02)
    cancelled = client.post(f"/api/v1/optimization/jobs/{job_id}/cancel")
    assert cancelled.status_code == 200
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        record = client.get(f"/api/v1/optimization/jobs/{job_id}").json()
        if record["status"] == "cancelled":
            break
        time.sleep(0.02)
    assert record["status"] == "cancelled"
    assert client.get(f"/api/v1/optimization/jobs/{job_id}/solutions").status_code == 409


def test_rust_solver_cancellation_terminates_the_child_process_group(tmp_path, monkeypatch):
    import os
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    import pytest

    cargo = tmp_path / "cargo"
    cargo.write_text("#!/bin/sh\ncat >/dev/null\nsleep 30\n", encoding="utf-8")
    cargo.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    cancelled = threading.Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(api._run_engine, {"contract": "test"}, cancelled)
        time.sleep(0.15)
        cancelled.set()
        with pytest.raises(api.OptimizationCancelled):
            future.result(timeout=5)


def test_research_catalog_includes_the_remaining_runnable_sensitivity_paths():
    ids = {item["experiment_id"] for item in api.list_experiments()}
    assert {"01", "02", "03", "04", "05", "06"} <= ids


def test_storage_and_demand_sensitivity_transform_the_profile_and_record_results(
    tmp_path, monkeypatch
):
    from datetime import UTC, datetime

    monkeypatch.setattr(api, "ROOT", tmp_path)
    intervals = [
        {
            "timestamp": datetime(2024, 1, 1, hour, tzinfo=UTC).isoformat(),
            "duration_hours": 1,
            "consumption_mwh": 10.0,
            "renewable_mwh": 5.0,
        }
        for hour in (0, 1)
    ]
    monkeypatch.setattr(api, "demo_intervals", lambda: intervals)
    requests = []

    def fake_engine(request):
        requests.append(request)
        load = sum(item["consumption_mwh"] or 0 for item in request["intervals"])
        if "battery" in request:
            return {
                "complete_intervals": 2,
                "matching_coverage_pct": 55.0,
                "storage": {
                    "dispatch": [],
                    "matching_coverage_pct": 55.0,
                    "unmatched_mwh": 9.0,
                    "storage_losses_mwh": 0.5,
                },
            }
        return {
            "matching_coverage_pct": 50.0,
            "unmatched_mwh": load / 2,
            "surplus_mwh": 0.0,
            "total_consumption_mwh": load,
            "complete_intervals": 2,
        }

    monkeypatch.setattr(api, "_run_engine", fake_engine)
    storage = api.run_experiment(
        "04", api.ExperimentRunRequest(storage_capacity_fractions=[0, 0.01])
    )
    assert storage["outputs"]["points"][1]["capacity_mwh"] == 0.2
    assert storage["outputs"]["points"][1]["storage"]["matching_coverage_pct"] == 55.0
    assert "dispatch" not in storage["outputs"]["points"][0]["storage"]

    demand = api.run_experiment("05", api.ExperimentRunRequest(demand_growth_pct=[0, 20]))
    assert demand["outputs"]["points"][1]["total_consumption_mwh"] == 24.0
    assert requests[-1]["intervals"][0]["renewable_mwh"] == 5.0


def test_out_of_sample_experiment_freezes_the_training_year_scale(monkeypatch):
    from datetime import UTC, datetime

    from python.ingestion.contracts import DatasetManifest

    manifest = DatasetManifest(
        dataset_id="observed.test.multiyear",
        source_name="Test profile",
        source_url="https://example.invalid/profile",
        source_version="test",
        source_license="test",
        retrieved_at_utc=datetime(2026, 1, 1, tzinfo=UTC),
        region_id="DE_LU",
        temporal_coverage_start_utc=datetime(2020, 1, 1, tzinfo=UTC),
        temporal_coverage_end_utc=datetime(2021, 12, 31, tzinfo=UTC),
        original_resolution_minutes=60,
        processing_method="unit test fixture",
        sha256="0" * 64,
        record_count=4,
        missing_value_percentage=0,
        observation_type="observed",
        known_limitations=[],
    )
    intervals = [
        {"timestamp": "2020-01-01T00:00:00+00:00", "consumption_mwh": 10, "renewable_mwh": 5},
        {"timestamp": "2020-01-01T01:00:00+00:00", "consumption_mwh": 10, "renewable_mwh": 5},
        {"timestamp": "2021-01-01T00:00:00+00:00", "consumption_mwh": 10, "renewable_mwh": 8},
        {"timestamp": "2021-01-01T01:00:00+00:00", "consumption_mwh": 10, "renewable_mwh": 8},
    ]
    monkeypatch.setattr(api, "_observed_intervals", lambda _dataset, _tech: (intervals, manifest))
    observed = []

    def fake_engine(request):
        observed.extend(request["intervals"])
        return {
            "complete_intervals": 2,
            "matching_coverage_pct": 70.0,
            "unmatched_mwh": 6.0,
            "surplus_mwh": 0.0,
            "total_consumption_mwh": 20.0,
        }

    monkeypatch.setattr(api, "_run_engine", fake_engine)
    result = api._out_of_sample_experiment(
        api.ExperimentRunRequest(
            dataset_id=manifest.dataset_id, training_year=2020, testing_year=2021
        )
    )
    assert len(result["points"]) == 3
    assert result["points"][0]["frozen_generation_scale"] == 2.0
    assert observed[0]["renewable_mwh"] == 16.0


def test_strategy_comparisons_handles_unavailable_technologies_gracefully():
    client = TestClient(api.app)
    response = client.post(
        "/api/v1/comparisons",
        json={
            "window": "hourly",
            "reporting_timezone": "Europe/Berlin",
            "comparison_basis": "identical_annual_volume",
            "technologies": ["solar", "wind_onshore", "wind_offshore", "hybrid"],
        },
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["window"] == "hourly"
    assert len(payload["scenarios"]) == 4
    tech_map = {s["technology"]: s for s in payload["scenarios"]}
    assert tech_map["solar"]["status"] == "calculated"
    assert tech_map["wind_onshore"]["status"] == "calculated"
    assert tech_map["wind_offshore"]["status"] == "unavailable"
    assert tech_map["hybrid"]["status"] == "calculated"

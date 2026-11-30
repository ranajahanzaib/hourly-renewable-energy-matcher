from __future__ import annotations

import argparse
import json
import sys

import httpx


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a predefined Hourly research experiment")
    parser.add_argument("--experiment", choices=("01", "02", "03", "04", "05", "06"), default="01")
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--dataset-id")
    parser.add_argument("--timezone", default="UTC")
    parser.add_argument("--training-year", type=int)
    parser.add_argument("--testing-year", type=int)
    args = parser.parse_args()
    try:
        response = httpx.post(
            f"{args.api.rstrip('/')}/api/v1/experiments/{args.experiment}/run",
            json={
                "dataset_id": args.dataset_id,
                "reporting_timezone": args.timezone,
                "training_year": args.training_year,
                "testing_year": args.testing_year,
            },
            timeout=180,
        )
        response.raise_for_status()
    except (httpx.HTTPError, httpx.TimeoutException) as exc:
        print(f"Experiment request failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(response.json(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

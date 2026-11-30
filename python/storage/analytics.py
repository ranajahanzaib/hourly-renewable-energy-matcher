from __future__ import annotations

from pathlib import Path

import duckdb


def matching_intervals(parquet_path: Path, generation_technology: str | None) -> list[dict]:
    """Project complete hourly load and generation totals from canonical Parquet."""
    query = """
        WITH consumption AS (
            SELECT timestamp_utc,
                   CASE WHEN bool_and(value IS NOT NULL AND value >= 0)
                        THEN sum(value) ELSE NULL END AS consumption_mwh
            FROM read_parquet(?)
            WHERE metric = 'consumption'
            GROUP BY timestamp_utc
        ), generation_rows AS (
            SELECT timestamp_utc, value
            FROM read_parquet(?)
            WHERE metric = 'generation'
              AND (? IS NULL OR technology = ?)
        ), generation AS (
            SELECT timestamp_utc,
                   CASE WHEN bool_and(value IS NOT NULL AND value >= 0)
                        THEN sum(value) ELSE NULL END AS renewable_mwh,
                   count(*) AS source_count
            FROM generation_rows
            GROUP BY timestamp_utc
        )
        SELECT coalesce(c.timestamp_utc, g.timestamp_utc) AS timestamp_utc,
               c.consumption_mwh,
               g.renewable_mwh,
               coalesce(g.source_count, 0) AS source_count
        FROM consumption c
        FULL OUTER JOIN generation g USING (timestamp_utc)
        ORDER BY timestamp_utc
    """
    with duckdb.connect(database=":memory:") as connection:
        rows = connection.execute(
            query,
            [str(parquet_path), str(parquet_path), generation_technology, generation_technology],
        ).fetchall()
    return [
        {
            "timestamp": timestamp.isoformat(),
            "duration_hours": 1.0,
            "consumption_mwh": load,
            "renewable_mwh": generation if source_count else None,
        }
        for timestamp, load, generation, source_count in rows
    ]


def profile_rows(parquet_path: Path, metric: str, technology: str | None, limit: int) -> list[dict]:
    if metric not in {"consumption", "generation"}:
        raise ValueError("metric must be consumption or generation")
    query = """
        SELECT timestamp_utc, technology, value, unit, quality_flag
        FROM read_parquet(?)
        WHERE metric = ? AND (? IS NULL OR technology = ?)
        ORDER BY timestamp_utc, technology, asset_id
        LIMIT ?
    """
    with duckdb.connect(database=":memory:") as connection:
        rows = connection.execute(
            query,
            [str(parquet_path), metric, technology, technology, limit],
        ).fetchall()
    return [
        {
            "timestamp_utc": timestamp.isoformat(),
            "technology": tech,
            "value": value,
            "unit": unit,
            "quality_flag": quality_flag,
        }
        for timestamp, tech, value, unit, quality_flag in rows
    ]

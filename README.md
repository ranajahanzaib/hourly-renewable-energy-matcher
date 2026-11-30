# Hourly — 24/7 Renewable Energy Intelligence

[![CI](https://github.com/ranajahanzaib/hourly-renewable-energy-matcher/actions/workflows/ci.yml/badge.svg)](https://github.com/ranajahanzaib/hourly-renewable-energy-matcher/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Rust](https://img.shields.io/badge/Rust-1.85+-orange.svg)](https://www.rust-lang.org/)
[![Python](https://img.shields.io/badge/Python-3.12+-blue.svg)](https://www.python.org/)
[![Next.js](https://img.shields.io/badge/Next.js-16.4-black.svg)](https://nextjs.org/)

An open-source high-performance platform for analyzing temporal renewable electricity alignment, simulating battery dispatch, and optimizing clean energy procurement portfolios using exact 8,784-interval leap-year matching. Built with a **Rust matching engine**, a **Python FastAPI / Polars data service**, and an interactive **Next.js web application**.

![Hourly Overview Dashboard](docs/screenshots/overview.png)

> **Data note:** The default profile is deterministic and synthetic, designed for rapid software demonstration across all 8,784 intervals of a leap year. Real-world historical data is supported via the integrated Open Power System Data (OPSD) and ENTSO-E importers. Results represent analytical scenarios for exploration, not procurement advice or certified green claims.

---

## The Problem: The Temporal Matching Gap

Traditional renewable energy procurement relies on **annual volumetric accounting**: contracting 100% of an organization's annual electricity volume in Renewable Energy Certificates (RECs) or Guarantees of Origin (GOs).

In physical electricity grids, electricity must balance continuously second by second. Annual volumetric matching hides critical temporal realities:

- **Solar midday oversupply:** Large volumes of solar generation generated when regional grids may already experience curtailment.
- **Nighttime and winter deficits:** Electricity demand supplied by fossil-fuel grid generation because renewable output is absent.
- **False green claims:** A facility can claim "100% renewable powered" on an annual balance sheet while emitting carbon for over 40% of the hours in a year.

**Hourly** makes this temporal gap transparent, quantifiable, and solvable through rigorous mathematical modeling, linear programming optimization, and empirical deficit analysis.

---

## Key Features

- **High-Performance Rust Matching Engine (`crates/matching-engine`)**
  - Sub-millisecond evaluation across 8,784 hourly intervals with zero approximation.
  - Strict leap-year, UTC timestamp, and seasonal daylight saving time (DST) boundary handling.
  - Distinct separation of _Volumetric Procurement Ratio_ from _True Temporal Matching Coverage_.
  - Strict missing-value policy: intervals with missing data are excluded, never zero-filled or hallucinated.

- **Portfolio Procurement Optimization (`crates/optimization-engine`)**
  - Linear programming (LP) engine powered by the industrial-grade **HiGHS** solver.
  - Computes the true least-cost generation mix (Solar, Onshore Wind, Offshore Wind, Grid Backup) for any matching target.
  - Multi-point $\varepsilon$-constraint **Pareto frontier** generation illustrating the trade-off curve between procurement cost and hourly matching percentage.

- **Battery Storage Dispatch Simulator**
  - Transparent ex-post greedy battery dispatch modeling charge/discharge power limits and round-trip efficiency losses.
  - Tracks hourly State of Charge (SOC) throughout the year without artificial energy generation.

- **Deficit & Outage Event Profiling**
  - Groups contiguous uncovered hourly intervals into discrete deficit events.
  - Calculates event durations, total energy deficits, and peak deficit hours to size firm clean capacity.

- **Data Lineage & Quality Observatory**
  - Pinned OPSD historical time-series downloader and ENTSO-E transparency platform integration.
  - Custom user CSV/Parquet profile upload with automated schema normalization and quality validation.
  - Cryptographic SHA-256 data hashing and provenance tracking displayed directly alongside analytics.

- **Executive Scenario Reporting**
  - Single-click print-ready HTML and PDF audit reports containing scenario inputs, contract allocations, modeled costs, and methodological disclosures.

---

## Visual Showcase

| Feature                                                                                                                                                                                                                             | Interface Preview                                                                                                  |
| ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------ |
| **Strategy Comparison**<br>Evaluates independent renewable technologies (Solar, Onshore Wind, Hybrid) scaled to identical annual generation volume. Highlights timing differences against consumption and surfaces saved scenarios. | [![Strategy Comparison](docs/screenshots/strategy-comparison.png)](docs/screenshots/strategy-comparison.png)       |
| **Optimization & Pareto Frontier**<br>Solves the least-cost procurement mix using the HiGHS linear solver. Computes the $\varepsilon$-constraint Pareto trade-off curve between cost and hourly matching target.                    | [![Optimization Frontier](docs/screenshots/optimization-frontier.png)](docs/screenshots/optimization-frontier.png) |
| **Battery Dispatch Simulation**<br>Simulates energy storage dispatch to shift daytime surplus into evening deficit hours, accounting for charging limits, power caps, and round-trip efficiency losses.                             | [![Battery Dispatch](docs/screenshots/battery-dispatch.png)](docs/screenshots/battery-dispatch.png)                |
| **Empirical Deficit Events**<br>Exposes contiguous deficit periods, longest duration runs (e.g. multi-day winter Dunkelflaute events), and peak deficit intervals to assist in backup sizing.                                       | [![Deficit Events](docs/screenshots/deficit-events.png)](docs/screenshots/deficit-events.png)                      |
| **Data & Provenance Observatory**<br>Inspects source lineage, temporal completeness, missing record percentages, and cryptographic SHA-256 hashes for all observed and synthetic datasets.                                          | [![Data Observatory](docs/screenshots/datasets-provenance.png)](docs/screenshots/datasets-provenance.png)          |
| **Print-Ready Executive Reports**<br>Generates self-contained, auditable procurement scenario reports complete with input assumptions, contracted energy allocations, and limitations.                                              | [![Executive Report](docs/screenshots/report-preview.png)](docs/screenshots/report-preview.png)                    |

---

## Architecture

Hourly is structured as a modular monorepo:

```text
hourly-renewable-energy-matcher/
├── crates/                         # Rust Workspace (Core computational engines)
│   ├── matching-engine/            # High-throughput temporal matching & battery dispatch
│   ├── optimization-engine/        # HiGHS LP solver & Pareto frontier generator
│   └── engine-cli/                 # Contract-compliant CLI interface (stdin/stdout JSON)
├── apps/
│   ├── api/                        # FastAPI service with Polars processing & background jobs
│   └── web/                        # Next.js 16 (React 19) interactive energy observatory
├── python/
│   ├── ingestion/                  # OPSD, ENTSO-E, synthetic demo, and user upload pipelines
│   ├── storage/                    # Analytics queries, SQLAlchemy models, and file storage
│   └── research/                   # Systematic sensitivity & out-of-sample experiment runner
├── docs/                           # Technical documentation & architecture guides
│   └── screenshots/                # Showcase captures of the running platform
└── tests/                          # Automated pytest suite covering API and ingestion
```

---

## Quick Start

### Prerequisites

- **Rust:** 1.85+ with `cargo`
- **Python:** 3.12+ with [uv](https://docs.astral.sh/uv/)
- **Node.js:** 22+ with `pnpm` 10+

### 1. Installation

Clone the repository and set up all dependencies and Rust binaries:

```bash
git clone https://github.com/ranajahanzaib/hourly-renewable-energy-matcher.git
cd hourly-renewable-energy-matcher
make setup
```

`make setup` executes `uv sync --locked`, `pnpm install --frozen-lockfile`, and `cargo build --workspace --locked`.

### 2. Run the Application

In one terminal, start the FastAPI backend:

```bash
make api-dev
```

In a second terminal, start the Next.js frontend:

```bash
make web-dev
```

Open your browser to:

- **Web Application:** [http://localhost:3000](http://localhost:3000) (or `http://localhost:3001` if port 3000 is occupied)
- **API Documentation (Swagger UI):** [http://localhost:8000/docs](http://localhost:8000/docs) (or port 8001)

_(To change backend connection URLs, configure `apps/web/.env.local` with `NEXT_PUBLIC_API_URL=http://127.0.0.1:8000`)_.

---

## Practical Workflows & Examples

### A. Run the Deterministic Demo

Generate a canonical 8,784-interval leap-year synthetic profile and run matching analysis:

```bash
make demo
```

Output:

```json
{
  "dataset": "data/demo/generated/hourly_demo_2024.parquet",
  "intervals": 8784,
  "summary": {
    "annual": {
      "matching_coverage_pct": 100.0,
      "procurement_volume_ratio_pct": 113.43,
      "unmatched_mwh": 0.0,
      "surplus_mwh": 1179.83
    },
    "monthly": {
      "matching_coverage_pct": 99.73,
      "unmatched_mwh": 23.92
    },
    "hourly": {
      "matching_coverage_pct": 89.65,
      "unmatched_mwh": 908.99,
      "surplus_mwh": 2088.82
    }
  }
}
```

_Notice how 100% annual matching drops to 89.65% under true hourly evaluation, exposing 909 MWh of uncovered demand._

### B. Direct Rust Engine CLI Execution

The Rust engine communicates via a JSON stdin/stdout contract:

```bash
./target/debug/hourly-engine << 'EOF'
{
  "contract": "hourly.energy.matching.v1",
  "window": "hourly",
  "reporting_timezone": "Europe/Berlin",
  "intervals": [
    {
      "timestamp": "2024-01-01T00:00:00Z",
      "duration_hours": 1.0,
      "consumption_mwh": 10.0,
      "renewable_mwh": 8.0
    },
    {
      "timestamp": "2024-01-01T01:00:00Z",
      "duration_hours": 1.0,
      "consumption_mwh": 10.0,
      "renewable_mwh": 12.0
    }
  ]
}
EOF
```

### C. Run Research Experiments

Execute sensitivity studies across varying battery storage fractions and demand growth rates:

```bash
# Run Experiment 01: Annual vs Monthly vs Hourly matching comparison
make experiment EXPERIMENT_ID=01
```

Available experiments:

- `01`: Nested timescale resolution (Annual vs Monthly vs Hourly)
- `02`: Energy storage capacity sensitivity scan
- `03`: Electrification and demand growth stress test
- `04`: Multi-technology portfolio diversification
- `05`: Out-of-sample weather year robustness evaluation
- `06`: Grid emissions displacement vs volumetric matching

### D. Ingest Historical OPSD Time Series Data

Download and normalize real observed German-Luxembourgish (DE_LU) hourly grid data:

```bash
make ingest
```

Data is processed and stored locally under `data/processed/opsd/` with full provenance metadata.

---

## Testing & Quality Verification

All components are rigorously tested across both Rust and Python workspaces:

```bash
# Run Rust unit tests and doctests
make test

# Run Python code quality linting and formatting
uv run ruff check .
uv run ruff format --check .

# Run Frontend TypeScript verification
cd apps/web && pnpm exec tsc --noEmit

# Run full project build
make build
```

---

## Limitations & Scope

- **Retrospective Analytical Scenarios:** Calculations are ex-post accounting assessments based on historical or modeled interval profiles; they are not forward price forecasts.
- **Physical Grid Modeling:** Transmission congestion, nodal locational marginal pricing (LMP), and physical power flow are outside the single-zone scope.
- **Illustrative Cost Inputs:** Cost results depend directly on user-provided capital and contract price assumptions.

## License & Custom Work

[![Hire me](https://img.shields.io/badge/Open%20to%20work-work%40withrana.com-brightgreen)](mailto:work@withrana.com) [![LinkedIn](https://img.shields.io/badge/LinkedIn-workwithrana-0A66C2?style=flat&logo=linkedin&logoColor=white)](https://www.linkedin.com/in/workwithrana)
[![Upwork](https://img.shields.io/badge/Upwork-Hire%20Me-14A800?style=flat&logo=upwork&logoColor=white)](https://www.upwork.com/freelancers/~01bbcf6edb91a8df5f)
[![Contra](https://img.shields.io/badge/Contra-Hire%20Me-000000?style=flat)](https://contra.com/ranajahanzaib/)

**License:** MIT, see [LICENSE](LICENSE). Free for personal, academic, and commercial use.

**Author:** Rana Jahanzaib

**Need this built for your stack?** Email me what you're working on: work@withrana.com

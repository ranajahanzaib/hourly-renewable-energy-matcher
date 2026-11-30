UV_CACHE_DIR ?= /tmp/hourly-renewable-energy-matcher-uv-cache
CARGO_HOME ?= /tmp/hourly-energy-cargo-home
API_PORT ?= 8000
WEB_PORT ?= 3000
OPSD_INPUT ?= data/raw/opsd/time_series_60min_singleindex.csv
EXPERIMENT_ID ?= 01
ENTSOE_YEAR ?= 2024
ENTSOE_REGION_ID ?= DE_LU
ENTSOE_DOMAIN_EIC ?=
export UV_CACHE_DIR CARGO_HOME

.PHONY: setup dev engine-build demo ingest entsoe process experiment migrate docker-up docker-down test build lint

setup:
	uv sync --locked
	pnpm install --frozen-lockfile
	cargo build --workspace --locked

dev:
	@echo "Start API and web in separate terminals: make api-dev / make web-dev"

api-dev:
	uv run uvicorn apps.api.main:app --reload --port $(API_PORT)

web-dev:
	cd apps/web && pnpm exec next dev --webpack --port $(WEB_PORT)

engine-build:
	cargo build -p hourly-engine --locked

demo: engine-build
	uv run python -m python.ingestion.demo

ingest:
	uv run python -m python.ingestion.opsd --download

entsoe:
	uv run python -m python.ingestion.entsoe --year $(ENTSOE_YEAR) --region-id $(ENTSOE_REGION_ID) --domain-eic $(ENTSOE_DOMAIN_EIC)

process:
	uv run python -m python.ingestion.opsd --input $(OPSD_INPUT)

experiment:
	uv run python -m python.research.experiments --experiment $(EXPERIMENT_ID) --api http://127.0.0.1:$(API_PORT)

migrate:
	uv run alembic upgrade head

docker-up:
	docker compose up -d db

docker-down:
	docker compose down

test: demo
	RUSTDOC="$$(rustup which rustdoc)" cargo test --workspace --locked
	uv run pytest

build:
	cargo build --workspace --release --locked
	cd apps/web && pnpm build

lint:
	cargo fmt --all -- --check
	cargo clippy --workspace --all-targets --locked -- -D warnings
	uv run ruff check .
	uv run ruff format --check .
	cd apps/web && pnpm exec tsc --noEmit

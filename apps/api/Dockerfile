FROM rust:1-bookworm AS engine-build
RUN apt-get update \
    && apt-get install -y --no-install-recommends cmake clang libclang-dev pkg-config \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY Cargo.toml Cargo.lock ./
COPY crates ./crates
RUN cargo build --release --locked -p hourly-engine

FROM python:3.12-slim AS api
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    HOURLY_ENGINE_BIN=/usr/local/bin/hourly-engine
RUN apt-get update \
    && apt-get install -y --no-install-recommends libstdc++6 libgfortran5 ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY apps ./apps
COPY python ./python
COPY migrations ./migrations
COPY alembic.ini ./alembic.ini
COPY --from=engine-build /src/target/release/hourly-engine /usr/local/bin/hourly-engine
RUN chmod 0755 /usr/local/bin/hourly-engine && mkdir -p /app/data/processed
EXPOSE 8000
CMD ["sh", "-c", "uv run alembic upgrade head && exec uv run uvicorn apps.api.main:app --host 0.0.0.0 --port 8000"]

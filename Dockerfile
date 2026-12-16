# syntax=docker/dockerfile:1.7
# One image, four roles: api (webhooks), worker, bot poller, migrations.

FROM python:3.12.16-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.12 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /src

# dependencies first, for layer caching
COPY pyproject.toml uv.lock .python-version ./
COPY core/pyproject.toml core/pyproject.toml
COPY bot/pyproject.toml bot/pyproject.toml
COPY worker/pyproject.toml worker/pyproject.toml
COPY api/pyproject.toml api/pyproject.toml
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --all-packages --extra local-embeddings --no-install-workspace

COPY core core
COPY bot bot
COPY worker worker
COPY api api
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --all-packages --extra local-embeddings --no-editable


FROM python:3.12.16-slim AS runtime
LABEL org.opencontainers.image.source="https://github.com/Abolfazlrwm/ganjeh" \
      org.opencontainers.image.description="Ganjeh: Persian-first second brain for Telegram and Bale" \
      org.opencontainers.image.licenses="MIT"
RUN useradd --create-home --uid 10001 ganjeh \
 && mkdir -p /data/models && chown -R ganjeh /data
COPY --from=build /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    GANJEH_EMBEDDING_CACHE_DIR=/data/models \
    HF_HOME=/data/models
USER ganjeh
WORKDIR /home/ganjeh
EXPOSE 8000
CMD ["ganjeh-api", "serve"]

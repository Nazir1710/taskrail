# One image, four roles (migrate, api, worker, maintenance): they share the same domain and
# persistence packages, so building them together keeps them on the same version.
FROM ghcr.io/astral-sh/uv:0.13.12 AS uv

FROM python:3.13-slim AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY . .
RUN uv sync --frozen --no-dev --no-editable --no-cache

FROM python:3.13-slim
RUN useradd --system --uid 10001 --no-create-home taskrail
WORKDIR /app
COPY --from=build /app/.venv .venv
COPY --from=build /app/alembic.ini .
COPY --from=build /app/migrations migrations
COPY --from=build /app/LICENSE .
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
USER taskrail

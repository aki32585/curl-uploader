FROM ghcr.io/astral-sh/uv:0.11 AS uv
FROM python:3.13-slim

WORKDIR /app
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project \
    && groupadd --gid 10001 uploader \
    && useradd --uid 10001 --gid 10001 --no-create-home uploader \
    && mkdir /app/data \
    && chown 10001:10001 /app/data
COPY app ./app
USER 10001:10001
EXPOSE 8080
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1", "--limit-concurrency", "64", "--no-proxy-headers", "--no-access-log"]

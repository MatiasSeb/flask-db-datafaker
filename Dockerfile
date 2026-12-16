# syntax=docker/dockerfile:1
FROM python:3.15-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy

# ODBC driver for SQL Server is not included; install msodbcsql18 in a derived image if needed.
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN uv sync --locked --no-dev --extra mysql --extra postgres --extra oracle --extra parquet --extra kafka --extra mqtt

RUN useradd --create-home --uid 10001 datafaker
USER datafaker

EXPOSE 5000
# Inside a container we must listen on all interfaces; publish the port only on localhost:
#   docker run -p 127.0.0.1:5000:5000 flask-db-datafaker
CMD ["/app/.venv/bin/datafaker", "--host", "0.0.0.0", "--port", "5000"]

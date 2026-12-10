# flight-time-mcp (detailed design 8-4)
FROM python:3.14-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.6 /uv /bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy

# Install dependencies first so builds are fast when only the source changes
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src/ ./src/
COPY data/locations/ ./data/locations/
RUN uv sync --frozen --no-dev

RUN useradd --create-home --uid 10001 app
USER app

ENV PATH="/app/.venv/bin:$PATH" \
    LOCATIONS_DIR=/app/data/locations \
    PYTHONUNBUFFERED=1

EXPOSE 8000
CMD ["python", "-m", "flight_time_mcp"]

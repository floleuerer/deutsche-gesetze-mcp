FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH"

# Install dependencies first for better Docker layer caching
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Copy project files and install the package
COPY README.md LICENSE ./
COPY src/ ./src/
RUN uv sync --frozen --no-dev --no-editable

ENV DB_PATH=/app/data/laws.db \
    HOST=0.0.0.0 \
    PORT=8001 \
    TRANSPORT=streamable-http \
    MCP_PATH=/mcp \
    MCP_STATELESS=true \
    SYNC_ON_STARTUP=true \
    AUTO_UPDATE_INTERVAL_HOURS=24

VOLUME ["/app/data"]
EXPOSE 8001

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8001\")}/health', timeout=3)" || exit 1

CMD ["deutsche-gesetze-mcp"]

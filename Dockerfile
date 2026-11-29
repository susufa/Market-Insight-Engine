# ==============================================================================
# Stage 1: Frontend Asset Builder (Node 22 Alpine + Vite)
# ==============================================================================
FROM node:22-alpine AS frontend-builder

WORKDIR /build/web

COPY web/package.json web/package-lock.json ./
RUN npm install --no-audit --no-fund && npm ci --no-audit --no-fund

COPY web/ ./
RUN npx tsc --noEmit && npm run build

# ==============================================================================
# Stage 2: Minimal Python Runtime (FastAPI + LightGBM + DuckDB + Static UI)
# ==============================================================================
FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MIE_HOST=0.0.0.0 \
    MIE_PORT=8000 \
    MIE_DATA_ROOT=/app/data \
    MIE_CACHE_ROOT=/app/.cache \
    MIE_WEB_DIST_DIR=/app/web/dist

WORKDIR /app

# libgomp1 is required by LightGBM on minimal Debian slim images
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md LICENSE ./
COPY config/ ./config/
COPY src/ ./src/

RUN pip install --no-cache-dir .

COPY --from=frontend-builder /build/web/dist /app/web/dist

RUN groupadd --gid 10001 mie \
    && useradd --uid 10001 --gid 10001 --shell /usr/sbin/nologin --create-home mie \
    && mkdir -p /app/data /app/.cache/logs /app/.cache/runtime \
    && chown -R mie:mie /app

USER mie

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/system/health', timeout=3)"]

CMD ["uvicorn", "api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]

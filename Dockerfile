# ==============================================================================
# Stage 1: Frontend Asset Builder (Node 22 Alpine + Vite)
# Refresh digest with: docker buildx imagetools inspect node:22-alpine
# ==============================================================================
FROM node:22-alpine@sha256:83d923b3c7447fd998cbada9d918d67f64efc7375a104f4ce681f0e8cd496400 AS frontend-builder

WORKDIR /build/web

COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund

COPY web/ ./
RUN npx tsc --noEmit && npm run build

# ==============================================================================
# Stage 2: Minimal Python Runtime (FastAPI + LightGBM + DuckDB + Static UI)
# Refresh digest with: docker buildx imagetools inspect python:3.11.9-slim
# ==============================================================================
FROM python:3.11.9-slim@sha256:8fb099199b9f2d70342674bd9dbccd3ed03a258f26bbd1d556822c6dfc60c317 AS runtime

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
# desktop/ (pure-Python, ~163 KB) is copied only to satisfy pyproject.toml's package declaration;
# pywebview stays excluded in this headless server image because .[desktop] is not installed.
COPY desktop/ ./desktop/
COPY src/ ./src/

RUN pip install --no-cache-dir .

COPY --from=frontend-builder /build/web/dist /app/web/dist

RUN groupadd --gid 10001 mie \
    && useradd --uid 10001 --gid 10001 --shell /usr/sbin/nologin --create-home mie \
    && mkdir -p /app/data /app/.cache/runtime /app/logs \
    && chmod -R a+rX /app \
    && chown -R mie:mie /app/data /app/.cache /app/logs

USER mie

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/system/health', timeout=3)"]

CMD ["uvicorn", "api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]

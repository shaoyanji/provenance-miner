# Build context is the repository root: docker build -f apps/worker/Dockerfile .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY packages/core packages/core
COPY packages/common packages/common
COPY apps/worker apps/worker
RUN pip install ./packages/core ./packages/common ./apps/worker

RUN useradd --system --uid 10001 --no-create-home app \
    && mkdir -p /var/cache/provminer && chown app /var/cache/provminer
USER app

ENV FETCH_CACHE_DIR=/var/cache/provminer
CMD ["python", "-m", "pm_worker"]

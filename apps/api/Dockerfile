# Build context is the repository root: docker build -f apps/api/Dockerfile .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY packages/core packages/core
COPY packages/common packages/common
COPY apps/api apps/api
RUN pip install ./packages/core ./packages/common ./apps/api

RUN useradd --system --uid 10001 --no-create-home app
USER app

WORKDIR /app/apps/api
EXPOSE 8000
CMD ["python", "-m", "pm_api"]

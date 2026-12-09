# syntax=docker/dockerfile:1
FROM python:3.12.16-slim-bookworm AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
RUN groupadd --system app && useradd --system --gid app --home-dir /app --shell /usr/sbin/nologin app

COPY requirements.txt ./
# The pip bundled with the base image has known vulnerabilities (pip-audit, December 2026): upgrade it first.
RUN pip install --upgrade pip==26.3 && pip install -r requirements.txt

# Production image: application code only, runs as a non-root user.
FROM base AS runtime
COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
USER app
CMD ["python", "-m", "app.services", "ingestor"]

# Test image: adds dev tools and the test suite.
FROM base AS dev
COPY requirements-dev.txt ./
RUN pip install -r requirements-dev.txt
COPY . .
USER app
CMD ["python", "-m", "pytest", "-p", "no:cacheprovider"]

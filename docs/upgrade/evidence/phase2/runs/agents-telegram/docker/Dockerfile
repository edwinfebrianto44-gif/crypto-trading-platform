FROM python:3.12.16-slim-bookworm
# Mirrors backend/Dockerfile (same base and pip settings) so the size delta per candidate is comparable.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
RUN groupadd --system app && useradd --system --gid app --home-dir /app --shell /usr/sbin/nologin app
COPY pins.txt pins_no_httpx.txt ./
ARG PINS=pins.txt
ARG EXTRA=""
RUN pip install -r ${PINS} ${EXTRA} && pip freeze --all > /app/freeze.txt
USER app

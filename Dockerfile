# Vetora has no runtime dependencies, so the image is just Python plus the
# package. The base image is pinned to a December 2024 release line to match
# the dependency freeze documented in SECURITY.md.
FROM python:3.12.8-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VETORA_DB=/data/vetora.db \
    VETORA_LOG_FORMAT=json \
    VETORA_LOG_LEVEL=INFO

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir . \
    && useradd --system --home-dir /data vetora \
    && mkdir -p /data \
    && chown vetora:vetora /data

USER vetora
VOLUME ["/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD ["vetora", "health"]

ENTRYPOINT ["vetora"]
CMD ["health"]

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Dependências mínimas para lxml em arm64/amd64 quando necessário
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    && rm -rf /var/lib/apt/lists/*

LABEL org.opencontainers.image.title="Price Watcher BR" \
      org.opencontainers.image.description="Monitor de preços 100% gratuito e self-hosted para e-commerces brasileiros no Linux / CasaOS" \
      org.opencontainers.image.licenses="MIT"

COPY pyproject.toml README.md config.example.yaml ./
COPY src ./src

RUN pip install --no-cache-dir .

RUN useradd -m -u 1000 appuser \
    && mkdir -p /data /config \
    && chown -R appuser:appuser /app /data /config

USER appuser

EXPOSE 8095

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8095/api/health || exit 1

CMD ["price-watcher", "serve"]

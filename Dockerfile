FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /build

RUN pip install --no-cache-dir "uv==0.10.9"
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY app ./app
RUN uv sync --locked --no-dev --no-editable

FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS runtime

RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*

ARG BUILD_DATE=unknown
ARG VCS_REF=unknown
ARG VERSION=0.1.0
LABEL org.opencontainers.image.title="Kitchen Ledger" \
      org.opencontainers.image.description="Touch-first cooking, inventory, cost and nutrition tracker" \
      org.opencontainers.image.source="https://github.com/Hartmannlight/kitchen-ledger" \
      org.opencontainers.image.revision="${VCS_REF}" \
      org.opencontainers.image.created="${BUILD_DATE}" \
      org.opencontainers.image.version="${VERSION}"

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv
RUN groupadd --system kitchen && useradd --system --gid kitchen --create-home kitchen
WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY --chown=kitchen:kitchen app ./app
RUN mkdir -p /app/data/uploads && chown -R kitchen:kitchen /app/data
USER kitchen
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]

FROM runtime AS test
USER root
COPY --from=builder /usr/local/bin/uv /usr/local/bin/uv
COPY --chown=kitchen:kitchen pyproject.toml uv.lock ./
COPY --chown=kitchen:kitchen tests ./tests
RUN uv sync --locked --all-extras --no-editable && chown -R kitchen:kitchen /app /opt/venv
USER kitchen
CMD ["pytest", "-p", "no:cacheprovider"]

FROM runtime AS final

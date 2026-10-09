# Default registry is Docker Hub. CI passes BASE_REGISTRY=public.ecr.aws/docker/library.
# The digest is the multi-arch index and matches any byte-identical copy of this tag.
# Bump: docker buildx imagetools inspect docker.io/library/python:3.12-slim-bookworm
ARG BASE_REGISTRY=docker.io/library
FROM ${BASE_REGISTRY}/python:3.12-slim-bookworm@sha256:34386ef0cb081344d7ec1c103ba398e6e9f64e9ab3a1509accc92a4e24a07258 AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PATH="/home/appuser/.local/bin:${PATH}"

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        libldap-2.5-0 \
        libpq5 \
        libsasl2-2 \
    && rm -rf /var/lib/apt/lists/* \
    && addgroup --system --gid 1000 appuser \
    && adduser --system --uid 1000 --ingroup appuser --home /home/appuser appuser

COPY --chown=appuser:appuser pyproject.toml ./
COPY --chown=appuser:appuser app ./app

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
        libldap2-dev \
        libpq-dev \
        libsasl2-dev \
    && python -m pip install --upgrade pip \
    && python -m pip install . \
    && apt-get purge -y --auto-remove build-essential libldap2-dev libpq-dev libsasl2-dev \
    && rm -rf /var/lib/apt/lists/* /root/.cache

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=10s --retries=3 \
    CMD curl -fsS http://localhost:8000/health || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

# Worker-only packages. This stage must not be the default build target.
FROM runtime AS worker

USER root

RUN apt-get update \
    && apt-get install -y --no-install-recommends openssh-client \
    && rm -rf /var/lib/apt/lists/*

COPY requirements-worker.txt /tmp/requirements-worker.txt

# Drop pip after the install. Its vendored copies fail the image gate, and the worker does not call pip.
RUN python -m pip install --no-cache-dir -r /tmp/requirements-worker.txt \
    && rm -rf /root/.cache /tmp/requirements-worker.txt \
        /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.* \
        /usr/local/lib/python3.12/site-packages/pip \
        /usr/local/lib/python3.12/site-packages/pip-*.dist-info \
        /usr/local/lib/python3.12/ensurepip

USER appuser

# The API healthcheck is inherited from runtime and would probe port 8000.
HEALTHCHECK NONE

CMD ["python", "-m", "app.worker"]

# Plain `docker build` stays the API image. Do not append instructions here.
FROM runtime

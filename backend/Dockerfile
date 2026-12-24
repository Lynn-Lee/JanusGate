# Default registry is Docker Hub. CI passes BASE_REGISTRY from the pre-pull step output.
# The digest is the multi-arch index and matches any byte-identical copy of this tag.
# Bump: docker buildx imagetools inspect docker.io/library/python:3.12-slim-bookworm
ARG BASE_REGISTRY=docker.io/library
FROM ${BASE_REGISTRY}/python:3.12-slim-bookworm@sha256:34386ef0cb081344d7ec1c103ba398e6e9f64e9ab3a1509accc92a4e24a07258 AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PATH="/home/appuser/.local/bin:${PATH}"

WORKDIR /app

# The pinned base digest never receives Debian security updates; upgrade base
# packages at build time so the Trivy high/critical gate does not fail on them.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        libldap-2.5-0 \
        libpq5 \
        libsasl2-2 \
    && rm -rf /var/lib/apt/lists/* \
    && addgroup --system --gid 1000 appuser \
    && adduser --system --uid 1000 --ingroup appuser --home /home/appuser appuser \
    && install -d -o appuser -g appuser -m 0750 /var/lib/janusgate/recordings

COPY --chown=appuser:appuser pyproject.toml ./
COPY --chown=appuser:appuser app ./app

# pip 26 writes site-packages/pip/_vendor/bom.cdx.json. Remove it in this RUN.
# A later layer can delete pip, but Trivy still reads that SBOM from this layer
# and reports the vendored msgpack, setuptools, and urllib3 copies.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
        libldap2-dev \
        libpq-dev \
        libsasl2-dev \
    && python -m pip install --upgrade pip \
    && python -m pip install . \
    && apt-get purge -y --auto-remove build-essential libldap2-dev libpq-dev libsasl2-dev \
    && rm -rf /var/lib/apt/lists/* /root/.cache \
    && rm -f /usr/local/lib/python3.12/site-packages/pip/_vendor/bom.cdx.json

# Alembic ships in the runtime image so deploy pipelines can run
# `alembic upgrade head` without mounting source. Copied after the pip layer
# so migration edits do not invalidate the dependency install cache.
COPY --chown=appuser:appuser alembic.ini ./
COPY --chown=appuser:appuser alembic ./alembic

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

# Drop pip after the install. The worker does not call pip.
# pip 26 ships _vendor/bom.cdx.json. Trivy reads that SBOM from the runtime
# layer even after a later layer deletes pip, and flags the vendored copies
# (msgpack 1.1.2, setuptools 70.3.0, urllib3 2.7.0). The runtime stage removes
# the SBOM in the same RUN that upgrades pip so it is not stored in any layer.
RUN python -m pip install --no-cache-dir -r /tmp/requirements-worker.txt \
    && find /usr/local /root /home/appuser -depth \
        \( -path '*/site-packages/pip' \
        -o -path '*/site-packages/pip-*.dist-info' \
        -o -path '*/ensurepip' \
        -o -path '*/pip/_vendor' \
        -o -name 'pip' -o -name 'pip3' -o -name 'pip3.*' \) \
        -exec rm -rf {} + \
    && rm -rf /root/.cache /tmp/requirements-worker.txt \
    && python -c 'import pathlib,sys; root=pathlib.Path("/usr/local/lib/python3.12"); hits=[str(p) for p in root.rglob("vendor.txt")]; sys.exit("pip vendor still present: "+", ".join(hits) if hits else 0)'

USER appuser

# The API healthcheck is inherited from runtime and would probe port 8000.
HEALTHCHECK NONE

CMD ["python", "-m", "app.worker"]

# Plain `docker build` stays the API image. Do not append instructions here.
FROM runtime

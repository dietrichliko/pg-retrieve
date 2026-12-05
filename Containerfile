# The pg-retrieve service image (docs/spec.md 16).
#
#   podman build -t pg-retrieve .
#   podman run --rm -p 8080:8080 -e PGHOST=... -e PG_RETRIEVE_CONFIG=... pg-retrieve
#
# Two stages: uv installs the locked dependencies and the package into /app/.venv;
# the runtime stage holds only that environment. Nothing site-specific is in the image.

ARG PYTHON_VERSION=3.14

FROM docker.io/library/python:${PYTHON_VERSION}-slim AS build

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv

WORKDIR /src
# dependencies first, in a layer of their own (16.2)
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-editable --extra ldap --no-install-project
COPY LICENSE NOTICE ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable --extra ldap


FROM docker.io/library/python:${PYTHON_VERSION}-slim

ARG VERSION=unknown
ARG REVISION=unknown
LABEL org.opencontainers.image.title="pg-retrieve" \
      org.opencontainers.image.description="Hybrid search over Markdown documents on PostgreSQL" \
      org.opencontainers.image.source="https://github.com/dietrichliko/pg-retrieve" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}"

# ca-certificates (with update-ca-certificates) is part of the base image (16.4)
RUN useradd --uid 10001 --gid 0 --home-dir /app --no-create-home \
        --shell /usr/sbin/nologin pg-retrieve

# owned by root, readable by everyone, writable by no one (16.3)
COPY --from=build /app/.venv /app/.venv

ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt

WORKDIR /app
USER 10001:0
EXPOSE 8080
ENTRYPOINT ["pg-retrieve"]
CMD ["serve"]

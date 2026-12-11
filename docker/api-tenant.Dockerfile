# Tenant API image: projects, inventories, hosts, playbook runs (one database per namespace).
# Self-contained: builds with plain `docker build -f docker/api-tenant.Dockerfile .`
# from the repo root (the build context; the root .dockerignore applies), or with
# docker/docker-bake.hcl (target `tenant`). Each API has its own Dockerfile and
# ships only the packages and the Python dependencies it runs (its pyproject
# dependency group). The other api-*.Dockerfile files repeat the base stages on
# purpose; keep their pins in step (Renovate bumps them together).
#
# What this image copies is checked by tests/unit/test_image_boundaries.py, both
# ways: a package reachable from the API's code, or a migration chain it runs,
# must be copied here, and nothing else may be.
#
# uv installs a standalone CPython 3.12 into /python, so the runtime can be
# distroless: no shell, no package manager, non-root.
FROM ghcr.io/astral-sh/uv:0.11.23 AS uv

FROM debian:trixie-slim AS python
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_INSTALL_DIR=/python \
    UV_PYTHON_PREFERENCE=only-managed \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_FROZEN=1
WORKDIR /app
RUN uv python install 3.12
COPY pyproject.toml uv.lock ./
# The shared dependencies plus this API's group only. Before the source, so code
# changes reuse this layer.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --no-default-groups --group tenant --no-install-project --python 3.12

FROM gcr.io/distroless/cc-debian13:nonroot
# The release this image is (docker-bake.hcl): GlitchTip release, OTel service.version.
ARG APP_VERSION=dev
COPY --from=python /python /python
COPY --from=python /app/.venv /app/.venv
WORKDIR /app
# .dockerignore keeps tests, docs and every dev.env out of the image.
COPY shared /app/shared
COPY tenant /app/tenant
COPY migrations/tenant /app/migrations/tenant
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    APP_VERSION=${APP_VERSION}
# distroless "nonroot", numeric so Kubernetes can verify runAsNonRoot.
USER 65532:65532
EXPOSE 5001
ENTRYPOINT ["python", "-m", "uvicorn"]
CMD ["tenant.wsgi:app", "--host", "0.0.0.0", "--port", "5001"]

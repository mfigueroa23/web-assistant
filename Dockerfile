# Base images pinned as tag@digest. When updating the uv stage, align `version:` of astral-sh/setup-uv in
# .github/workflows (tests/runtime_test.py checks it).
FROM ghcr.io/astral-sh/uv:0.13.7@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 AS uv

# pyyaml, zstandard and websockets publish no wheels for Python 3.15 yet, so they are compiled here. The compiler
# stays in this stage and never reaches the final image.
FROM python:3.15-alpine3.25@sha256:13776e2caf0d34b5e76aedb7cec8682d4912b694e2cfda15ec7391124c1d211b AS build
RUN apk add --no-cache build-base
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

# Same base image as the build stage, so the virtual environment's interpreter links stay valid. Migrations are not
# run here: the Release workflow applies them before deploying.
# Alpine 3.25 ships the busybox, musl and sqlite fixes that Docker Scout knows, so they need no VEX statement.
# Alpine fixes published after the base image, and no pip (its ensurepip wheel included): the API runs from the
# virtual environment and pip only vendors vulnerable msgpack, urllib3 and setuptools. Without the _sqlite3 module
# the sqlite library can never be loaded (the API uses PostgreSQL). The Release workflow never takes
# this stage from the layer cache, so `apk upgrade` always installs the latest Alpine fixes.
FROM python:3.15-alpine3.25@sha256:13776e2caf0d34b5e76aedb7cec8682d4912b694e2cfda15ec7391124c1d211b AS runtime
RUN apk upgrade --no-cache \
 && rm -rf /usr/local/lib/python3.15/site-packages/pip \
           /usr/local/lib/python3.15/site-packages/pip-*.dist-info \
           /usr/local/lib/python3.15/ensurepip \
           /usr/local/bin/pip \
           /usr/local/bin/pip3* \
           /usr/local/lib/python3.15/lib-dynload/_sqlite3*.so \
 && addgroup -S app \
 && adduser -S -G app -H app
# LangSmith tracing is the only caller of orjson, whose unfixed CVEs are accepted in .github/vex.
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    LANGSMITH_TRACING=false
WORKDIR /app
COPY --from=build /app/.venv ./.venv
COPY main.py ./
COPY src ./src
USER app
EXPOSE 8000
CMD ["fastapi", "run", "main.py", "--host", "0.0.0.0", "--port", "8000"]

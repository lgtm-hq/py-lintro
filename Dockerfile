# syntax=docker/dockerfile:1@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# =============================================================================
# Lintro Docker Image (multi-stage)
# =============================================================================
# Stage `tools`: external linting toolchains (Rust, Node/bun, Python tools, …)
# Stage `full` (default): Python application layer on top of tools
#
# Minimal image (no bundled tools): ghcr.io/lgtm-hq/py-lintro-base (--target base)
# AI variant (bundled agent CLIs):  ghcr.io/lgtm-hq/py-lintro-ai   (--target ai)
# =============================================================================

# -----------------------------------------------------------------------------
# Stage: tools — published lintro-tools base image (digest-pinned)
# -----------------------------------------------------------------------------
# Built from docker/tools.Dockerfile and published by docker-tools-publish.yml
# (cosign-signed, SBOM + provenance). Renovate manages the digest bump (#1360).
# yamllint / hadolint: pin is immutable by digest; tag is informational.
FROM ghcr.io/lgtm-hq/lintro-tools:latest@sha256:ce0f223bf8cc08e18c680f322dc03f8fc632324a0caffcdc66ca315389bc2a5a AS tools

# -----------------------------------------------------------------------------
# Stage: full — lintro application (default target)
# -----------------------------------------------------------------------------
FROM tools AS full

LABEL org.opencontainers.image.description="Making Linters Play Nice... Mostly."

ENV PYTHONPATH=/app \
    RUFF_CACHE_DIR=/tmp/.ruff_cache \
    PATH="/usr/local/bin:/opt/cargo/bin:/opt/bun/bin:${PATH}"

WORKDIR /app

COPY pyproject.toml uv.lock package.json /app/
COPY lintro/ /app/lintro/
COPY lintro_build/ /app/lintro_build/
COPY requirements-semgrep.txt /app/requirements-semgrep.txt
COPY scripts/ci/generate-tool-versions.py /app/scripts/ci/generate-tool-versions.py
COPY scripts/ci/generate-builtin-tool-index.py /app/scripts/ci/generate-builtin-tool-index.py
COPY scripts/utils/install-semgrep.sh /app/scripts/utils/install-semgrep.sh
COPY scripts/utils/install-tools.sh /app/scripts/utils/install-tools.sh
COPY scripts/utils/utils.sh /app/scripts/utils/utils.sh

# Regenerate the version artifacts from their sources (#2179): this COPY of
# lintro/ overwrites the tools stage's regenerated artifacts with the build
# context's, so the app layer regenerates for itself. A no-op while the
# artifacts are committed; load-bearing once they stop being committed
# (epic #2176 phase 4).
RUN python3 scripts/ci/generate-tool-versions.py && \
    python3 scripts/ci/generate-builtin-tool-index.py

ARG WITH_AI=false

RUN --mount=type=cache,target=/root/.cache/uv,sharing=locked \
    if [ "$WITH_AI" = "true" ]; then \
      uv sync --dev --extra full --extra tools --extra ai --no-progress; \
    else \
      uv sync --dev --extra full --extra tools --no-progress; \
    fi && (uv cache clean || true)

# Semgrep lives in an isolated venv, not lintro[tools] (#2104). Drop the
# digest-pinned tools image's leftover system copy first — `uv pip uninstall`
# deletes RECORD-listed paths, including any /usr/local/bin/semgrep symlink
# already created — then re-sync from this build's lockfile.
RUN --mount=type=cache,target=/root/.cache/uv,sharing=locked \
    (UV_SYSTEM_PYTHON=1 uv pip uninstall --system semgrep || true) && \
    chmod +x /app/scripts/utils/install-semgrep.sh && \
    /app/scripts/utils/install-semgrep.sh --docker

# New binaries land in docker/tools.Dockerfile, but this app image still
# FROMs a digest-pinned tools image that will not contain them until the
# next published digest. Bridge typos, spectral, buf, import-linter, pylint,
# cppcheck, checkov and trivy here so dogfood and the manifest-vs-image gate
# run them instead of failing with binary_missing. trivy is the binary only,
# pinned and checksum-verified by install-tools.sh: no vulnerability database
# is baked in, and the tool stays opt-in. Also refresh markdownlint from
# this build's version source: uv sync does not replace the older global Bun
# package inherited from the pinned tools image (#3100). commitlint is not
# bridged: the pinned tools image runs it on real Node.js, which resolves the
# preset bundled beside the CLI offline, for root and non-root runs alike
# (#3607, #3619).
RUN chmod +x /app/scripts/utils/install-tools.sh && \
    /app/scripts/utils/install-tools.sh --docker --tools typos,spectral,buf,import-linter,pylint,cppcheck,checkov,trivy,markdownlint && \
    rm -rf /var/lib/apt/lists/*

# Refresh the decoder even while FROM still pins an older tools image.
# CVE-2026-111497 is backported in Debian trixie's 1.1.0-2+deb13u1.
# hadolint ignore=DL3008
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    apt-get update && apt-get install -y --no-install-recommends gosu libbrotli1 && \
    dpkg --compare-versions "$(dpkg-query -W -f='${Version}' libbrotli1)" ge '1.1.0-2+deb13u1' && \
    rm -rf /var/lib/apt/lists/* && \
    gosu nobody true

COPY scripts/docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh

RUN getent group tools >/dev/null || groupadd -r tools && \
    id -u lintro >/dev/null 2>&1 || useradd -m -G tools lintro && \
    mkdir -p /code /opt/uv-tools && \
    chgrp -R tools /opt/semgrep-venv /opt/uv-tools && \
    chmod -R g+rwX /opt/semgrep-venv /opt/uv-tools && \
    chmod -R a+rX /opt/semgrep-venv /opt/uv-tools && \
    chown -R lintro:lintro /app /code

# Minimal cross-ecosystem smoke check. Comprehensive manifest-vs-image tool
# verification now runs in CI against this image
# (scripts/ci/verify-image-manifest-tools.sh, wired into docker-ci.yml, #1511),
# so the exhaustive hand-maintained per-tool --version list that used to live
# here is reduced to a representative smoke. That hand-maintained list was the
# exact edit that got forgotten for pip-audit (#1505); the manifest-driven gate
# self-updates as manifest entries change, no per-tool edit to forget. The full
# tool set is still enforced at tools-image build time in docker/tools.Dockerfile.
RUN echo "Smoke-testing tool stack..." && \
    ruff --version && prettier --version && rustfmt --version && \
    shellcheck --version && semgrep --version && typos --version && \
    spectral --version && \
    echo "Tool stack smoke check passed."

HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD ["/app/.venv/bin/python", "-m", "lintro", "--version"]

# Minimal non-root smoke: confirm the gosu privilege drop works and the tools
# group can execute the permission-sensitive toolchains under /opt/bun,
# /opt/cargo and /opt/uv-tools. The CI manifest gate runs as root, so it would
# not catch a non-root permission regression on these dirs — this stays as a
# targeted smoke. checkov belongs here because it joins semgrep as a tool whose
# shim on PATH and whose interpreter live in different trees (/usr/local/bin and
# its uv-tool venv under /opt/uv-tools), so root being able to run it says
# nothing about `lintro`.
#
# node must be real Node.js (#3619): Bun as node auto-installs packages at lint
# time, and a non-root run reaches bun's raw commitlint link first (#3607).
RUN echo "Smoke-testing tools as non-root user..." && \
    node -e 'process.exit(process.versions.bun ? 1 : 0)' && \
    gosu lintro prettier --version && \
    gosu lintro cargo clippy --version && \
    gosu lintro semgrep --version && \
    gosu lintro checkov --version && \
    gosu lintro commitlint --version && \
    echo "Non-root tool smoke check passed."

# No USER directive: the container starts as root so entrypoint.sh can detect
# the UID/GID that owns the mounted /code volume and drop privileges to it via
# gosu. This lets auto-install write node_modules into the volume without
# consumers passing --user. See scripts/docker/entrypoint.sh.
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["--help"]

# -----------------------------------------------------------------------------
# Stage: base — minimal runtime without external toolchains
# -----------------------------------------------------------------------------
FROM python:3.15-slim@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f AS base

LABEL org.opencontainers.image.description="Lintro base image (no external tools); GHCR package py-lintro-base"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    UV_SYSTEM_PYTHON=1

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# This stage does not FROM `tools`, so it must prove its own base seeds a safe
# pip: `python -m venv` installs CPython's bundled ensurepip wheel, which ships
# its own private CA bundle. Probe a throwaway venv from its own interpreter and
# require pip >= 26.2.2 (the release that drops the compromised root) before
# installing anything.
RUN python3 -m venv /tmp/lintro-seed-check && \
    /tmp/lintro-seed-check/bin/python -c 'import pip; from pip._vendor.packaging.version import Version; assert Version(pip.__version__) >= Version("26.2.2"), pip.__version__' && \
    rm -rf /tmp/lintro-seed-check

WORKDIR /app

# hadolint ignore=DL3008
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    libbrotli1 \
    gosu && \
    dpkg --compare-versions "$(dpkg-query -W -f='${Version}' libbrotli1)" ge '1.1.0-2+deb13u1' && \
    gosu nobody true && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

COPY --from=tools /usr/local/bin/uv /usr/local/bin/uv

COPY pyproject.toml uv.lock package.json /app/
COPY lintro/ /app/lintro/
# The in-tree PEP 517 backend and its generator inputs (#2180): uv sync
# builds lintro from /app, which regenerates the derived version artifacts.
COPY lintro_build/ /app/lintro_build/
COPY requirements-semgrep.txt /app/requirements-semgrep.txt

RUN uv sync --no-dev --no-progress && (uv cache clean || true)

COPY scripts/docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh

RUN useradd -m lintro && \
    mkdir -p /code && \
    chown -R lintro:lintro /app /code

HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD ["/app/.venv/bin/python", "-m", "lintro", "--version"]

# No USER directive: the container starts as root so entrypoint.sh can detect
# the UID/GID that owns the mounted /code volume and drop privileges to it via
# gosu (installed above). See scripts/docker/entrypoint.sh.
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["--help"]

# -----------------------------------------------------------------------------
# Stage: aitools — published lintro-ai-tools base image (digest-pinned)
# -----------------------------------------------------------------------------
# Built from docker/ai-tools.Dockerfile and published by
# docker-ai-tools-publish.yml (cosign-signed, SBOM + provenance). Renovate
# manages the digest bump. Only the `ai` target below depends on this stage, so
# `--target base` / `--target full` builds never pull it.
# yamllint / hadolint: pin is immutable by digest; tag is informational.
FROM ghcr.io/lgtm-hq/lintro-ai-tools:latest@sha256:71a05b49d20d046bbbbad8964fbfac2c6efc886e603f6eaafd6506f1e80a7365 AS aitools

# -----------------------------------------------------------------------------
# Stage: ai — full image plus the agent CLIs `--transport cli` drives
# -----------------------------------------------------------------------------
FROM full AS ai

LABEL org.opencontainers.image.description="Lintro with bundled AI agent CLIs; GHCR package py-lintro-ai"

# One directory holds the bundled Node.js runtime, the npm-global claude/codex
# trees, the Cursor agent release and the launcher shims — see
# scripts/utils/install-ai-tools.sh for the layout. Only /opt/ai-tools/bin goes
# on PATH, so `node` keeps resolving to bun for the lint toolchain.
COPY --from=aitools /opt/ai-tools /opt/ai-tools

ENV PATH="/opt/ai-tools/bin:${PATH}"

# The `full` stage syncs without the `ai` extra so the lint-only image does not
# carry the provider SDKs; add them here for the API transports. `cursor` is
# its own opt-in extra (#3253): wheels-only, with a bundled native bridge. The
# chown mirrors `full`'s, which runs before these newly written .venv files
# exist.
RUN --mount=type=cache,target=/root/.cache/uv,sharing=locked \
    uv sync --dev --extra full --extra tools --extra ai --extra cursor \
      --no-progress && \
    (uv cache clean || true) && \
    chown -R lintro:lintro /app

# Mirrors the non-root smoke in `full`: the entrypoint drops privileges to the
# UID owning the mounted volume, so a root-only-readable CLI tree would break
# every real review while passing a root-run check.
RUN echo "Smoke-testing AI agent CLIs..." && \
    claude --version && codex --version && agent --version && \
    gosu lintro claude --version && \
    gosu lintro codex --version && \
    gosu lintro agent --version && \
    echo "AI CLI smoke check passed."

# Cursor's API transport (#3253) spawns the SDK's bundled bridge, a vendored
# node runtime, as whatever user lintro runs as. Import the SDK and require the
# bridge runtime to be executable as `lintro`, not just as root. The vendored
# path is private to cursor-sdk; a layout change fails here, loudly, on the
# Renovate PR that brings it.
RUN gosu lintro /app/.venv/bin/python -c "import cursor_sdk, os, pathlib; \
node = pathlib.Path(cursor_sdk.__file__).parent / '_vendor/bridge/bin/node'; \
assert os.access(node, os.X_OK), f'{node} is not executable as lintro'" && \
    echo "Cursor SDK smoke check passed."

# This stage is the only place `full` and `ai` are installed together, so it is
# the only place the `docstring_parser` module collision can reappear (#2378).
# pydoclint fails to import when upstream `docstring-parser` shadows
# `docstring-parser-fork`, and `lintro chk` would report that as a skip rather
# than an error - so assert the import here, where it fails the build loudly.
RUN echo "Smoke-testing the combined full+ai Python environment..." && \
    /app/.venv/bin/pydoclint --version && \
    /app/.venv/bin/python -c "import anthropic.lib.tools, docstring_parser" && \
    echo "Combined full+ai smoke check passed."

# ENTRYPOINT, CMD and HEALTHCHECK are inherited from `full`.

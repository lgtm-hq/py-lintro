# syntax=docker/dockerfile:1@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# =============================================================================
# Lintro Tools Base Image
# =============================================================================
# Pre-built external linting toolchains (Rust, Node.js, bun, ~40 linter
# binaries).
# Published as ghcr.io/lgtm-hq/lintro-tools by
# .github/workflows/docker-tools-publish.yml (weekly maintenance rebuilds) and
# .github/workflows/docker-tools-candidate.yml (Renovate tool-version bumps).
#
# Once the first image is published, the root Dockerfile will consume it via
# a digest-pinned FROM so the slow, rarely-changing tools layer stays off the
# per-PR build path. Renovate manages the digest bump (native Docker digest
# support — see renovate.json).
#
# Build context is the repository root:
#   docker build -f docker/tools.Dockerfile .
#
# Tool versions come from lintro/_tool_versions.py via
# scripts/utils/install-tools.sh — this file mirrors the `tools` stage in the
# root Dockerfile until the FROM flip lands (see issue #1360).
# =============================================================================

FROM python:3.15-slim@sha256:41ffdbb4535cfbbf0217721cee1e491b961b3e72f2bd53b5504317a11f3ad381 AS tools

ARG BUN_VERSION=1.4.5
ARG UV_VERSION=0.13.14
ARG PIP_VERSION=26.2.2
ARG GO_VERSION=1.27.5
# Node.js runs the Node-based linters; bun only installs them (#3619). The
# hashes are the linux .tar.gz entries of the release's SHASUMS256.txt, taken
# after verifying its signature with the Node.js release keys. Renovate bumps
# NODE_VERSION alone (it cannot compute hashes), so a bump fails the build in
# scripts/utils/install-node.sh until both hashes are updated by hand.
ARG NODE_VERSION=26.15.0
ARG NODE_SHA256_X64=a531f5c08156828506cb0db029ef0ed4c4411482a2961763bcb1408ff2dbc0c0
ARG NODE_SHA256_ARM64=7fee839b2ac4e5f1ed4cf56c2e484b317e9ca8e06b7829fa10ba465a98251e67

LABEL maintainer="lgtm-hq"
LABEL org.opencontainers.image.source="https://github.com/lgtm-hq/py-lintro"
LABEL org.opencontainers.image.description="Pre-built tools layer for lintro"
LABEL org.opencontainers.image.licenses="MIT"

# LINTRO_TOOLS_IMAGE marks the image whose whole point is carrying every
# wrapped tool: the integration suite fails instead of skipping when one of
# them is missing here (#465). The name is defined in Python as
# tests/integration/_tools.py::TOOLS_IMAGE_ENV and repeated in
# docker-compose.yml; tests/unit/test_workflow_wiring.py pins all three.
ENV LINTRO_TOOLS_IMAGE=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_SYSTEM_PYTHON=1 \
    BUN_INSTALL="/opt/bun" \
    CARGO_HOME="/opt/cargo" \
    RUSTUP_HOME="/opt/rustup" \
    GOTOOLCHAIN=local \
    PATH="/usr/local/go/bin:/usr/local/bin:/opt/cargo/bin:/opt/bun/bin:${PATH}"

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

WORKDIR /app

# The Debian trixie backport fixes CVE-2026-111497 without changing SONAME.
# Refresh an inherited libbrotli1 and fail closed if the mirror lacks the fix.
# hadolint ignore=DL3008
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    libbrotli1 \
    build-essential \
    cppcheck \
    git \
    libssl-dev \
    pkg-config \
    unzip \
    jq && \
    dpkg --compare-versions "$(dpkg-query -W -f='${Version}' libbrotli1)" ge '1.1.0-2+deb13u1' && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

# Real Node.js is `node` on PATH. Bun used to be linked as `node`, and Bun
# auto-installs a module it cannot resolve from the registry at run time, so
# tools resolving a preset or plugin from the linted repository downloaded
# packages while linting (#3619). Only `node` is linked: npm and npx stay
# inside /opt/node.
COPY scripts/utils/install-node.sh /tmp/install-node.sh
RUN NODE_VERSION="${NODE_VERSION}" \
    NODE_SHA256_X64="${NODE_SHA256_X64}" \
    NODE_SHA256_ARM64="${NODE_SHA256_ARM64}" \
    bash /tmp/install-node.sh && \
    rm -f /tmp/install-node.sh

# Release downloads retry transient transport errors (e.g. curl 92, an HTTP/2
# stream reset): one dropped connection on a single platform otherwise fails the
# whole multi-arch candidate build and leaves a merged PR without a candidate
# (#2946). Checksum verification still guards every artifact.
# hadolint ignore=DL3003,SC2086
RUN --mount=type=cache,target=/root/.cache/bun,sharing=locked \
    ARCH=$(uname -m) && \
    if [ "$ARCH" = "x86_64" ]; then BUN_ARCH="x64"; \
    elif [ "$ARCH" = "aarch64" ]; then BUN_ARCH="aarch64"; \
    else echo "Unsupported arch: $ARCH" && exit 1; fi && \
    BUN_ZIP="bun-linux-${BUN_ARCH}.zip" && \
    BUN_URL="https://github.com/oven-sh/bun/releases/download/bun-v${BUN_VERSION}/${BUN_ZIP}" && \
    CHECKSUM_URL="https://github.com/oven-sh/bun/releases/download/bun-v${BUN_VERSION}/SHASUMS256.txt" && \
    curl -fsSL --retry 5 --retry-all-errors --retry-delay 2 "$BUN_URL" -o "/tmp/${BUN_ZIP}" && \
    curl -fsSL --retry 5 --retry-all-errors --retry-delay 2 "$CHECKSUM_URL" -o /tmp/SHASUMS256.txt && \
    cd /tmp && grep "${BUN_ZIP}" SHASUMS256.txt | sha256sum -c - && \
    unzip -q "${BUN_ZIP}" && \
    mv "bun-linux-${BUN_ARCH}/bun" /usr/local/bin/bun && \
    chmod +x /usr/local/bin/bun && \
    ln -sf /usr/local/bin/bun /usr/local/bin/bunx && \
    rm -rf /tmp/bun* /tmp/SHASUMS256.txt

# hadolint ignore=DL3003,SC2086
RUN ARCH=$(uname -m) && \
    if [ "$ARCH" = "x86_64" ]; then UV_ARCH="x86_64"; \
    elif [ "$ARCH" = "aarch64" ]; then UV_ARCH="aarch64"; \
    else echo "Unsupported arch: $ARCH" && exit 1; fi && \
    UV_TAR="uv-${UV_ARCH}-unknown-linux-gnu.tar.gz" && \
    UV_URL="https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/${UV_TAR}" && \
    CHECKSUM_URL="https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/${UV_TAR}.sha256" && \
    curl -fsSL --retry 5 --retry-all-errors --retry-delay 2 "$UV_URL" -o "/tmp/${UV_TAR}" && \
    curl -fsSL --retry 5 --retry-all-errors --retry-delay 2 "$CHECKSUM_URL" -o "/tmp/${UV_TAR}.sha256" && \
    cd /tmp && sha256sum -c "${UV_TAR}.sha256" && \
    tar -xzf "${UV_TAR}" && \
    mv "uv-${UV_ARCH}-unknown-linux-gnu/uv" /usr/local/bin/uv && \
    chmod +x /usr/local/bin/uv && \
    rm -rf /tmp/uv*

# The Python base ships pip's private CA bundle. Updating the application
# trust store does not replace that copy; pip 26.2.2 removes the compromised root.
RUN uv pip install --system --no-deps "pip==${PIP_VERSION}"

# The system pip above never reaches a fresh venv: `python -m venv` seeds pip
# from CPython's bundled ensurepip wheel, which carries its own private CA
# bundle. Prove the base image seeds a patched pip (>= 26.2.2) by probing a
# throwaway venv from its own interpreter.
RUN python3 -m venv /tmp/lintro-seed-check && \
    /tmp/lintro-seed-check/bin/python -c 'import pip; from pip._vendor.packaging.version import Version; assert Version(pip.__version__) >= Version("26.2.2"), pip.__version__' && \
    rm -rf /tmp/lintro-seed-check

# Bundle a pinned Go toolchain so Go-based linters (e.g. golangci-lint) have a
# working compiler. GOTOOLCHAIN=local (set above) keeps this toolchain
# authoritative — Go never auto-downloads a different version at runtime.
# Multi-arch with SHA256 verification, mirroring the bun/uv blocks. The
# checksum is fetched from the vendor sibling ".sha256" so Renovate only needs
# to bump GO_VERSION (no hand-maintained hashes to drift).
# hadolint ignore=SC2086
RUN ARCH=$(uname -m) && \
    if [ "$ARCH" = "x86_64" ]; then GO_ARCH="amd64"; \
    elif [ "$ARCH" = "aarch64" ]; then GO_ARCH="arm64"; \
    else echo "Unsupported arch: $ARCH" && exit 1; fi && \
    GO_TAR="go${GO_VERSION}.linux-${GO_ARCH}.tar.gz" && \
    GO_URL="https://dl.google.com/go/${GO_TAR}" && \
    curl -fsSL --retry 5 --retry-all-errors --retry-delay 2 "$GO_URL" -o "/tmp/${GO_TAR}" && \
    curl -fsSL --retry 5 --retry-all-errors --retry-delay 2 "${GO_URL}.sha256" -o "/tmp/${GO_TAR}.sha256" && \
    echo "$(cat /tmp/${GO_TAR}.sha256)  /tmp/${GO_TAR}" | sha256sum -c - && \
    tar -C /usr/local -xzf "/tmp/${GO_TAR}" && \
    rm -rf /tmp/go*

COPY lintro/ /app/lintro/
COPY lintro_build/ /app/lintro_build/
COPY scripts/ /app/scripts/
COPY package.json /app/package.json
COPY pyproject.toml /app/pyproject.toml
COPY requirements-semgrep.txt /app/requirements-semgrep.txt

# Regenerate the version artifacts from their sources so the image build is
# self-contained (#2179): install-tools.sh hard-imports
# lintro._generated_versions with no fallback. A no-op while the artifacts
# are committed (regeneration reproduces identical bytes); load-bearing once
# they stop being committed (epic #2176 phase 4).
RUN python3 scripts/ci/generate-tool-versions.py && \
    python3 scripts/ci/generate-builtin-tool-index.py

# The upstream Gitleaks release embeds Go 1.24.11 and vulnerable archive/crypto
# dependencies. Build its unchanged, checksum-verified module through our locked
# security closure using the pinned compiler and upstream regex/version flags.
# Fail closed if the canonical tool pin and reviewed closure diverge. Dependency
# updates belong in the committed go.mod/go.sum, never a floating build-time get.
# Install before install-tools.sh so its existing-binary path retains this copy.
# DL3062 cannot see the exact versions and checksums in our readonly module lock.
# hadolint ignore=DL3062
RUN --mount=type=cache,target=/root/.cache/go-build,sharing=locked \
    --mount=type=cache,target=/root/go/pkg/mod,sharing=locked \
    GITLEAKS_VERSION=$(python3 -c "import runpy; m = runpy.run_path('lintro/_tool_versions.py'); print(m['get_tool_version']('gitleaks'))") && \
    export GOTOOLCHAIN=local CGO_ENABLED=0 GOSUMDB=sum.golang.org \
    GOPROXY=https://proxy.golang.org GOBIN=/usr/local/bin GOWORK=off \
    GONOSUMDB='' GONOPROXY='' GOPRIVATE='' && \
    test "$(go -C /app/scripts/utils/gitleaks list -mod=readonly -m -f '{{.Version}}' github.com/zricethezav/gitleaks/v8)" = "v${GITLEAKS_VERSION}" && \
    go -C /app/scripts/utils/gitleaks list -mod=readonly -deps -tags gore2regex \
    github.com/zricethezav/gitleaks/v8 | python3 scripts/utils/gitleaks/verify_imports.py && \
    go -C /app/scripts/utils/gitleaks install -mod=readonly -trimpath -tags gore2regex \
    -ldflags "-s -w -X=github.com/zricethezav/gitleaks/v8/version.Version=${GITLEAKS_VERSION}" \
    github.com/zricethezav/gitleaks/v8 && \
    go version -m /usr/local/bin/gitleaks | grep -Fx "/usr/local/bin/gitleaks: go${GO_VERSION}" && \
    test "$(gitleaks version)" = "${GITLEAKS_VERSION}"

RUN groupadd -r tools && \
    mkdir -p /opt/bun /opt/cargo /opt/rustup /opt/uv-tools

# Keep rustup's bundled HTML doc trees (rust-docs component) out of the
# image: generated Rust API docs have no runtime use here, they add tens of
# thousands of small files per toolchain, and Trivy's secret scanner walked
# them until it hit its timeout (#1703). install-tools.sh installs the
# rustc pin with --profile minimal (no rust-docs; clippy/rustfmt added
# explicitly). Do not rustup-default "stable" afterwards — that floats
# rustc to whatever stable is today and fails verify-manifest on main
# (#2139, #2220). Strip any leftover share/doc trees in the same layer
# so they never reach the committed image.
RUN --mount=type=cache,target=/opt/cargo/registry,sharing=locked \
    --mount=type=cache,target=/opt/cargo/git,sharing=locked \
    --mount=type=cache,target=/root/.cache/uv,sharing=locked \
    find /app/scripts -type f -name "*.sh" -exec chmod +x {} \; && \
    /app/scripts/utils/install-tools.sh --docker && \
    rm -rf /opt/rustup/toolchains/*/share/doc

RUN chgrp -R tools /opt/cargo /opt/rustup /opt/bun /opt/semgrep-venv /opt/uv-tools && \
    chmod -R g+rwX /opt/cargo /opt/rustup /opt/bun /opt/semgrep-venv /opt/uv-tools && \
    chmod -R a+rX /opt/cargo /opt/rustup /opt/bun /opt/semgrep-venv /opt/uv-tools

RUN echo "=== Verifying all tools ===" && \
    bun --version && uv --version && go version && \
    test "$(node --version)" = "v${NODE_VERSION}" && \
    test -z "$(node -p 'process.versions.bun || ""')" && \
    cargo --version && rustc --version && \
    rustfmt --version && cargo clippy --version && cargo audit --version && \
    cargo deny --version && actionlint --version && bandit --version && \
    black --version && buf --version && commitlint --version && \
    cppcheck --version && checkov --version && gitleaks version && \
    golangci-lint version && \
    hadolint --version && \
    markdownlint-cli2 --version && mypy --version && osv-scanner --version && \
    oxfmt --version && oxlint --version && prettier --version && \
    pydoclint --version && pylint --version && ruff --version && \
    semgrep --version && \
    pip-audit --version && lint-imports --version && \
    shellcheck --version && shfmt --version && spectral --version && \
    sqlfluff --version && \
    dotenv-linter --version && \
    stylelint --version && \
    taplo --version && tsc --version && astro --version && \
    svelte-check --version && vue-tsc --version && yamllint --version && \
    vale --version && typos --version && \
    echo "=== All tools verified! ==="

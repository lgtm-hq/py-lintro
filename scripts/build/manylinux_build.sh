#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Purpose: Sync and compile the Linux binary inside the manylinux builder container (#3622).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../utils/utils.sh disable=SC1091
source "$SCRIPT_DIR/../utils/utils.sh"

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" || $# -lt 1 ]]; then
	cat <<'EOF'
Sync and compile the Linux binary inside the manylinux builder container.

Usage: manylinux_build.sh <x86_64|arm64>

Runs inside the builder image started by build_linux_in_manylinux.sh, with
the checkout mounted at /src. Not meant to run on a host.

Environment:
  BUILDER_PYTHON  Interpreter the binary embeds (from glibc_floor.py).
  HOST_UID        Owner the checkout is handed back to on exit.
  HOST_GID        Group the checkout is handed back to on exit.
EOF
	[[ "${1:-}" == "--help" || "${1:-}" == "-h" ]] && exit 0
	exit 2
fi

NUITKA_ARCH="$1"
: "${BUILDER_PYTHON:?BUILDER_PYTHON must be set}"
: "${HOST_UID:?HOST_UID must be set}"
: "${HOST_GID:?HOST_GID must be set}"

# The container runs as root, so everything it writes under /src is root's.
# Hand the checkout back on every exit, or the host's finalize step cannot
# rename the binary and the next checkout cannot clean the workspace.
# shellcheck disable=SC2329 # Invoked via the EXIT trap below.
restore_ownership() {
	chown -R "$HOST_UID:$HOST_GID" /src || log_warning "Could not restore /src ownership"
}
trap restore_ownership EXIT

# Nuitka links libpython statically; manylinux ships the static library
# packed so that wheels built in the image cannot link it by accident.
tar -C /opt/_internal -xf /opt/_internal/static-libs-for-embedding-only.tar.xz

# The mount is owned by the host user, not root; without this, any git call
# the build makes would refuse the repository as dubiously owned.
if command -v git >/dev/null 2>&1; then
	git config --global --add safe.directory /src
fi

# The environment lives outside the mount: a .venv under /src would be the
# host's, built against a different glibc. UV_PYTHON pins the builder's
# interpreter for both commands and UV_PYTHON_DOWNLOADS=never stops uv from
# fetching a python-build-standalone runtime instead.
export PATH="/opt/lintro-uv:$PATH"
export UV_PROJECT_ENVIRONMENT=/opt/lintro-build-venv
export UV_CACHE_DIR=/tmp/uv-cache
export UV_PYTHON="$BUILDER_PYTHON"
export UV_PYTHON_DOWNLOADS=never
export UV_LINK_MODE=copy

# #1897/#2577: kept in lockstep with the macOS job - binary builds never
# install the dev test stack, and always the `mcp` extra. `uv run` re-syncs,
# so it carries the same flags.
uv sync --group build --extra mcp --no-default-groups
uv run --no-default-groups --extra mcp python scripts/build/build_linux.py \
	--arch "$NUITKA_ARCH" \
	--skip-verify

#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Purpose: Build the Linux release binary inside the manylinux builder image (#3622).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../utils/utils.sh disable=SC1091
source "$SCRIPT_DIR/../utils/utils.sh"

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" || $# -lt 1 ]]; then
	cat <<'EOF'
Build the Linux release binary inside the manylinux builder image.

Usage: build_linux_in_manylinux.sh <x64|arm64>

Runs on the release runner (the host). Pulls the digest-pinned builder image
that scripts/build/glibc_floor.py names for the architecture, mounts the
checkout at /src and the host's pinned uv binary read-only, and runs
scripts/build/manylinux_build.sh inside it. The binary lands where the host
build used to put it, dist/nuitka/lintro, owned by the calling user.

Only the compile runs in the container. harden-runner, the memory sampler,
the release-asset reuse check, the verify and smoke steps and the provenance
attestation stay on the host, around this one step.

Refuses to run when the checkout holds a .venv: the container syncs its own
environment outside the mount, and a host-created one must never reach it.
EOF
	[[ "${1:-}" == "--help" || "${1:-}" == "-h" ]] && exit 0
	exit 2
fi

ARCH="$1"
case "$ARCH" in
x64) NUITKA_ARCH="x86_64" ;;
arm64) NUITKA_ARCH="arm64" ;;
*)
	log_error "Unknown architecture: $ARCH (expected x64 or arm64)"
	exit 2
	;;
esac

REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

if [[ -e "$REPO_ROOT/.venv" ]]; then
	log_error "Refusing to build: $REPO_ROOT/.venv exists and would be mounted into the builder"
	exit 1
fi

if ! UV_BIN="$(command -v uv)"; then
	log_error "uv not found on PATH (the host's pinned uv is mounted into the builder)"
	exit 1
fi

IMAGE="$(python3 "$SCRIPT_DIR/glibc_floor.py" show builder-image --arch "$ARCH")"
BUILDER_PYTHON="$(python3 "$SCRIPT_DIR/glibc_floor.py" show builder-python)"

log_info "Builder image: $IMAGE"
docker_pull_with_retry "$IMAGE"

docker run --rm --init \
	--volume "$REPO_ROOT:/src" \
	--volume "$UV_BIN:/opt/lintro-uv/uv:ro" \
	--workdir /src \
	--env "HOST_UID=$(id -u)" \
	--env "HOST_GID=$(id -g)" \
	--env "BUILDER_PYTHON=$BUILDER_PYTHON" \
	--env PYTHONUNBUFFERED=1 \
	"$IMAGE" \
	bash /src/scripts/build/manylinux_build.sh "$NUITKA_ARCH"

#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Purpose: Smoke-test a Linux release binary on a distribution at the glibc floor (#3622).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../utils/utils.sh disable=SC1091
source "$SCRIPT_DIR/../utils/utils.sh"

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" || $# -lt 1 ]]; then
	cat <<'EOF'
Smoke-test a Linux release binary on a distribution at the glibc floor.

Usage: smoke_floor_distro.sh <binary-path>

Pulls the floor image scripts/build/glibc_floor.py names, checks that its
glibc really is the stated floor, then runs the binary inside it:

  1. lintro --version
  2. scripts/ci/smoke-test-binary.py: list-tools, config and a real
     `check --output-format json` on a sample tree that must reach tool
     execution
  3. scripts/build/drive_mcp_round_trip.py: an MCP initialize + tools/list
     round trip over stdio, which imports the bundled MCP SDK

Steps 2 and 3 are the host-side drivers the verify step already uses; they
reach the binary through floor_distro_lintro.sh, which runs each invocation
in the floor container.
EOF
	[[ "${1:-}" == "--help" || "${1:-}" == "-h" ]] && exit 0
	exit 2
fi

if [[ ! -f "$1" ]]; then
	log_error "Binary not found: $1"
	exit 1
fi
BINARY="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

FLOOR_GLIBC="$(python3 "$SCRIPT_DIR/glibc_floor.py" show glibc)"
FLOOR_IMAGE="$(python3 "$SCRIPT_DIR/glibc_floor.py" show floor-image)"

log_info "Floor image: $FLOOR_IMAGE"
docker_pull_with_retry "$FLOOR_IMAGE"

# A floor image that drifted to a newer glibc would make this smoke prove
# nothing, so the image has to report exactly the stated floor. awk reads
# all of ldd's output: `head -n 1` would close the pipe early, and under
# pipefail docker's "write /dev/stdout: broken pipe" then fails the step.
IMAGE_GLIBC="$(docker run --rm "$FLOOR_IMAGE" ldd --version | awk 'NR == 1 {print $NF}')"
if [[ "$IMAGE_GLIBC" != "$FLOOR_GLIBC" ]]; then
	log_error "Floor image reports glibc ${IMAGE_GLIBC}, expected ${FLOOR_GLIBC}"
	exit 1
fi
log_success "Floor image runs glibc ${IMAGE_GLIBC}"

# Everything the drivers create (their temp workspaces, the onefile
# extraction, lintro's caches) lives under one directory that is mounted at
# the same path in the container, so paths mean the same thing on both sides.
WORK_ROOT="$(mktemp -d)"
trap 'rm -rf "$WORK_ROOT"' EXIT
mkdir -p "$WORK_ROOT/tmp" "$WORK_ROOT/home"

export FLOOR_IMAGE
export FLOOR_BINARY="$BINARY"
export FLOOR_WORK_ROOT="$WORK_ROOT"
export TMPDIR="$WORK_ROOT/tmp"
WRAPPER="$SCRIPT_DIR/floor_distro_lintro.sh"

cd "$WORK_ROOT"
"$WRAPPER" --version
python3 "$REPO_ROOT/scripts/ci/smoke-test-binary.py" "$WRAPPER"
python3 "$SCRIPT_DIR/drive_mcp_round_trip.py" "$WRAPPER"
log_success "Binary runs on glibc ${FLOOR_GLIBC}"

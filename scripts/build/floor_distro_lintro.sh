#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Purpose: Run the binary under test inside the glibc floor container, as if it were local (#3622).

set -euo pipefail

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
	cat <<'EOF'
Run the binary under test inside the glibc floor container.

Usage: floor_distro_lintro.sh <lintro arguments>...

Stands in for the lintro binary in the host-side drivers that
smoke_floor_distro.sh runs, so they exercise the binary on the floor distro
without a Python of their own there. Every other argument goes to lintro;
stdin, stdout, stderr and the exit status pass through. --help and -h print
this text instead (no driver passes them).

Environment (set by smoke_floor_distro.sh):
  FLOOR_IMAGE      Floor container image.
  FLOOR_BINARY     Absolute path of the binary under test.
  FLOOR_WORK_ROOT  Directory mounted at the same path in the container; the
                   working directory is kept when it lies inside it.
  TMPDIR           Passed through, so the onefile extraction lands in the
                   mounted directory.
EOF
	exit 0
fi

: "${FLOOR_IMAGE:?FLOOR_IMAGE must be set}"
: "${FLOOR_BINARY:?FLOOR_BINARY must be set}"
: "${FLOOR_WORK_ROOT:?FLOOR_WORK_ROOT must be set}"

WORKDIR="$PWD"
case "$WORKDIR" in
"$FLOOR_WORK_ROOT" | "$FLOOR_WORK_ROOT"/*) ;;
*) WORKDIR="$FLOOR_WORK_ROOT" ;;
esac

# --user keeps every file the binary writes owned by the runner user, so the
# drivers can clean up their temp directories afterwards.
exec docker run --rm --interactive --init \
	--user "$(id -u):$(id -g)" \
	--volume "$FLOOR_BINARY:/opt/lintro/lintro:ro" \
	--volume "$FLOOR_WORK_ROOT:$FLOOR_WORK_ROOT" \
	--workdir "$WORKDIR" \
	--env "HOME=$FLOOR_WORK_ROOT/home" \
	--env "TMPDIR=${TMPDIR:-$FLOOR_WORK_ROOT/tmp}" \
	--env LINTRO_GLOBAL_CONFIG \
	"$FLOOR_IMAGE" \
	/opt/lintro/lintro "$@"

#!/usr/bin/env bash
# test_launcher.sh
# Run the npm launcher's unit tests (npm/lintro/test, bun's built-in runner).
# The launcher's platform resolution, exec-bit repair and C library check are
# pure JavaScript, so no binary, install or network access is needed.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
	cat <<'EOF'
Run the lintro npm launcher's unit tests.

Usage: test_launcher.sh

Runs `bun test npm/lintro` from the repository root. Requires bun on PATH.
Exits non-zero when any test fails or bun is missing.
EOF
	exit 0
fi

if ! command -v bun >/dev/null 2>&1; then
	echo "::error::bun is not on PATH; install it to run the npm launcher tests" >&2
	exit 1
fi

cd "$REPO_ROOT"
bun --version
bun test npm/lintro

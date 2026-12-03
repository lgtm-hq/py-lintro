#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Prepare Python in the Node-only Pages runner without changing a caller's venv.
set -euo pipefail

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
	echo "Usage: $0 [--help]"
	echo "Build the production site with an isolated Python/uv environment."
	exit 0
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "${SCRIPT_DIR}/../../.." && pwd)"
BUILD_ENV="$(mktemp -d "${TMPDIR:-/tmp}/lintro-pages.XXXXXX")"
trap 'rm -rf "${BUILD_ENV}"' EXIT

# The hosted runner provides Python; bootstrap uv before using uv for project work.
# Read the existing canonical pin instead of maintaining another version literal.
GITHUB_OUTPUT="${BUILD_ENV}/uv-version" "${ROOT}/scripts/ci/read-tools-uv-version.sh"
uv_version="$(cut -d= -f2 <"${BUILD_ENV}/uv-version")"
python3 -m venv "${BUILD_ENV}/bootstrap"
"${BUILD_ENV}/bootstrap/bin/python" -m pip install --disable-pip-version-check "uv==${uv_version}"
export PATH="${BUILD_ENV}/bootstrap/bin:${PATH}"
export UV_PROJECT_ENVIRONMENT="${BUILD_ENV}/project"

uv sync --project "${ROOT}" --frozen --no-dev
"${SCRIPT_DIR}/build.sh"

#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# For license details, see the repository root LICENSE file.
set -euo pipefail

# Prepare a runner for ./actions/check with `runtime: bare` (#3666): pull the
# image under test and put dogfood-lintro-shim.sh on PATH as `lintro`.

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
	cat <<'EOF'
Usage:
  DOGFOOD_IMAGE=<image> scripts/ci/dogfood-lint-setup.sh

Environment:
  DOGFOOD_IMAGE   Required. py-lintro image to lint with.
  RUNNER_TEMP     Required. Holds the shim, its exit file and the mypy cache.
  GITHUB_PATH     Required. Receives the shim directory.
  GITHUB_ENV      Required. Receives DOGFOOD_EXIT_FILE and, with a cache,
                  DOGFOOD_MYPY_CACHE.
  USE_MYPY_CACHE  Optional. true creates and exports the mypy cache directory.
EOF
	exit 0
fi

: "${DOGFOOD_IMAGE:?DOGFOOD_IMAGE is required}"
: "${RUNNER_TEMP:?}" "${GITHUB_PATH:?}" "${GITHUB_ENV:?}"

docker pull "${DOGFOOD_IMAGE}"

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
bin_dir="${RUNNER_TEMP}/dogfood-bin"
mkdir -p "${bin_dir}"
install -m 755 "${script_dir}/dogfood-lintro-shim.sh" "${bin_dir}/lintro"
echo "${bin_dir}" >>"${GITHUB_PATH}"
echo "DOGFOOD_EXIT_FILE=${RUNNER_TEMP}/dogfood-lint.exit" >>"${GITHUB_ENV}"
if [[ "${USE_MYPY_CACHE:-}" == "true" ]]; then
	# Created here so it belongs to the runner user, not to docker (#1955).
	mkdir -p "${RUNNER_TEMP}/lintro-mypy-cache"
	echo "DOGFOOD_MYPY_CACHE=${RUNNER_TEMP}/lintro-mypy-cache" >>"${GITHUB_ENV}"
fi

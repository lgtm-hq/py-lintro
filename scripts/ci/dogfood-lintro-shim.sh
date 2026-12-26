#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# For license details, see the repository root LICENSE file.
set -euo pipefail

# The `lintro` that ./actions/check finds on PATH with `runtime: bare` in
# py-lintro's own CI (#3666). It runs the image built from the change under
# test; `runtime: image` would run the released image of actions/runtime.json.

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
	cat <<'EOF'
Usage:
  DOGFOOD_IMAGE=<image> DOGFOOD_EXIT_FILE=<file> \
    dogfood-lintro-shim.sh <lintro arguments> --output=<report.json> -- <paths>

Run lintro in DOGFOOD_IMAGE with the current directory mounted at /code.

Environment:
  DOGFOOD_IMAGE       Required. py-lintro image to run.
  DOGFOOD_EXIT_FILE   Required. Receives the raw container exit code, which
                      the action folds into its verdict (143 is runner loss).
  DOGFOOD_MYPY_CACHE  Optional. Host directory for mypy's incremental cache.
EOF
	exit 0
fi

: "${DOGFOOD_IMAGE:?DOGFOOD_IMAGE is required}"
: "${DOGFOOD_EXIT_FILE:?DOGFOOD_EXIT_FILE is required}"

report=""
for argument in "$@"; do
	[[ "${argument}" == "--" ]] && break
	[[ "${argument}" == --output=* ]] && report="${argument#--output=}"
done
: "${report:?--output=<report.json> is required}"
report_dir="$(dirname "${report}")"

# Same container settings as the lint runs this replaced. GITHUB_ACTIONS makes
# lintro write .lintro/artifacts/json/results.json, which the AI review reads
# with /code as the mount root (#2571).
docker_args=(
	docker run --rm
	--user "$(id -u):$(id -g)"
	-e HOME=/tmp
	-e LINTRO_AUTO_INSTALL_DEPS=1
	-e SEMGREP_ENABLE_VERSION_CHECK=0
	-e GITHUB_ACTIONS=true
	-v "${PWD}:/code"
	-v "${report_dir}:${report_dir}"
	-w /code
)
if [[ -n "${DOGFOOD_MYPY_CACHE:-}" ]]; then
	docker_args+=(
		-v "${DOGFOOD_MYPY_CACHE}:/lintro-cache/mypy"
		-e MYPY_CACHE_DIR=/lintro-cache/mypy
	)
fi

trap 'echo 143 >"${DOGFOOD_EXIT_FILE}"; exit 143' TERM INT
code=0
"${docker_args[@]}" "${DOGFOOD_IMAGE}" "$@" || code=$?
echo "${code}" >"${DOGFOOD_EXIT_FILE}"

# The action names findings relative to the host workspace, not to /code. A
# link is left alone, so the action can reject it.
if [[ -f "${report}" && ! -L "${report}" ]]; then
	sed "s|\"/code/|\"${PWD}/|g" "${report}" >"${report}.host"
	mv "${report}.host" "${report}"
fi
exit "${code}"

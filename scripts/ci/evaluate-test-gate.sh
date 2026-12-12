#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Evaluate upstream test job results for the required org-ruleset gate.
# Fails when any upstream job reports "failure" or "cancelled"; treats
# "skipped" (draft PRs, pipeline-skip) as acceptable for the reusable test
# jobs. test-npm has no skip path of its own, so anything but "success" fails.
#
# Required environment variables:
#   COMPAT_RESULT  - needs.test-compat.result
#   COVERAGE_RESULT - needs.test-coverage.result
#   SHELL_RESULT   - needs.test-shell.result
#   NPM_RESULT     - needs.test-npm.result

set -euo pipefail

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
	cat <<'EOF'
Evaluate upstream test job results for the required org-ruleset gate.

Fails when any upstream job reports "failure" or "cancelled"; treats
"skipped" (draft PRs, pipeline-skip) as acceptable for the reusable test
jobs. test-npm has no skip path of its own, so anything but "success" fails.

Usage:
  COMPAT_RESULT=success COVERAGE_RESULT=success SHELL_RESULT=success \
    NPM_RESULT=success scripts/ci/evaluate-test-gate.sh

Required environment variables:
  COMPAT_RESULT   needs.test-compat.result
  COVERAGE_RESULT needs.test-coverage.result
  SHELL_RESULT    needs.test-shell.result
  NPM_RESULT      needs.test-npm.result
EOF
	exit 0
fi

: "${COMPAT_RESULT:?}"
: "${COVERAGE_RESULT:?}"
: "${SHELL_RESULT:?}"
: "${NPM_RESULT:?}"

echo "test-compat:   ${COMPAT_RESULT}"
echo "test-coverage: ${COVERAGE_RESULT}"
echo "test-shell:    ${SHELL_RESULT}"
echo "test-npm:      ${NPM_RESULT}"

failed=()
for job in "test-compat:${COMPAT_RESULT}" "test-coverage:${COVERAGE_RESULT}" "test-shell:${SHELL_RESULT}"; do
	name="${job%%:*}"
	result="${job##*:}"
	if [[ "${result}" == "failure" || "${result}" == "cancelled" ]]; then
		failed+=("${name} (${result})")
	fi
done
if [[ "${NPM_RESULT}" != "success" ]]; then
	failed+=("test-npm (${NPM_RESULT})")
fi

if ((${#failed[@]} > 0)); then
	printf '::error::Upstream test jobs failed: %s\n' "${failed[*]}"
	exit 1
fi

echo "All upstream test jobs passed or were skipped"

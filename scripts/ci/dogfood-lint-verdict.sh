#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# For license details, see the repository root LICENSE file.
set -euo pipefail

# Turn the verdict of ./actions/check into the job outputs the code-quality
# gate and the nightly classifier read (#3666). No verdict means no output, so
# the gate keeps failing closed (#2296).

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
	cat <<'EOF'
Usage:
  VERDICT=<verdict> scripts/ci/dogfood-lint-verdict.sh

Writes status, exit-code, timeout-flake and timed-out-tools to GITHUB_OUTPUT.

Environment:
  VERDICT            The action's verdict output; empty when it never reported.
  REPORT             The action's report-path output; empty without a report.
  DOGFOOD_EXIT_FILE  Raw container exit code written by the lintro shim.
  LINT_MODE          Optional. empty means there was no changed file to lint.
  JOB_STATUS         Optional. job.status at the last step; a passing lint in
                     a job that did not succeed is reported as failed/1.
EOF
	exit 0
fi

: "${GITHUB_OUTPUT:?}"

write() {
	if [[ "$1" == "passed" && "${JOB_STATUS:-success}" != "success" ]]; then
		set -- failed 1
	fi
	printf 'status=%s\nexit-code=%s\n' "$1" "$2" >>"${GITHUB_OUTPUT}"
	echo "status=$1 exit-code=$2"
}

if [[ "${LINT_MODE:-}" == "empty" ]]; then
	write passed 0
	exit 0
fi

raw=""
if [[ -f "${DOGFOOD_EXIT_FILE:-}" ]]; then
	raw="$(<"${DOGFOOD_EXIT_FILE}")"
fi

# Without the shim's exit code lintro never started, whatever the action says.
if [[ "${raw}" == "143" ]]; then
	# SIGTERM is runner loss, which the gate and the nightly retry recognise
	# by this exact code. The action folds it into no-verdict.
	write failed 143
elif [[ -n "${raw}" ]]; then
	case "${VERDICT:-}" in
	pass) write passed 0 ;;
	findings) write failed 1 ;;
	usage-error) write failed 2 ;;
	no-verdict)
		if [[ "${raw}" == "0" || "${raw}" == "1" ]]; then
			raw=3
		fi
		write failed "${raw}"
		;;
	*) echo "No verdict from the check action (exit ${raw})" ;;
	esac
else
	echo "Lintro did not run; reporting no verdict"
fi

# The same classification the gate applied before, on this run's own report
# (#1653). Advisory: without the outputs the gate treats a timeout as red.
if [[ -n "${REPORT:-}" && -f "${REPORT}" ]]; then
	script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
	python3 "${script_dir}/classify-lint-timeout.py" --report "${REPORT}" ||
		echo "::warning::Could not classify the lint report for timeouts"
fi

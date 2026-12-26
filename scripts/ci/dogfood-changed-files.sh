#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# For license details, see the repository root LICENSE file.
set -euo pipefail

# dogfood-changed-files.sh
#
# Select the files changed on a pull request (git diff against the merge-base
# with the PR base branch) as the `paths` input of ./actions/check. The same
# action, image and --tool-options as the full-repo run lint them, so only the
# path arguments differ.
#
# Fail-safe: any trouble resolving the diff (missing base ref, merge-base
# failure), an oversized change set, or a path the action cannot take falls
# back to full-repo lint (`.`) rather than skipping files. An empty change set
# (e.g. deletions only) is reported as empty: there is nothing left to lint.
#
# Usage:
#   BASE_REF=main scripts/ci/dogfood-changed-files.sh

show_help() {
	cat <<'EOF'
Usage:
  BASE_REF=<branch> scripts/ci/dogfood-changed-files.sh

Select the files changed vs the PR base for ./actions/check.

Environment:
  BASE_REF           Required. PR base branch (github.base_ref), e.g. main.
  MAX_CHANGED_FILES  Optional. Above this many changed files fall back to
                     full-repo lint (default: 300).

Behavior:
  - Diffs merge-base(origin/BASE_REF, HEAD)..HEAD with --diff-filter=ACMR
    and keeps only paths that still exist on disk.
  - Falls back to full-repo lint when the diff cannot be resolved, the
    change set is oversized, or a name is one the action refuses: a leading
    dash or space, a trailing space, a line break, a lone comma or a
    symbolic link.

GitHub outputs (when GITHUB_OUTPUT is set):
  lint-mode=changed-files|full-fallback|empty
  paths=<one path per line>
EOF
}

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
	show_help
	exit 0
fi

: "${BASE_REF:?BASE_REF is required (PR base branch, e.g. main)}"
: "${MAX_CHANGED_FILES:=300}"

log_info() { echo "[INFO] $*"; }
log_error() { echo "[ERROR] $*" >&2; }

refused_by_action() {
	local path="$1"
	[[ "${path}" == -* || "${path}" == "," || -L "${path}" ]] ||
		[[ "${path}" == [[:space:]]* || "${path}" == *[[:space:]] ]] ||
		[[ "${path}" == *$'\n'* || "${path}" == *$'\r'* ]]
}

# Resolve the base ref: prefer the remote-tracking ref (CI checkouts), fall
# back to a local branch (local runs and tests).
base_commit=""
if git rev-parse --verify --quiet "origin/${BASE_REF}^{commit}" >/dev/null; then
	base_commit="origin/${BASE_REF}"
elif git rev-parse --verify --quiet "${BASE_REF}^{commit}" >/dev/null; then
	base_commit="${BASE_REF}"
fi

lint_mode="changed-files"
declare -a lint_paths=()

if [[ -z "$base_commit" ]]; then
	log_error "Base ref '${BASE_REF}' not resolvable; falling back to" \
		"full-repo lint"
	lint_mode="full-fallback"
elif ! merge_base="$(git merge-base "$base_commit" HEAD 2>/dev/null)"; then
	log_error "merge-base(${base_commit}, HEAD) failed; falling back to" \
		"full-repo lint"
	lint_mode="full-fallback"
else
	log_info "Diffing ${merge_base}..HEAD (merge-base of ${base_commit})"
	# ACMR excludes deletions; rename sources never appear. The existence
	# check below drops anything that vanished since the diff was taken.
	# The diff is materialized to a temp file with an explicit exit-code
	# check: a git failure inside a process substitution would silently
	# yield an empty list (and a bogus green "nothing to lint" pass).
	diff_file="$(mktemp)"
	trap 'rm -f "$diff_file"' EXIT
	if ! git diff --name-only -z --diff-filter=ACMR "$merge_base" HEAD \
		>"$diff_file"; then
		log_error "git diff failed; falling back to full-repo lint"
		lint_mode="full-fallback"
	else
		while IFS= read -r -d '' changed_file; do
			if refused_by_action "$changed_file"; then
				log_info "A changed path cannot be passed to the action;" \
					"falling back to full-repo lint"
				lint_mode="full-fallback"
				break
			fi
			if [[ -e "$changed_file" ]]; then
				lint_paths+=("$changed_file")
			fi
		done <"$diff_file"
	fi
	if [[ "$lint_mode" != "full-fallback" ]] &&
		[[ "${#lint_paths[@]}" -gt "$MAX_CHANGED_FILES" ]]; then
		log_info "${#lint_paths[@]} changed files exceed the" \
			"MAX_CHANGED_FILES=${MAX_CHANGED_FILES} cap; falling back to" \
			"full-repo lint"
		lint_mode="full-fallback"
	fi
fi

if [[ "$lint_mode" == "full-fallback" ]]; then
	lint_paths=(.)
elif [[ "${#lint_paths[@]}" -eq 0 ]]; then
	log_info "No changed files survive the diff filter; nothing to lint"
	lint_mode="empty"
else
	log_info "Linting ${#lint_paths[@]} changed file(s):"
	printf '  %s\n' "${lint_paths[@]}"
fi

if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
	# A random delimiter, because file names are pull request data.
	delimiter="paths-${RANDOM}${RANDOM}${RANDOM}"
	{
		echo "lint-mode=${lint_mode}"
		echo "paths<<${delimiter}"
		if [[ "$lint_mode" != "empty" ]]; then
			printf '%s\n' "${lint_paths[@]}"
		fi
		echo "${delimiter}"
	} >>"$GITHUB_OUTPUT"
fi
echo "lint-mode=${lint_mode}"

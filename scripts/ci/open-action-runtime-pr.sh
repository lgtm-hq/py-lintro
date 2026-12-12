#!/usr/bin/env bash
# A rerun refreshes the same signed branch. Keep its existing PR.
set -euo pipefail

if [[ ${1:-} == --help ]]; then
	printf '%s\n' 'Usage: open-action-runtime-pr.sh' \
		'Open or refresh the release manifest PR using BRANCH, GH_TOKEN and GitHub Actions context.'
	exit 0
fi

bash .lgtm-ci-tooling/scripts/ci/git/create-signed-commit.sh \
	--mode reset --base "${GITHUB_SHA}" --branch "${BRANCH}" \
	--repository "${GITHUB_REPOSITORY}" \
	--message "chore(actions): pin lintro ${GITHUB_REF_NAME}" \
	--file actions/runtime.json

existing=$(gh pr list --base main --head "${BRANCH}" --json url --jq '.[].url')
if [[ -n ${existing} ]]; then
	printf '%s\n' "${existing}"
	exit 0
fi

gh pr create --base main --head "${BRANCH}" \
	--title "chore(actions): pin lintro ${GITHUB_REF_NAME}" \
	--body "Use the wheel, promoted image indexes and companion pins from ${GITHUB_SERVER_URL}/${GITHUB_REPOSITORY}/actions/runs/${GITHUB_RUN_ID}. After merge, tag the merge commit with the next actions-v2.x.y release."

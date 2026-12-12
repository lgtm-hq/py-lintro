#!/usr/bin/env bash
# Serialize writers in the workflow. Compare immutable snapshots of both tips.
set -euo pipefail

case ${1:-} in
--help)
	echo 'Usage: open-action-runtime-pr.sh [--report-failure]'
	exit 0
	;;
--report-failure)
	echo '::error title=Action runtime PR failed::Check the runtime proposal job and rerun it. CLI publication is tracked separately.'
	exit 1
	;;
esac

branch=chore/action-runtime
repo=${GITHUB_REPOSITORY:?}
version=$(jq -er '.lintro' actions/runtime.json)
title="chore(actions): pin lintro v${version}"
body="Use the wheel, promoted image indexes and companion pins from ${GITHUB_SERVER_URL}/${repo}/actions/runs/${GITHUB_RUN_ID}. After merge, follow actions/README.md to tag the next actions-v2.x.y release."

# An API error must abort, never masquerade as an older pin.
check_pin() {
	local pinned
	pinned=$(gh api "repos/$repo/contents/actions/runtime.json?ref=$1" \
		--jq '.content | @base64d | fromjson | .lintro')
	if [[ ! $pinned =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
		echo "Invalid runtime at $1" >&2
		exit 1
	fi
	if jq -en --arg old "$pinned" --arg new "$version" \
		'def parts: split(".") | map(tonumber); ($old | parts) >= ($new | parts)' >/dev/null; then
		echo "$1 already pins lintro $pinned"
		exit 0
	fi
}

existing=$(gh pr list --repo "$repo" --base main --head "$branch" --state all \
	--json number,state,headRefOid --jq '.[] | select(.state == "OPEN") | [.number,.headRefOid] | @tsv')
base=$(gh api "repos/$repo/commits/main" --jq .sha)
check_pin "$base"
if [[ -n $existing ]]; then
	read -r number head <<<"$existing"
	check_pin "$head"
fi

bash .lgtm-ci-tooling/scripts/ci/git/create-signed-commit.sh \
	--mode reset --base "$base" --branch "$branch" \
	--repository "$repo" --message "$title" --file actions/runtime.json \
	--file actions/commit-message/requirements.txt

if [[ -n $existing ]]; then
	gh pr edit "$number" --repo "$repo" --title "$title" --body "$body"
else
	gh pr create --repo "$repo" --base main --head "$branch" --title "$title" --body "$body"
fi

#!/usr/bin/env bash
# Validate the selected tree and published artifacts before touching any tag.
set -euo pipefail

if [[ ${1:-} == --help ]]; then
	echo 'Usage: tag-action-release.sh 2.x.y [commit] [--push] (default: dry run at HEAD)'
	exit 0
fi

fail() {
	echo "$*" >&2
	exit 1
}

version=${1:?Expected 2.x.y}
shift
target=HEAD
if [[ $# -gt 0 && $1 != --push ]]; then
	target=$1
	shift
fi
[[ $# == 0 || ($# == 1 && $1 == --push) ]] || fail 'Unexpected arguments'
tag="actions-v$version"
root=$(git rev-parse --show-toplevel)
cd "$root"
git fetch --no-tags origin main:refs/remotes/origin/main
commit=$(git rev-parse --verify --end-of-options "$target^{commit}")
git merge-base --is-ancestor "$commit" origin/main || fail 'Target is not on origin/main'

tags=$(git ls-remote --refs --tags origin 'actions-v2.*')
next=$(printf '%s\n' "$tags" | jq -Rrs '
	[split("\n")[] | capture("refs/tags/actions-v(?<v>2\\.[0-9]+\\.[0-9]+)$").v
	 | split(".") | map(tonumber)] | max |
	if . == null then ["2.0.0"] else ["2.\(.[1]).\(.[2]+1)", "2.\(.[1]+1).0"] end')
jq -e --arg v "$version" 'index($v) != null' <<<"$next" >/dev/null || fail "Expected next version from $next"
if git show-ref --verify --quiet "refs/tags/$tag"; then
	fail "$tag already exists locally"
fi

manifest=$(git show "$commit:actions/runtime.json")
pins=$(uv run --no-project python -c 'import json, sys
from actions._lib.runtime import validate
print(json.dumps(validate(json.load(sys.stdin))))' <<<"$manifest")
bash scripts/ci/mirror/wait-for-pypi-wheel.sh lintro "$(jq -r .lintro <<<"$pins")" 1
check_index() {
	local image="ghcr.io/lgtm-hq/$1@$2"
	docker buildx imagetools inspect --raw "$image" | jq -e '
		(.mediaType == "application/vnd.oci.image.index.v1+json" or
		 .mediaType == "application/vnd.docker.distribution.manifest.list.v2+json") and
		([.manifests[].platform | select(.os == "linux") | .architecture]
		 | contains(["amd64", "arm64"]))' >/dev/null || fail "Invalid multi-platform index: $image"
}
check_index py-lintro "$(jq -r .app_digest <<<"$pins")"
check_index py-lintro-ai "$(jq -r .ai_digest <<<"$pins")"

echo "git tag $tag $commit"
echo "lgtm-ai git push origin refs/tags/$tag"
if [[ ${1:-} == --push ]]; then
	lgtm-ai doctor --quiet
	git tag "$tag" "$commit"
	lgtm-ai git push origin "refs/tags/$tag"
fi

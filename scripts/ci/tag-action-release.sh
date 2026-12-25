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
# An action release must never move consumers backwards: the newest existing
# action tag has to be an ancestor of the commit being tagged.
latest=$(printf '%s\n' "$tags" | jq -Rrs '
	[split("\n")[] | capture("refs/tags/actions-v(?<v>2\\.[0-9]+\\.[0-9]+)$").v]
	| sort_by(split(".") | map(tonumber)) | last // empty')
if [[ -n $latest ]]; then
	git fetch --no-tags origin "+refs/tags/actions-v$latest:refs/lintro/latest-action-tag"
	git merge-base --is-ancestor refs/lintro/latest-action-tag "$commit" ||
		fail "Target is older than actions-v$latest"
fi
if git show-ref --verify --quiet "refs/tags/$tag"; then
	fail "$tag already exists locally"
fi

manifest=$(git show "$commit:actions/runtime.json")
locks=$(mktemp -d)
trap 'rm -rf -- "$locks"' EXIT
for file in package.json bun.lock requirements.txt; do
	git show "$commit:actions/commit-message/$file" >"$locks/$file"
done
# The reader is stdlib-only, so the system interpreter is enough; -I keeps the
# current directory and user site off the import path.
pins=$(python3 -I -c 'import json, sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from actions._lib.runtime import check_locks, validate
pins = validate(json.load(sys.stdin))
check_locks(pins, Path(sys.argv[2]))
print(json.dumps(pins))' "$root" "$locks" <<<"$manifest")
lintro=$(jq -r .lintro <<<"$pins")
bash scripts/ci/mirror/wait-for-pypi-wheel.sh lintro "$lintro" 1
check_index() {
	local image="ghcr.io/lgtm-hq/$1@$2" published
	# The pinned digest must be the index published under the pinned version,
	# not merely some valid index of the same image.
	published=$(docker buildx imagetools inspect "ghcr.io/lgtm-hq/$1:$lintro" \
		--format '{{json .Manifest}}' | jq -r .digest)
	[[ $published == "$2" ]] ||
		fail "ghcr.io/lgtm-hq/$1:$lintro is $published, but the manifest pins $2"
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
	if ! lgtm-ai git push origin "refs/tags/$tag"; then
		git tag -d "$tag" >/dev/null
		fail "Pushing $tag failed; the local tag was removed"
	fi
fi

#!/usr/bin/env bash
# Stage the tagged archives and compile the wheel lock before proposing either file.
set -euo pipefail
if [[ ${1:-} == --help ]]; then
	echo 'Usage: GITHUB_REF_NAME=vX.Y.Z FULL_DIGEST=sha256:... AI_DIGEST=sha256:... generate-action-runtime.sh'
	echo 'Run from the repository root on Linux x86-64 to rewrite the public action pins.'
	exit 0
fi
assets=$(mktemp -d)
trap 'rm -rf -- "$assets"' EXIT
export ACTION_RUNTIME_ASSETS="$assets"
pin() {
	python3 scripts/ci/ai_tools_arg_pin.py --dockerfile docker/tools.Dockerfile --exact "$1"
}
download() {
	curl -fsSL --retry 5 --retry-all-errors --max-time 120 "https://github.com/$1" -o "$2"
}
uv=$(pin UV_VERSION)
bun=$(pin BUN_VERSION)
mkdir -p "$assets/$uv" "$assets/$bun"
archive="uv-x86_64-unknown-linux-gnu.tar.gz"
for file in "$archive" "$archive.sha256"; do
	download "astral-sh/uv/releases/download/$uv/$file" "$assets/$uv/$file"
done
for file in bun-linux-x64.zip SHASUMS256.txt; do
	download "oven-sh/bun/releases/download/bun-v$bun/$file" "$assets/$bun/$file"
done
(
	cd "$assets/$uv"
	[[ $(sha256sum "$archive") == "$(cat "$archive.sha256")" ]]
	tar -xzf "$archive" --strip-components=1 uv-x86_64-unknown-linux-gnu/uv
)
version=${GITHUB_REF_NAME#v}
printf 'lintro==%s\n' "${version%%+*}" | "$assets/$uv/uv" --no-config --no-python-downloads pip compile \
	--no-header --generate-hashes --only-binary :all: --python-version 3.14 \
	--python-platform x86_64-unknown-linux-gnu - >"$assets/requirements.txt"
python3 -m scripts.ci.update_action_runtime

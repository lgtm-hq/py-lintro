#!/usr/bin/env bash
set -euo pipefail
export -n CHECK_MESSAGE
lib="$GITHUB_ACTION_PATH/../_lib"
code=3
reason='Could not prepare action runtime'
work=$(mktemp -d "$RUNNER_TEMP/commit-message.XXXXXXXX")
unrecorded=skipped
# Provenance is informative, so a failure here never changes the verdict.
record() {
	python3 -I "$lib/provenance.py" "$@" || true
	unrecorded=''
}
finish() {
	local status=0
	[[ -z $unrecorded ]] || record "$unrecorded"
	python3 -I "$lib/verdict.py" "$code" "$work/report.json" "$reason" "$work/lintro.log" || status=$?
	cd "$RUNNER_TEMP"
	rm -rf -- "$work"
	exit "$status"
}
trap finish EXIT

check_git() {
	git -C "$1" config --show-scope --null --list 2>/dev/null |
		python3 -I "$lib/inputs.py" --git
}
# Command substitution drops trailing newlines, naming another path.
canonical() {
	local path
	path=$(realpath -- "$1" && echo x) || return 1
	path=${path%$'\n'x}
	[[ $path != *[$'\r\n']* ]] || return 1
	printf '%s' "$path"
}
if ! python3 -I "$lib/inputs.py"; then
	reason='Invalid inputs, unsafe path or visible credentials'
	code=2
	exit
fi
reason='Invalid inputs, unsafe path or visible credentials'
code=2
[[ $CHECK_CONFIG != *[$'\r\n']* ]] || exit
# Node collapses `..` before following symlinks, so pass on only resolved paths.
root=$(canonical "$GITHUB_WORKSPACE/$CHECK_DIRECTORY")
if [[ $ALLOW_REPO_CONFIG == true ]]; then
	if [[ -n $CHECK_CONFIG ]]; then
		resolved=$(canonical "$root/$CHECK_CONFIG")
	fi
	reason='Repository config refused because Git credentials may be available'
	check_git "$root"
	if [[ -n $CHECK_CONFIG ]]; then
		check_git "$(dirname -- "$root/$CHECK_CONFIG")"
		check_git "$(dirname -- "$resolved")"
		CHECK_CONFIG=$resolved
	fi
fi
code=3
reason='Could not prepare action runtime'
if [[ $(uname -s) != Linux || $(uname -m) != x86_64 ]]; then
	reason='This action requires Linux x86_64'
	exit
fi

pin() {
	python3 -I "$lib/runtime.py" "$1"
}
reason='Invalid manifest or inconsistent dependency locks'
unrecorded=rejected
pin check-locks
uv_version=$(pin uv)
bun_version=$(pin bun)
uv_hash=$(pin uv_linux_x86_64_sha256)
bun_hash=$(pin bun_linux_x86_64_sha256)
lintro_version=$(pin lintro)
unrecorded=skipped

export LINTRO_ACTION_INSTALL="$work/install"
export HOME="$work/home" UV_CACHE_DIR="$work/uv-cache" BUN_INSTALL_CACHE_DIR="$work/bun-cache"
export XDG_CONFIG_HOME="$HOME/.config" XDG_CACHE_HOME="$HOME/.cache" npm_config_cache="$work/empty-cache"
# The caller's environment must not select a global config or profile.
export LINTRO_GLOBAL_CONFIG=off
unset LINTRO_PROFILE
mkdir -p "$HOME" "$LINTRO_ACTION_INSTALL" "$work/check/node_modules/.bin"
cd "$LINTRO_ACTION_INSTALL"
download() {
	reason="Could not download or verify $2"
	curl -fsSL --retry 5 --retry-all-errors --max-time 120 "https://github.com/$1" -o "$2"
	printf '%s  %s\n' "$3" "$2" | sha256sum -c -
}
download "astral-sh/uv/releases/download/$uv_version/uv-x86_64-unknown-linux-gnu.tar.gz" uv.tar.gz "$uv_hash"
tar -xzf uv.tar.gz --strip-components=1 uv-x86_64-unknown-linux-gnu/uv
download "oven-sh/bun/releases/download/bun-v$bun_version/bun-linux-x64.zip" bun.zip "$bun_hash"
unzip -qj bun.zip bun-linux-x64/bun
reason='Could not install the locked Lintro wheels with Python 3.14'
./uv --no-config --no-python-downloads venv --python 3.14 .venv
./uv --no-config --no-python-downloads pip install --require-hashes --only-binary :all: \
	--python .venv/bin/python -r "$GITHUB_ACTION_PATH/requirements.txt"
.venv/bin/lintro --version >"$work/version.txt" 2>&1 || true
record manifest "$lintro_version" "$work/version.txt"
reason='Could not install locked commitlint and its conventional preset'
cp "$GITHUB_ACTION_PATH"/{package.json,bun.lock} .
./bun install --frozen-lockfile --ignore-scripts
test -x node_modules/.bin/commitlint
test -f node_modules/@commitlint/config-conventional/package.json
export LINTRO_ACTION_CONFIG_ROOT="$LINTRO_ACTION_INSTALL"
if [[ $ALLOW_REPO_CONFIG == true ]]; then
	LINTRO_ACTION_CONFIG_ROOT="$root"
else
	# commitlint's default ignores would pass fixup!, revert and version titles unread.
	echo '{"extends":["@commitlint/config-conventional"],"defaultIgnores":false}' >.commitlintrc.json
fi

cd "$work/check"
install -m 755 "$GITHUB_ACTION_PATH/commitlint.sh" node_modules/.bin/commitlint
reason='Lintro did not produce a commitlint verdict'
result=0
printf '%s' "$CHECK_MESSAGE" | "$LINTRO_ACTION_INSTALL/.venv/bin/lintro" chk --tools commitlint \
	--tool-options commitlint:message_from=stdin --exit-code-detail \
	--output-format json --output "$work/report.json" >"$work/lintro.log" 2>&1 || result=$?
code=$result
if [[ $code == 2 ]]; then
	reason='Lintro requires a nonempty message containing more than whitespace'
fi

#!/usr/bin/env bash
set -euo pipefail
export -n CHECK_MESSAGE
lib="$GITHUB_ACTION_PATH/../_lib"
code=3
work=
finish() {
	if [[ -n $work ]]; then
		rm -rf -- "$work"
	fi
	python3 -I "$lib/verdict.py" "$code"
	exit 0
}
trap finish EXIT

if ! python3 -I "$lib/inputs.py"; then
	code=2
	exit
fi
if [[ $ALLOW_REPO_CONFIG == true ]]; then
	# Only status 1 means that Git inspected the config and found no match.
	status=0
	git -C "$GITHUB_WORKSPACE/$CHECK_DIRECTORY" config --get-regexp \
		'extraheader$|^credential\.' >/dev/null || status=$?
	if [[ $status != 1 ]]; then
		echo "Cannot rule out Git credentials for repository config" >&2
		code=2
		exit
	fi
fi
if [[ $(uname -s) != Linux || $(uname -m) != x86_64 ]]; then
	echo "This action requires Linux x86_64" >&2
	exit
fi

pin() {
	python3 -I "$lib/runtime.py" "$1"
}
uv_version=$(pin uv)
bun_version=$(pin bun)
lintro=$(pin lintro)
cli=$(pin @commitlint/cli)
preset=$(pin @commitlint/config-conventional)

work=$(mktemp -d "$RUNNER_TEMP/commit-message.XXXXXXXX")
export INSTALL="$work/install"
mkdir -p "$INSTALL" "$work/check/node_modules/.bin"
cd "$INSTALL"
releases=https://github.com
curl -fsSL "$releases/astral-sh/uv/releases/download/$uv_version/uv-x86_64-unknown-linux-gnu.tar.gz" -o uv.tar.gz
tar -xzf uv.tar.gz --strip-components=1 uv-x86_64-unknown-linux-gnu/uv
curl -fsSL "$releases/oven-sh/bun/releases/download/bun-v$bun_version/bun-linux-x64.zip" -o bun.zip
unzip -qj bun.zip bun-linux-x64/bun
./uv --no-config --no-python-downloads venv --python "$(command -v python3)" .venv
./uv --no-config pip install --only-binary :all: --python .venv/bin/python "lintro==$lintro"
echo '{}' >package.json
./bun add --ignore-scripts "@commitlint/cli@$cli" "@commitlint/config-conventional@$preset"
test -x node_modules/.bin/commitlint
test -f node_modules/@commitlint/config-conventional/package.json
export CONFIG_ROOT="$INSTALL"
if [[ $ALLOW_REPO_CONFIG == true ]]; then
	CONFIG_ROOT="$GITHUB_WORKSPACE/$CHECK_DIRECTORY"
else
	echo '{"extends":["@commitlint/config-conventional"]}' >.commitlintrc.json
fi

cd "$work/check"
export npm_config_cache="$work/empty-cache"
install -m 755 "$GITHUB_ACTION_PATH/commitlint.sh" node_modules/.bin/commitlint
# Only the fixed verdict reaches the runner. Diagnostics can contain workflow commands.
result=0
printf '%s' "$CHECK_MESSAGE" | "$INSTALL/.venv/bin/lintro" chk --tools commitlint \
	--tool-options commitlint:message_from=stdin --exit-code-detail >/dev/null 2>&1 || result=$?
code=$result

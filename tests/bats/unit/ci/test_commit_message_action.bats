#!/usr/bin/env bats
# Exercise the action from an empty workspace with offline installer fixtures.

load "../../helpers/common"

setup() {
	cd "$BATS_TEST_TMPDIR"
	mkdir bin workspace
	export PATH="$PWD/bin:$PATH" RUNNER_TEMP="$PWD"
	export GITHUB_ACTION_PATH="$PROJECT_ROOT/actions/commit-message"
	export GITHUB_WORKSPACE="$PWD/workspace" GITHUB_OUTPUT="$PWD/out" GITHUB_STEP_SUMMARY="$PWD/summary"
	export CHECK_DIRECTORY=. CHECK_CONFIG='' ALLOW_REPO_CONFIG=false
	export CHECK_MESSAGE=$'--"quotes" \'single\' `exit` $(touch injected)\r\n\n--line\n'
	cat >bin/uname <<'STUB'
#!/usr/bin/env bash
if [[ $1 == -s ]]; then echo Linux; else echo x86_64; fi
STUB
	cat >bin/tar <<'STUB'
#!/usr/bin/env bash
mkdir -p .venv/bin
ln -s "$RUNNER_TEMP/bin/lintro" .venv/bin/lintro
ln -s /usr/bin/true uv
STUB
	cat >bin/unzip <<'STUB'
#!/usr/bin/env bash
mkdir -p node_modules/.bin node_modules/@commitlint/config-conventional
touch node_modules/@commitlint/config-conventional/package.json
ln -s /usr/bin/true bun
if [[ -z ${MISSING:-} ]]; then
	ln -s "$RUNNER_TEMP/bin/commitlint" node_modules/.bin/commitlint
fi
STUB
	cat >bin/lintro <<'STUB'
#!/usr/bin/env bash
[[ $* == 'chk --tools commitlint --tool-options commitlint:message_from=stdin --exit-code-detail' ]] || exit 3
exec node_modules/.bin/commitlint --format fixture
STUB
	cat >bin/commitlint <<'STUB'
#!/usr/bin/env bash
[[ $1 == --cwd && $2 == "$INSTALL" && $3 == --format && -f $2/.commitlintrc.json ]] || exit 3
cat >"$RUNNER_TEMP/received"
exit 1
STUB
	ln -s /usr/bin/true bin/curl
	chmod +x bin/{uname,unzip,tar,lintro,commitlint}
	cd workspace
}

@test "title without checkout reaches the pinned binary byte for byte" {
	run bash "$GITHUB_ACTION_PATH/check.sh"
	assert_success
	diff -u <(printf '%s' "$CHECK_MESSAGE") "$RUNNER_TEMP/received"
	[[ $(cat "$GITHUB_OUTPUT") == $'verdict=findings\nexit-code=1' ]]
	grep -q findings "$GITHUB_STEP_SUMMARY"
}

@test "a missing install cannot fall back to another commitlint on PATH" {
	export MISSING=true
	run bash "$GITHUB_ACTION_PATH/check.sh"
	assert_success
	[[ $(cat "$GITHUB_OUTPUT") == $'verdict=no-verdict\nexit-code=3' ]]
	[[ ! -e $RUNNER_TEMP/received ]]
}

@test "the launcher forwards an opted-in config as a single path" {
	export INSTALL="$RUNNER_TEMP" CONFIG_ROOT="$PWD" CHECK_CONFIG="custom file.js"
	mkdir -p "$INSTALL/node_modules/.bin"
	cat >"$INSTALL/node_modules/.bin/commitlint" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$#:$4"
STUB
	chmod +x "$INSTALL/node_modules/.bin/commitlint"
	run bash "$GITHUB_ACTION_PATH/commitlint.sh" --version
	assert_success
	[[ $output == "5:$PWD/custom file.js" ]]
}

@test "an incomplete manifest stops before a title can pass" {
	cp -R "$PROJECT_ROOT/actions" "$RUNNER_TEMP/actions"
	export GITHUB_ACTION_PATH="$RUNNER_TEMP/actions/commit-message"
	echo '{"schema":1}' >"$RUNNER_TEMP/actions/runtime.json"
	run bash "$GITHUB_ACTION_PATH/check.sh"
	assert_success
	[[ $(cat "$GITHUB_OUTPUT") == $'verdict=no-verdict\nexit-code=3' ]]
	[[ ! -e $RUNNER_TEMP/received ]]
}

@test "even a well-formed custom config is refused with a GitHub token" {
	export CHECK_CONFIG=custom.js ALLOW_REPO_CONFIG=true GITHUB_TOKEN=fixture
	touch custom.js
	run bash "$GITHUB_ACTION_PATH/check.sh"
	assert_success
	[[ $(cat "$GITHUB_OUTPUT") == $'verdict=usage-error\nexit-code=2' ]]
	[[ ! -e $RUNNER_TEMP/received ]]
}

#!/usr/bin/env bats
# Exercise the action from an empty workspace with offline installer fixtures.

load "../../helpers/common"

setup() {
	cd "$BATS_TEST_TMPDIR"
	mkdir bin workspace
	export PATH="$PWD/bin:$PATH" RUNNER_TEMP="$PWD"
	cp -R "$PROJECT_ROOT/actions" .
	export GITHUB_ACTION_PATH="$PWD/actions/commit-message"
	local digest
	digest=$(printf fixture | sha256sum | cut -d' ' -f1)
	jq --arg digest "$digest" '.uv_linux_x86_64_sha256=$digest | .bun_linux_x86_64_sha256=$digest' \
		"$PROJECT_ROOT/actions/runtime.json" >actions/runtime.json
	export GITHUB_WORKSPACE="$PWD/workspace" GITHUB_OUTPUT="$PWD/out" GITHUB_STEP_SUMMARY="$PWD/summary"
	export CHECK_DIRECTORY=. CHECK_CONFIG='' ALLOW_REPO_CONFIG=false
	REPORTED_VERSION=$(jq -r .lintro actions/runtime.json)
	export REPORTED_VERSION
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
if [[ $* == --version ]]; then
	if [[ -n ${NOISY_VERSION:-} ]]; then
		# Larger than any platform accepts as a single argument.
		printf 'lintro, version %s\n' "$REPORTED_VERSION"
		head -c 3000000 /dev/zero | tr '\0' x
	else
		printf 'lintro, version %s\n' "$REPORTED_VERSION"
	fi
	exit 0
fi
[[ $* == 'chk --tools commitlint --tool-options commitlint:message_from=stdin --exit-code-detail --output-format json --output '* ]] || exit 3
echo "${LINTRO_GLOBAL_CONFIG-unset} ${LINTRO_PROFILE-unset}" >"$RUNNER_TEMP/isolation"
if [[ -n ${CRASH:-} ]]; then
	echo '::error::ImportError: boom' >&2
	echo '##[error]legacy boom' >&2
	exit 1
fi
status=0
node_modules/.bin/commitlint --format fixture || status=$?
if [[ $status == 1 ]]; then
	echo '{"results":[{"issues":[{"code":"type-empty","message":"fixture"}]}]}' >"${!#}"
fi
exit "$status"
STUB
	cat >bin/commitlint <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$@" >"$RUNNER_TEMP/args"
if [[ $3 == --config ]]; then
	[[ $4 == /* && -f $4 ]] || exit 3
elif [[ ${ALLOW_REPO_CONFIG:-} == true ]]; then
	[[ $1 == --cwd && -d $2 && $3 == --format ]] || exit 3
else
	[[ $1 == --cwd && $2 == "$LINTRO_ACTION_INSTALL" && $3 == --format && -f $2/.commitlintrc.json ]] || exit 3
fi
cat >"$RUNNER_TEMP/received"
exit "${MOCK_CODE:-1}"
STUB
	cat >bin/curl <<'STUB'
#!/usr/bin/env bash
printf '%s' "${PAYLOAD:-fixture}" >"${!#}"
STUB
	chmod +x bin/{curl,uname,unzip,tar,lintro,commitlint}
	cd workspace
}

@test "title without checkout reaches the pinned binary byte for byte" {
	run bash "$GITHUB_ACTION_PATH/check.sh"
	[[ $status == 1 ]]
	diff -u <(printf '%s' "$CHECK_MESSAGE") "$RUNNER_TEMP/received"
	local version
	version=$(jq -r .lintro "$RUNNER_TEMP/actions/runtime.json")
	[[ $(cat "$GITHUB_OUTPUT") == "lintro-version=$version"$'\nlintro-source=action manifest\nverdict=findings\nexit-code=1' ]]
	grep -q findings "$GITHUB_STEP_SUMMARY"
	grep -q "^Lintro $version · action manifest" "$GITHUB_STEP_SUMMARY"
}

@test "the installed lintro's own version is reported, not the pin" {
	local pinned
	pinned=$REPORTED_VERSION
	export REPORTED_VERSION=999.0.0 MOCK_CODE=0
	run bash "$GITHUB_ACTION_PATH/check.sh"
	assert_success
	[[ $(cat "$GITHUB_OUTPUT") == $'lintro-version=999.0.0\n'* ]]
	grep -qF "Lintro 999.0.0 · action manifest · **warning:** runtime.json pins lintro $pinned" "$GITHUB_STEP_SUMMARY"
}

@test "oversized version output still records provenance" {
	export NOISY_VERSION=1 REPORTED_VERSION=999.0.0 MOCK_CODE=0
	run bash "$GITHUB_ACTION_PATH/check.sh"
	assert_success
	[[ $output != *'Argument list too long'* ]]
	[[ $(cat "$GITHUB_OUTPUT") == $'lintro-version=999.0.0\nlintro-source=action manifest\n'* ]]
}

@test "a crash before the report is no verdict and shows its output safely" {
	export CRASH=1
	run bash "$GITHUB_ACTION_PATH/check.sh"
	[[ $status == 3 ]]
	[[ $(cat "$GITHUB_OUTPUT") == *$'lintro-source=action manifest\nverdict=no-verdict\nexit-code=3' ]]
	local token
	token=$(sed -n 's/^::stop-commands:://p' <<<"$output")
	[[ $output == *"::stop-commands::$token"*'::error::ImportError: boom'*'##[error]legacy boom'*"::$token::"* ]]
	! grep -qE 'ImportError|legacy boom' "$GITHUB_STEP_SUMMARY"
	! compgen -G "$RUNNER_TEMP/commit-message.*"
}

@test "caller global config and profile settings never reach Lintro" {
	export LINTRO_GLOBAL_CONFIG=/nonexistent LINTRO_PROFILE=1
	run bash "$GITHUB_ACTION_PATH/check.sh"
	[[ $(cat "$RUNNER_TEMP/isolation") == 'off unset' ]]
}

@test "a missing install cannot fall back to another commitlint on PATH" {
	export MISSING=true
	run bash "$GITHUB_ACTION_PATH/check.sh"
	[[ $status == 3 ]]
	[[ $(cat "$GITHUB_OUTPUT") == *$'lintro-source=action manifest\nverdict=no-verdict\nexit-code=3' ]]
	[[ ! -e $RUNNER_TEMP/received ]]
}

@test "the launcher forwards an opted-in config as a single path" {
	export LINTRO_ACTION_INSTALL="$RUNNER_TEMP" LINTRO_ACTION_CONFIG_ROOT="$PWD" CHECK_CONFIG="$PWD/custom file.js"
	mkdir -p "$LINTRO_ACTION_INSTALL/node_modules/.bin"
	cat >"$LINTRO_ACTION_INSTALL/node_modules/.bin/commitlint" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$#:$4"
STUB
	chmod +x "$LINTRO_ACTION_INSTALL/node_modules/.bin/commitlint"
	run bash "$GITHUB_ACTION_PATH/commitlint.sh" --version
	assert_success
	[[ $output == "5:$PWD/custom file.js" ]]
}

@test "a config path through a symlink and .. reaches commitlint resolved" {
	mkdir -p a/b/c
	ln -s a/b/c link
	echo '{}' >a/custom.json
	# Collapsing `..` without following the link would land on this file instead.
	echo '{}' >../custom.json
	run env -i PATH="$PATH" HOME="$PWD" CHECK_CONFIG=link/../../custom.json CHECK_DIRECTORY=. CHECK_MESSAGE=fixture \
		ALLOW_REPO_CONFIG=true GITHUB_ACTION_PATH="$GITHUB_ACTION_PATH" RUNNER_TEMP="$RUNNER_TEMP" \
		GITHUB_WORKSPACE="$PWD" GITHUB_OUTPUT="$GITHUB_OUTPUT" GITHUB_STEP_SUMMARY="$GITHUB_STEP_SUMMARY" \
		bash "$GITHUB_ACTION_PATH/check.sh"
	[[ $status == 1 ]]
	[[ $(sed -n 4p "$RUNNER_TEMP/args") == "$(pwd -P)/a/custom.json" ]]
}

@test "a working directory through a symlink and .. reaches commitlint resolved" {
	mkdir -p a/b/c
	ln -s a/b/c link
	run env -i PATH="$PATH" HOME="$PWD" CHECK_CONFIG= CHECK_DIRECTORY=link/../.. CHECK_MESSAGE=fixture \
		ALLOW_REPO_CONFIG=true GITHUB_ACTION_PATH="$GITHUB_ACTION_PATH" RUNNER_TEMP="$RUNNER_TEMP" \
		GITHUB_WORKSPACE="$PWD" GITHUB_OUTPUT="$GITHUB_OUTPUT" GITHUB_STEP_SUMMARY="$GITHUB_STEP_SUMMARY" \
		MOCK_CODE=0 bash "$GITHUB_ACTION_PATH/check.sh"
	[[ $status == 0 ]]
	[[ $(cat "$GITHUB_OUTPUT") == *$'lintro-source=action manifest\nverdict=pass\nexit-code=0' ]]
	[[ $(sed -n 2p "$RUNNER_TEMP/args") == "$(pwd -P)/a" ]]
}

# A clean `head` sits beside `head<newline>`, where dropping the newline would land.
newline_config() {
	mkdir head $'head\n'
	echo '{}' >$'head\n/own.js'
	ln -s $'head\n/own.js' linked.js
}

run_newline_config() {
	run env -i PATH="$PATH" HOME="$PWD" CHECK_CONFIG="$1" CHECK_DIRECTORY=. CHECK_MESSAGE=fixture \
		ALLOW_REPO_CONFIG=true GITHUB_ACTION_PATH="$GITHUB_ACTION_PATH" RUNNER_TEMP="$RUNNER_TEMP" \
		GITHUB_WORKSPACE="$PWD" GITHUB_OUTPUT="$GITHUB_OUTPUT" GITHUB_STEP_SUMMARY="$GITHUB_STEP_SUMMARY" \
		MOCK_CODE=0 bash "$GITHUB_ACTION_PATH/check.sh"
}

assert_newline_refused() {
	[[ $status == 2 ]] || return 1
	[[ $(cat "$GITHUB_OUTPUT") == $'lintro-version=\nlintro-source=not run (skipped)\nverdict=usage-error\nexit-code=2' ]] || return 1
	[[ ! -e $RUNNER_TEMP/received ]]
}

@test "a config in a directory ending in a newline is refused" {
	newline_config
	run_newline_config $'head\n/own.js'
	assert_newline_refused
}

@test "a symlinked config resolving under a newline directory is refused" {
	newline_config
	run_newline_config linked.js
	assert_newline_refused
}

@test "the shell refuses newline paths even if input validation lets them through" {
	: >"$RUNNER_TEMP/actions/_lib/inputs.py"
	newline_config
	for config in $'head\n/own.js' linked.js; do
		: >"$GITHUB_OUTPUT"
		run_newline_config "$config"
		assert_newline_refused
	done
}

@test "the built-in preset turns off commitlint's default ignores" {
	cat >"$RUNNER_TEMP/bin/commitlint" <<'STUB'
#!/usr/bin/env bash
cp "$2/.commitlintrc.json" "$RUNNER_TEMP/preset"
STUB
	run bash "$GITHUB_ACTION_PATH/check.sh"
	assert_success
	jq -e '.defaultIgnores == false and .extends == ["@commitlint/config-conventional"]' "$RUNNER_TEMP/preset"
}

@test "an incomplete manifest stops before a title can pass" {
	echo '{"schema":1}' >"$RUNNER_TEMP/actions/runtime.json"
	run bash "$GITHUB_ACTION_PATH/check.sh"
	[[ $status == 3 ]]
	[[ $(cat "$GITHUB_OUTPUT") == $'lintro-version=\nlintro-source=rejected\nverdict=no-verdict\nexit-code=3' ]]
	[[ ! -e $RUNNER_TEMP/received ]]
}

@test "even a well-formed custom config is refused with a GitHub token" {
	export CHECK_CONFIG=custom.js ALLOW_REPO_CONFIG=true GITHUB_TOKEN=fixture
	touch custom.js
	run bash "$GITHUB_ACTION_PATH/check.sh"
	[[ $status == 2 ]]
	[[ $(cat "$GITHUB_OUTPUT") == $'lintro-version=\nlintro-source=not run (skipped)\nverdict=usage-error\nexit-code=2' ]]
	[[ ! -e $RUNNER_TEMP/received ]]
}

@test "an archive checksum mismatch fails before extraction" {
	export PAYLOAD=tampered
	run bash "$GITHUB_ACTION_PATH/check.sh"
	[[ $status == 3 && $output == *'Could not download or verify uv.tar.gz'* ]]
	[[ ! -e $RUNNER_TEMP/received ]]
}

@test "publishing failure cannot turn a clean check green" {
	export MOCK_CODE=0 GITHUB_STEP_SUMMARY="$PWD"
	run bash "$GITHUB_ACTION_PATH/check.sh"
	assert_failure
	[[ $(cat "$GITHUB_OUTPUT") == *$'lintro-source=action manifest\nverdict=pass\nexit-code=0' ]]
}

@test "the config checkout is inspected independently from the working directory" {
	git init -q head
	touch head/own.js
	printf '[http "https://github.com/"]\n\textraheader = AUTHORIZATION: fixture\n' >>head/.git/config
	run env -i PATH="$PATH" HOME="$PWD" CHECK_CONFIG=head/own.js CHECK_DIRECTORY=. CHECK_MESSAGE=fixture \
		ALLOW_REPO_CONFIG=true GITHUB_ACTION_PATH="$GITHUB_ACTION_PATH" RUNNER_TEMP="$RUNNER_TEMP" \
		GITHUB_WORKSPACE="$PWD" GITHUB_OUTPUT="$GITHUB_OUTPUT" GITHUB_STEP_SUMMARY="$GITHUB_STEP_SUMMARY" \
		bash "$GITHUB_ACTION_PATH/check.sh"
	[[ $status == 2 && $output == *'Git credentials'* ]]
	[[ ! -e $RUNNER_TEMP/received ]]
}

@test "unrelated tokenizer setting and a plain global helper permit opt-in" {
	echo '{}' >custom.json
	printf '[credential]\n\thelper = manager\n' >.gitconfig
	run env -i PATH="$PATH" HOME="$PWD" CHECK_CONFIG=custom.json CHECK_DIRECTORY=. CHECK_MESSAGE=fixture \
		TOKENIZERS_PARALLELISM=false ALLOW_REPO_CONFIG=true GITHUB_ACTION_PATH="$GITHUB_ACTION_PATH" RUNNER_TEMP="$RUNNER_TEMP" \
		GITHUB_WORKSPACE="$PWD" GITHUB_OUTPUT="$GITHUB_OUTPUT" GITHUB_STEP_SUMMARY="$GITHUB_STEP_SUMMARY" \
		bash "$GITHUB_ACTION_PATH/check.sh"
	[[ $status == 1 && $output == *findings* ]]
	[[ $(cat "$RUNNER_TEMP/received") == fixture ]]
}

@test "the classifier skips only an unrelated diff" {
	cat >"$RUNNER_TEMP/bin/git" <<'STUB'
#!/usr/bin/env bash
[[ $* == 'diff --quiet HEAD^1 HEAD -- actions/ scripts/ci/update_action_runtime.py .github/workflows/commit-message-pr.yml' ]] || exit 2
exit "$DIFF"
STUB
	chmod +x "$RUNNER_TEMP/bin/git"
	for code in 0 1 128; do
		run env DIFF="$code" bash "$GITHUB_ACTION_PATH/tests/changes.sh"
		assert_success
	done
	[[ $(cat "$GITHUB_OUTPUT") == $'run=false\nrun=true\nrun=true' ]]
}

@test "the matrix rejects a successful step with a findings verdict" {
	export EXPECTED=findings/1 VERDICT=findings CODE=1
	run env OUTCOME=success python3 -I "$GITHUB_ACTION_PATH/tests/self_test.py" step
	assert_failure
	run env OUTCOME=failure python3 -I "$GITHUB_ACTION_PATH/tests/self_test.py" step
	assert_success
}

@test "the result accepts a deliberate skip and fails a missing title job" {
	export CHANGES=success TITLE=skipped
	run env RUN_CHECKS=false MATRIX=skipped python3 -I "$GITHUB_ACTION_PATH/tests/self_test.py" result
	assert_success
	run env RUN_CHECKS=true MATRIX=success python3 -I "$GITHUB_ACTION_PATH/tests/self_test.py" result
	assert_failure
}

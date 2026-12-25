#!/usr/bin/env bats
# Exercise both write paths against a temporary tree and recorded commands.

load "../../helpers/common"

setup() {
	cd "$BATS_TEST_TMPDIR"
	export PATH="$PWD/bin:$PATH" LOG="$PWD/commands" TREE="$PWD"
	export GITHUB_REPOSITORY=lgtm-hq/py-lintro GITHUB_RUN_ID=123 GITHUB_SERVER_URL=https://github.com
	export SCRIPT="$PROJECT_ROOT/scripts/ci/open-action-runtime-pr.sh"
	export TAGGER="$PROJECT_ROOT/scripts/ci/tag-action-release.sh"
	mkdir -p bin .lgtm-ci-tooling/scripts/ci/git scripts/ci
	ln -s "$PROJECT_ROOT/scripts/ci/mirror" scripts/ci/mirror
	cp -R "$PROJECT_ROOT/actions" .
	jq '.lintro="0.188.2"' actions/runtime.json >target.json
	cp target.json actions/runtime.json
	# The tagger rejects a lock that disagrees with the pinned lintro version.
	sed 's/^lintro==[0-9.]*/lintro==0.188.2/' \
		"$PROJECT_ROOT/actions/commit-message/requirements.txt" >actions/commit-message/requirements.txt
	mkdir base
	cp actions/runtime.json actions/commit-message/{package.json,bun.lock} base/
	touch "$LOG"
	cat >bin/gh <<'STUB'
#!/usr/bin/env bash
echo "$*" >>"$LOG"
if [[ $* == *vnd.github.raw* ]]; then
	file=${2%\?ref=mainsha}
	exec cat "base/${file##*/}"
fi
case "$1 $2" in
'pr list') if [[ -f open ]]; then printf '42\tproposal\n'; fi ;;
'pr create') touch open ;;
'pr edit') [[ $3 == 42 ]] ;;
'api repos/lgtm-hq/py-lintro/commits/main') echo mainsha ;;
'api '*ref=mainsha) echo "${MAIN_PIN:-0.9.9}" ;;
'api '*ref=proposal) cat pending ;;
*) exit 7 ;;
esac
STUB
	cat >.lgtm-ci-tooling/scripts/ci/git/create-signed-commit.sh <<'STUB'
echo "signed $*" >>"$LOG"
jq -r .lintro actions/runtime.json >pending
STUB
	cat >bin/git <<'STUB'
#!/usr/bin/env bash
echo "$*" >>"$LOG"
case "$1" in
rev-parse) if [[ $2 == --show-toplevel ]]; then echo "$TREE"; else echo abc123; fi ;;
fetch|tag) exit 0 ;;
merge-base)
	if [[ $4 == origin/main ]]; then [[ $3 == abc123 && -z ${OFF_MAIN:-} ]]; else [[ -z ${BACKWARDS:-} ]]; fi
	;;
ls-remote) echo "${TAGS:-}" ;;
show-ref) [[ -n ${LOCAL_TAG:-} ]] ;;
show)
	if [[ $2 == abc123:actions/runtime.json ]]; then cat target.json; else cat "${2#abc123:}"; fi
	;;
*) exit 8 ;;
esac
STUB
	cat >bin/docker <<'STUB'
#!/usr/bin/env bash
echo "$*" >>"$LOG"
if [[ $* == *--format* ]]; then
	key=app_digest
	[[ $* == *py-lintro-ai* ]] && key=ai_digest
	if [[ -n ${OTHER_VERSION:-} ]]; then echo '{"digest":"sha256:other"}'; else jq "{digest: .$key}" "$TREE/target.json"; fi
	exit
fi
if [[ $* == *py-lintro-ai* && -n ${BAD_INDEX:-} ]]; then echo '{}'; exit; fi
echo '{"mediaType":"application/vnd.oci.image.index.v1+json","manifests":[{"platform":{"os":"linux","architecture":"amd64"}},{"platform":{"os":"linux","architecture":"arm64"}}]}'
STUB
	cat >bin/curl <<'STUB'
#!/usr/bin/env bash
echo "$*" >>"$LOG"
[[ -z ${NO_WHEEL:-} ]] && echo '{"urls":[{"packagetype":"bdist_wheel"}]}'
STUB
	cat >bin/lgtm-ai <<'STUB'
#!/usr/bin/env bash
echo "lgtm-ai $*" >>"$LOG"
STUB
	chmod +x bin/*
}

@test "two releases update one proposal on main and a late older job cannot replace it" {
	run bash "$SCRIPT"
	assert_success
	jq '.lintro="0.188.10"' target.json >actions/runtime.json
	sed -i.bak 's/^lintro==[0-9.]*/lintro==0.188.10/' actions/commit-message/requirements.txt
	run bash "$SCRIPT"
	assert_success
	cp target.json actions/runtime.json
	mv actions/commit-message/requirements.txt.bak actions/commit-message/requirements.txt
	run bash "$SCRIPT"
	assert_success
	[[ $(grep -c '^pr create ' "$LOG") == 1 ]]
	[[ $(grep -c '^signed --mode reset --base mainsha --branch chore/action-runtime ' "$LOG") == 2 ]]
	grep -q '^pr edit 42 .*v0.188.10' "$LOG"
	[[ $(cat pending) == 0.188.10 ]]
}

@test "older release rerun after a newer merge leaves main untouched" {
	export MAIN_PIN=0.188.10
	run bash "$SCRIPT"
	assert_success
	grep -q -- '--state all' "$LOG"
	! grep -Eq '^signed|^pr (create|edit)' "$LOG"
}

@test "rerun of a merged release creates no duplicate" {
	export MAIN_PIN
	MAIN_PIN=$(jq -r .lintro target.json)
	run bash "$SCRIPT"
	assert_success
	[[ $output == *'already pins'* ]]
	[[ ! -f pending && ! -f open ]]
}

@test "a main tip with other locks or newer tool pins receives no commit" {
	jq '.dependencies["@commitlint/cli"]="99.0.0"' actions/commit-message/package.json >base/package.json
	run bash "$SCRIPT"
	assert_failure
	[[ $output == *'commitlint dependencies disagree'*'proposal mismatch'* ]]
	cp actions/commit-message/package.json base/
	for tool in uv bun; do
		jq --arg tool "$tool" '.[$tool]="99.0.0"' target.json >base/runtime.json
		run bash "$SCRIPT"
		assert_failure
		[[ $output == *'proposal mismatch'* ]]
	done
	! grep -Eq '^signed|^pr (create|edit)' "$LOG"
}

@test "failed manifest read stops before any write" {
	export MAIN_PIN=invalid
	run bash "$SCRIPT"
	assert_failure
	[[ ! -f pending ]]
}

@test "first release defaults to a dry run and validates both indexes at the target" {
	echo '{}' >actions/runtime.json
	run bash "$TAGGER" 2.0.0 abc123
	assert_success
	[[ $output == *'git tag actions-v2.0.0 abc123'* ]]
	grep -Fq "py-lintro@$(jq -r .app_digest target.json)" "$LOG"
	grep -Fq "py-lintro-ai@$(jq -r .ai_digest target.json)" "$LOG"
	grep -Fq "pypi.org/pypi/lintro/$(jq -r .lintro target.json)/json" "$LOG"
	! grep -Eq '^tag |^lgtm-ai' "$LOG"
}

@test "only the next numeric patch or minor can be pushed via the bot" {
	export TAGS=$'aaa\trefs/tags/actions-v2.0.10\nbbb\trefs/tags/actions-v2.0.9'
	for version in 2.0.10 2.0.12 2.1.1 3.0.0; do
		run bash "$TAGGER" "$version" --push
		assert_failure
	done
	run bash "$TAGGER" 2.1.0
	assert_success
	run env BACKWARDS=1 bash "$TAGGER" 2.0.11 --push
	assert_failure
	[[ $output == *'older than actions-v2.0.10'* ]]
	run bash "$TAGGER" 2.0.11 --push
	assert_success
	[[ $(grep -c '^tag ' "$LOG") == 1 ]]
	grep -q '^lgtm-ai git push origin refs/tags/actions-v2.0.11$' "$LOG"
}

@test "off-main commit, existing local tag, missing wheel, invalid index, another version's digest or bad schema prevent tagging" {
	for reason in OFF_MAIN LOCAL_TAG NO_WHEEL BAD_INDEX OTHER_VERSION; do
		run env "$reason=1" bash "$TAGGER" 2.0.0 --push
		assert_failure
	done
	echo '{"schema":2}' >target.json
	run bash "$TAGGER" 2.0.0 --push
	assert_failure
	[[ $output == *'unsupported runtime schema'* ]]
	! grep -Eq '^tag |^lgtm-ai' "$LOG"
}

@test "a stale lock in the selected tree blocks an action tag" {
	echo 'lintro==0.0.0' >actions/commit-message/requirements.txt
	run bash "$TAGGER" 2.0.0 --push
	assert_failure
	[[ $output == *'hashed Python requirement'* ]]
	! grep -Eq '^tag |^lgtm-ai' "$LOG"
}

@test "runtime generation rejects a corrupt uv before running a compiler" {
	mkdir docker
	cp "$PROJECT_ROOT/docker/tools.Dockerfile" docker/
	cp "$PROJECT_ROOT/scripts/ci/ai_tools_arg_pin.py" scripts/ci/
	cat >bin/curl <<'STUB'
#!/usr/bin/env bash
printf 'corrupt' >"${!#}"
STUB
	cat >bin/tar <<'STUB'
#!/usr/bin/env bash
touch "$TREE/extracted"
STUB
	chmod +x bin/tar
	run bash "$PROJECT_ROOT/scripts/ci/generate-action-runtime.sh"
	assert_failure
	[[ ! -e extracted ]]
}

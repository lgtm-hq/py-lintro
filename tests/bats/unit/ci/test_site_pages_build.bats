#!/usr/bin/env bats
# SPDX-License-Identifier: MIT
# Purpose: Pages builds bootstrap Python without depending on runner-installed uv.

load "../../helpers/common"

setup() {
	setup_temp_dir
	export PAGES_FIXTURE="${BATS_TEST_TMPDIR}/repo"
	export TMPDIR="${BATS_TEST_TMPDIR}/temporary"
	mkdir -p "$PAGES_FIXTURE/scripts/ci/site" "$PAGES_FIXTURE/docker" "$TMPDIR" "${BATS_TEST_TMPDIR}/bin"
	cp "$PROJECT_ROOT/scripts/ci/site/build-pages.sh" "$PAGES_FIXTURE/scripts/ci/site/"
	cp "$PROJECT_ROOT/scripts/ci/read-tools-uv-version.sh" "$PAGES_FIXTURE/scripts/ci/"
	echo 'ARG UV_VERSION=1.2.3' >"$PAGES_FIXTURE/docker/tools.Dockerfile"
	mkdir "$PAGES_FIXTURE/.venv"
	echo 'contributor environment' >"$PAGES_FIXTURE/.venv/keep"
	cat >"${BATS_TEST_TMPDIR}/bin/python3" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
[[ "$1 $2" == '-m venv' ]]
mkdir -p "$3/bin"
cat >"$3/bin/python" <<'PIP'
#!/usr/bin/env bash
set -euo pipefail
[[ "$*" == '-m pip install --disable-pip-version-check uv==1.2.3' ]]
cp "$PAGES_FIXTURE/uv-fixture" "$(dirname "$0")/uv"
PIP
chmod +x "$3/bin/python"
SH
	cat >"$PAGES_FIXTURE/uv-fixture" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
[[ "$*" == "sync --project $PAGES_FIXTURE --frozen --no-dev" ]]
[[ "$UV_PROJECT_ENVIRONMENT" == "$TMPDIR"/*/project ]]
if [[ "${SYNC_FAILURE:-0}" != 0 ]]; then exit "$SYNC_FAILURE"; fi
mkdir -p "$UV_PROJECT_ENVIRONMENT"
echo 'runtime ready' >"$UV_PROJECT_ENVIRONMENT/ready"
SH
	cat >"$PAGES_FIXTURE/scripts/ci/site/build.sh" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
[[ "$(cat "$UV_PROJECT_ENVIRONMENT/ready")" == 'runtime ready' ]]
if [[ "${BUILD_FAILURE:-0}" != 0 ]]; then exit "$BUILD_FAILURE"; fi
mkdir -p "$PAGES_FIXTURE/dist"
echo '<h1>Pages build complete</h1>' >"$PAGES_FIXTURE/dist/index.html"
SH
	chmod +x "${BATS_TEST_TMPDIR}/bin/python3" "$PAGES_FIXTURE/uv-fixture" "$PAGES_FIXTURE/scripts/ci/site/build.sh"
	export PATH="${BATS_TEST_TMPDIR}/bin:${PATH}"
}

@test "Pages bootstrap produces site output and preserves the contributor environment" {
	run bash "$PAGES_FIXTURE/scripts/ci/site/build-pages.sh"
	assert_success
	run cat "$PAGES_FIXTURE/dist/index.html" "$PAGES_FIXTURE/.venv/keep"
	assert_output --partial '<h1>Pages build complete</h1>'
	assert_output --partial 'contributor environment'
	run ls -A "$TMPDIR"
	assert_output ''
}

@test "Pages bootstrap dependency failure stops the build and removes temporary environments" {
	export SYNC_FAILURE=23
	run bash "$PAGES_FIXTURE/scripts/ci/site/build-pages.sh"
	assert_equal "$status" 23
	[[ ! -e "$PAGES_FIXTURE/dist" ]]
	run ls -A "$TMPDIR"
	assert_output ''
}

@test "Pages bootstrap preserves build failure and cleans up its environments" {
	export BUILD_FAILURE=42
	run bash "$PAGES_FIXTURE/scripts/ci/site/build-pages.sh"
	assert_equal "$status" 42
	[[ ! -e "$PAGES_FIXTURE/dist" ]]
	run ls -A "$TMPDIR"
	assert_output ''
}

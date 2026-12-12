#!/usr/bin/env bash
set -euo pipefail

# smoke-test-semgrep-scan.sh - run a real semgrep scan inside a lintro image
#
# `semgrep --version` never reaches the code path that crashed under CPython
# 3.15 with an unlimited hard stack limit (semgrep/semgrep#11979, fixed in
# semgrep 1.189.0), so the build-time version checks cannot catch a regression
# there. This script scans a known violation with a local rule and fails unless
# the expected rule id and file come back.
#
# The stack limit is set where the container is launched, because a non-root
# process cannot raise a finite hard limit: `--ulimit stack=8388608:-1` gives
# an 8 MiB soft limit and an unlimited hard limit, which is what docker run
# hands every container on a stock Docker daemon.
#
# Before the scan it runs the check this script took over from the workflows'
# `smoke-test` input, unchanged in what it exercises: an application image
# (one whose entrypoint is entrypoint.sh) runs `lintro --version` through that
# entrypoint and its privilege drop; the tools image (no entrypoint) runs
# `bun --version`. Both checks must pass.
#
# The scan runs offline (`--network none`, `--metrics off`, a local rule file)
# and as the image's non-root user. An application image must ship `lintro`;
# only the tools image, which carries the toolchain but not the user, falls
# back to uid 1000, and only when `getent` reports the user absent.
#
# Called two ways:
#   - by .github/workflows/docker-{tools-publish,tools-candidate,
#     tools-promote,build-publish}.yml through the reusable-docker
#     `smoke-test-script` input, once per platform staging image, with
#     IMAGE and PLATFORM set (docker-build-publish.yml backfills of old
#     tags keep the `smoke-test` input, because the old checkout has no
#     copy of this script);
#   - by .github/workflows/docker-ci.yml against the CI-built image, with
#     IMAGE set and PLATFORM unset (the runner's native platform).
#
# Environment:
#   IMAGE      Fully qualified image reference (required)
#   PLATFORM   Platform being validated, e.g. linux/arm64 (optional)
#   REGISTRY   Registry host (unused here; set by the reusable)

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
	cat <<'EOF'
Usage: smoke-test-semgrep-scan.sh [--help]

Semgrep Image Smoke Test
Runs the image's version check (`lintro --version` through the entrypoint of
an application image, `bun --version` in the tools image), then scans a known
violation with a local rule inside the image, under an 8 MiB soft / unlimited
hard stack limit, as the image's non-root user.

Options:
  --help, -h     Show this help message

Environment:
  IMAGE      Fully qualified image reference (required)
  PLATFORM   Platform being validated, e.g. linux/arm64 (optional)
EOF
	exit 0
fi

if [[ -z "${IMAGE:-}" ]]; then
	echo "ERROR: IMAGE is required" >&2
	exit 1
fi

PLATFORM_ARGS=()
LABEL="native"
if [[ -n "${PLATFORM:-}" ]]; then
	PLATFORM_ARGS=(--platform "$PLATFORM")
	LABEL="$PLATFORM"
fi

RULE_ID="lintro-image-smoke-eval"
FIXTURE_FILE="violation.py"

# `timeout` bounds each invocation: a hung semgrep must fail the smoke test
# instead of holding the job until the runner timeout.
run_container() {
	# The `+` expansion keeps an empty PLATFORM_ARGS valid under `set -u` on
	# bash < 4.4.
	timeout 300 docker run --rm ${PLATFORM_ARGS[@]+"${PLATFORM_ARGS[@]}"} "$@"
}

# Classify the image by its entrypoint: the application images (full, AI)
# start through entrypoint.sh; the tools image has none. LINTRO_TOOLS_IMAGE
# cannot tell them apart, because the application images inherit it.
if ! entrypoint="$(docker image inspect --format '{{json .Config.Entrypoint}}' "$IMAGE")"; then
	echo "ERROR: ${LABEL}: cannot inspect ${IMAGE}" >&2
	exit 1
fi
if [[ "$entrypoint" == *entrypoint.sh* ]]; then
	IMAGE_KIND="application"
	VERSION_CHECK=(lintro --version)
else
	IMAGE_KIND="tools"
	VERSION_CHECK=(bun --version)
fi

echo "==> ${LABEL}: ${IMAGE_KIND} image: ${VERSION_CHECK[*]}"
# No --entrypoint override: an application image must answer through its own
# entrypoint, exactly as `docker run <image> lintro --version` did before.
if ! run_container "$IMAGE" "${VERSION_CHECK[@]}"; then
	echo "ERROR: ${LABEL}: '${VERSION_CHECK[*]}' failed in ${IMAGE}" >&2
	exit 1
fi

# Resolve the non-root user the image ships. getent exits 2 when the key is
# absent; any other non-zero status (docker, timeout, a broken image) is a
# failure, never a reason to scan as a different user.
set +e
getent_output="$(run_container --entrypoint getent "$IMAGE" passwd lintro 2>&1)"
getent_status=$?
set -e
if [[ $getent_status -eq 0 ]]; then
	RUN_USER="lintro"
elif [[ $getent_status -eq 2 && "$IMAGE_KIND" == "tools" ]]; then
	RUN_USER="1000:1000"
elif [[ $getent_status -eq 2 ]]; then
	echo "ERROR: ${LABEL}: application image ${IMAGE} has no lintro user" >&2
	exit 1
else
	echo "ERROR: ${LABEL}: looking up the lintro user failed (exit ${getent_status})" >&2
	if [[ -n "$getent_output" ]]; then
		echo "$getent_output" >&2
	fi
	exit 1
fi
echo "==> ${LABEL}: scanning as ${RUN_USER}"

workdir="$(mktemp -d)"
trap 'rm -rf "$workdir"' EXIT
mkdir -p "$workdir/src"
cat >"$workdir/rules.yml" <<EOF
rules:
  - id: ${RULE_ID}
    languages: [python]
    severity: ERROR
    message: eval() call found
    pattern: eval(...)
EOF
printf 'def run(expression):\n    return eval(expression)\n' \
	>"$workdir/src/${FIXTURE_FILE}"
# mktemp creates the directory 0700; the container user is not the runner.
chmod -R a+rX "$workdir"

stderr_file="$workdir/stderr.txt"
set +e
output="$(
	run_container \
		--ulimit stack=8388608:-1 \
		--network none \
		--user "$RUN_USER" \
		--tmpfs /tmp:rw,mode=1777 \
		--env HOME=/tmp \
		--volume "$workdir:/smoke:ro" \
		--entrypoint semgrep \
		"$IMAGE" \
		scan --config /smoke/rules.yml --metrics off --disable-version-check \
		--json --quiet /smoke/src 2>"$stderr_file"
)"
status=$?
set -e

if [[ $status -ne 0 ]]; then
	echo "ERROR: ${LABEL}: semgrep exited ${status}" >&2
	# With --json --quiet semgrep reports its own errors in the JSON on stdout.
	if [[ -n "$output" ]]; then
		echo "$output" >&2
	fi
	cat "$stderr_file" >&2
	exit 1
fi

# The check_id carries a prefix derived from the rule file's directory, so the
# rule id is matched as a suffix.
if ! jq -e \
	--arg rule "$RULE_ID" --arg file "$FIXTURE_FILE" \
	'(.errors | length == 0)
	and (.results | length == 1)
	and (.results[0].check_id | endswith($rule))
	and (.results[0].path | endswith("/" + $file))' \
	<<<"$output" >/dev/null; then
	echo "ERROR: ${LABEL}: semgrep did not report ${RULE_ID} in ${FIXTURE_FILE}" >&2
	echo "$output" >&2
	cat "$stderr_file" >&2
	exit 1
fi

echo "==> ${LABEL}: semgrep reported ${RULE_ID} in ${FIXTURE_FILE}"

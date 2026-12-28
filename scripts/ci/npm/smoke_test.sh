#!/usr/bin/env bash
# smoke_test.sh
# Install the staged lintro launcher with its platform package and run a real
# check through it, on the oldest system the binary supports (#3908). Runs
# against locally packed tarballs, before anything is published to a registry.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
NPM_DIR="$REPO_ROOT/npm"
# shellcheck source=../../utils/utils.sh disable=SC1091
source "$SCRIPT_DIR/../../utils/utils.sh"

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
	cat <<'EOF'
Smoke-test the staged lintro npm launcher.

Usage: smoke_test.sh

Packs the meta-package and the @lgtm-hq/lintro-<platform> package matching the
host, then runs smoke_installed_launcher.mjs, which installs both into a scratch
project and asserts the version, a real check (output and exit status) and that
only the installed platform package can have answered.

macOS runs it on the host with a minimal environment. Linux runs it in the
glibc floor image scripts/build/glibc_floor.py names, with the host's Node.js
mounted; that Node.js must itself run there (Node 24 does, Node 26 needs
libatomic, which the image lacks). Needs Docker on Linux.

Requires the platform binary in npm/<platform>/bin/lintro and synced manifests:
run stage_binaries.py and sync_npm_version.py first.
EOF
	exit 0
fi

platform_key="$(node -p 'process.platform + "-" + process.arch')"
if [[ "$platform_key" != "${EXPECTED_PLATFORM:-$platform_key}" ]]; then
	log_error "Expected $EXPECTED_PLATFORM, running on $platform_key"
	exit 1
fi
platform_dir="$NPM_DIR/$platform_key"
if [[ ! -d "$platform_dir" ]]; then
	log_error "Unsupported host platform for smoke test: $platform_key"
	exit 1
fi
if [[ ! -f "$platform_dir/bin/lintro" ]]; then
	log_error "Platform binary not staged: $platform_dir/bin/lintro (run stage_binaries.py)"
	exit 1
fi

workdir="$(mktemp -d)"
trap 'rm -rf "$workdir"' EXIT
mkdir "$workdir/home" "$workdir/tmp"

meta_tarball="$(cd "$NPM_DIR/lintro" && npm pack --pack-destination "$workdir" | tail -n1)"
platform_tarball="$(cd "$platform_dir" && npm pack --pack-destination "$workdir" | tail -n1)"
cp "$SCRIPT_DIR/smoke_installed_launcher.mjs" "$workdir/"
# The staged bytes, for the installed binary to be compared with.
cp "$platform_dir/bin/lintro" "$workdir/staged-binary"

# The real check needs a tool to run. Prettier is plain JavaScript, so the one
# Renovate-managed pin works on every platform.
prettier="$(node -p 'require(process.argv[1]).devDependencies.prettier' "$REPO_ROOT/package.json")"
node_bin="$(dirname "$(node -p process.execPath)")"
args=("$meta_tarball" "$platform_tarball" "prettier@$prettier")

if [[ "$platform_key" != linux-* ]]; then
	cd "$workdir"
	env -i HOME="$workdir/home" TMPDIR="$workdir/tmp" PATH="$node_bin:/usr/bin:/bin" \
		node smoke_installed_launcher.mjs "${args[@]}"
	exit 0
fi

floor_glibc="$(python3 "$REPO_ROOT/scripts/build/glibc_floor.py" show glibc)"
floor_image="$(python3 "$REPO_ROOT/scripts/build/glibc_floor.py" show floor-image)"
docker_pull_with_retry "$floor_image"
docker run --rm --init \
	--user "$(id -u):$(id -g)" \
	--volume "$(dirname "$node_bin"):/opt/node:ro" \
	--volume "$workdir:$workdir" \
	--workdir "$workdir" \
	--env HOME="$workdir/home" \
	--env TMPDIR="$workdir/tmp" \
	--env PATH="/opt/node/bin:/usr/bin:/bin" \
	--env EXPECTED_GLIBC="$floor_glibc" \
	"$floor_image" \
	node smoke_installed_launcher.mjs "${args[@]}"

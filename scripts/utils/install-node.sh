#!/usr/bin/env bash
set -euo pipefail

# install-node.sh - install the pinned Node.js runtime of the lintro tools image
#
# The Node-based linters in the tools image (commitlint, prettier,
# markdownlint-cli2, spectral, astro check, svelte-check, ...) run on real
# Node.js. Bun stays the package installer (`bun add -g`), but it is no longer
# `node`: Bun auto-installs a missing module from the registry at run time,
# which made those tools download packages while linting (#3619).
#
# The tarball is checked against a sha256 pinned in the repository for each
# architecture (docker/tools.Dockerfile), never against a SHASUMS256.txt
# fetched from the same origin as the tarball. The pins were taken from
# SHASUMS256.txt after verifying its clearsign signature with the Node.js
# release keys (https://github.com/nodejs/release-keys); do the same when
# bumping NODE_VERSION. Renovate bumps the version only, so a bump fails closed
# here until both hashes are updated.
#
# Layout:
#   $NODE_PREFIX/            the unpacked distribution (bin/node, bin/npm, ...)
#   $NODE_BIN_DIR/node       symlink to $NODE_PREFIX/bin/node
#
# Only `node` is linked onto PATH. npm, npx and corepack stay inside the prefix:
# lintro's registry fallback must not find an `npx` to fetch with, and Bun
# remains the package installer.
#
# Usage:
#   NODE_VERSION=26.15.0 NODE_SHA256_X64=<hash> NODE_SHA256_ARM64=<hash> \
#     ./scripts/utils/install-node.sh

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
	cat <<'EOF'
Usage: install-node.sh [--help]

Node.js Runtime Installation Script
Installs a pinned Node.js release, verified against a sha256 pinned per
architecture, and links `node` (only) into a bin directory.

Options:
  --help, -h     Show this help message

Environment:
  NODE_VERSION        Node.js version, no leading "v"        (required)
  NODE_SHA256_X64     sha256 of node-v<version>-linux-x64.tar.gz   (required)
  NODE_SHA256_ARM64   sha256 of node-v<version>-linux-arm64.tar.gz (required)
  NODE_PREFIX         Install prefix (default /opt/node)
  NODE_BIN_DIR        Directory for the `node` link (default /usr/local/bin)
EOF
	exit 0
fi

PREFIX="${NODE_PREFIX:-/opt/node}"
BIN_DIR="${NODE_BIN_DIR:-/usr/local/bin}"

for name in NODE_VERSION NODE_SHA256_X64 NODE_SHA256_ARM64; do
	if [ -z "${!name:-}" ]; then
		echo "ERROR: $name is required" >&2
		exit 1
	fi
done

case "$(uname -m)" in
x86_64 | amd64)
	ARCH="x64"
	EXPECTED="$NODE_SHA256_X64"
	;;
aarch64 | arm64)
	ARCH="arm64"
	EXPECTED="$NODE_SHA256_ARM64"
	;;
*)
	echo "ERROR: unsupported architecture: $(uname -m)" >&2
	exit 1
	;;
esac

# .tar.gz rather than the smaller .tar.xz: xz-utils is not in the base image.
TARBALL="node-v${NODE_VERSION}-linux-${ARCH}.tar.gz"
URL="https://nodejs.org/dist/v${NODE_VERSION}/${TARBALL}"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

echo "==> Installing Node.js ${NODE_VERSION} (${ARCH}) into ${PREFIX}"
curl -fsSL --retry 5 --retry-all-errors --retry-delay 2 "$URL" -o "${TMP}/${TARBALL}"
echo "${EXPECTED}  ${TMP}/${TARBALL}" | sha256sum -c -

mkdir -p "$PREFIX" "$BIN_DIR"
tar -xzf "${TMP}/${TARBALL}" -C "$PREFIX" --strip-components=1
# C headers (for native addon builds) and man pages/docs have no use at lint
# time.
rm -rf "${PREFIX}/include" "${PREFIX}/share"
chmod -R a+rX "$PREFIX"
ln -sf "${PREFIX}/bin/node" "${BIN_DIR}/node"

# Fail the build if `node` on PATH is not the runtime just installed, or is Bun.
installed="$("${BIN_DIR}/node" --version)"
if [ "$installed" != "v${NODE_VERSION}" ]; then
	echo "ERROR: ${BIN_DIR}/node reports ${installed}, expected v${NODE_VERSION}" >&2
	exit 1
fi
if [ -n "$("${BIN_DIR}/node" -p 'process.versions.bun || ""')" ]; then
	echo "ERROR: ${BIN_DIR}/node is Bun, not Node.js" >&2
	exit 1
fi
echo "==> node ${installed} installed at ${BIN_DIR}/node"

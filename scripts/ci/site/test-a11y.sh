#!/usr/bin/env bash
# Verify the built GitHub Pages site with Chromium and axe WCAG AA rules.
# SPDX-License-Identifier: MIT
set -euo pipefail

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
	echo "Usage: $0 [--help]"
	echo "Build and verify the site with Playwright and axe WCAG AA checks."
	exit 0
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
cd "${ROOT}/apps/site"

bun install --frozen-lockfile
if [[ -n "${CI:-}" ]]; then
	bun x playwright install --with-deps chromium
else
	bun x playwright install chromium
fi
# shellcheck disable=SC1091 # Repository site defaults, resolved from the script root.
source "${ROOT}/scripts/ci/site/defaults.env"
export ASTRO_BASE="${ASTRO_BASE:-${ASTRO_BASE_DEFAULT}}"
bun run build
bun run test:a11y

#!/usr/bin/env bash
# Keep the pinned binary even when the caller opts into repository config.
set -euo pipefail
args=(--cwd "$LINTRO_ACTION_CONFIG_ROOT")
if [[ -n ${CHECK_CONFIG} ]]; then
	args+=(--config "$LINTRO_ACTION_CONFIG_ROOT/$CHECK_CONFIG")
fi
exec "$LINTRO_ACTION_INSTALL/node_modules/.bin/commitlint" "${args[@]}" "$@"

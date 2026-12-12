#!/usr/bin/env bash
# Keep the pinned binary even when the caller opts into repository config.
set -euo pipefail
args=(--cwd "$CONFIG_ROOT")
if [[ -n ${CHECK_CONFIG} ]]; then
	args+=(--config "$CONFIG_ROOT/$CHECK_CONFIG")
fi
exec "$INSTALL/node_modules/.bin/commitlint" "${args[@]}" "$@"

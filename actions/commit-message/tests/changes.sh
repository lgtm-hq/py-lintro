#!/usr/bin/env bash
# Run on a relevant diff or when the merge checkout cannot be compared.
set -euo pipefail
decision=true
if git diff --quiet HEAD^1 HEAD -- actions/ scripts/ci/update_action_runtime.py .github/workflows/commit-message-pr.yml; then
	decision=false
fi
echo "run=$decision" >>"$GITHUB_OUTPUT"

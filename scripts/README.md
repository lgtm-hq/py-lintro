# Scripts Directory

This directory contains utility scripts for development, CI/CD, Docker operations, and
local testing. All scripts are organized into logical subdirectories for easy
navigation.

## 📁 Directory Structure

```text
scripts/
├── build/        # Build and distribution scripts
├── ci/           # CI/CD and GitHub Actions scripts
├── docker/       # Docker-related scripts
├── local/        # Local development scripts
└── utils/        # Utility scripts and shared functions
```

## 🚀 Quick Start

### For New Contributors

<!-- markdownlint-disable MD029 -- numbering restarts after nested blocks -->

1. **Install dependencies:**

```bash
./scripts/utils/install.sh
```

2. **Run tests:**

```bash
./scripts/local/run-tests.sh
```

3. **Use Lintro locally:**

```bash
./scripts/local/local-lintro.sh check --output-format grid
```

### For Docker Users

```bash
# Build and test Docker image
./scripts/docker/docker-test.sh

# Run Lintro in Docker
./scripts/docker/docker-lintro.sh check --output-format grid
```

## 📋 Script Categories

### 📦 Build Scripts (`build/`)

Scripts for building standalone binaries and distribution packages.

| Script                            | Purpose                                                                                                                                                            | Usage                                                                     |
| --------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------- |
| `build_macos.py`                  | Build macOS binary using Nuitka compiler                                                                                                                           | `uv run python scripts/build/build_macos.py`                              |
| `build_linux.py`                  | Build Linux binary using Nuitka compiler                                                                                                                           | `uv run python scripts/build/build_linux.py`                              |
| `generate-man-page.py`            | Generate the lintro(1) man page from Click help                                                                                                                    | `uv run python scripts/generate-man-page.py`                              |
| `generate-tool-options-doc.py`    | Regenerate `docs/tool-options.md` from each plugin's `option_kinds` classification (#3676); run `uv run lintro fmt` afterwards                                     | `uv run python scripts/generate-tool-options-doc.py`                      |
| `generate-readme-tool-summary.py` | Regenerate the supported-tools summary in `README.md` from the plugin registry (#2182); `--check` exits 1 when it is stale                                         | `uv run python scripts/generate-readme-tool-summary.py`                   |
| `verify_built_binary.sh`          | Verify a built binary: `--version`, every exported command run once, the pty AI review, an MCP `initialize` + `tools/list` round trip over stdio (#2577), `--help` | `./scripts/build/verify_built_binary.sh dist/nuitka/lintro`               |
| `drive_mcp_round_trip.py`         | Start the built binary's `lintro mcp` over stdio and complete one JSON-RPC `initialize` + `tools/list` round trip (#2577)                                          | `python3 scripts/build/drive_mcp_round_trip.py dist/nuitka/lintro`        |
| `drive_interactive_review.py`     | Drive the built binary's interactive AI review under a pty and assert the pygments diff rendered (#2514)                                                           | `python3 scripts/build/drive_interactive_review.py dist/nuitka/lintro`    |
| `drive_trivy_gate.py`             | Drive the built binary's Trivy launcher gate (policy cwd, secret finding, timeout kill) via fake and real Trivy (#423)                                             | `python3 scripts/build/drive_trivy_gate.py dist/nuitka/lintro`            |
| `finalize_binary.sh`              | Rename binary, ensure executable, compute SHA256, write the `sha256` step output                                                                                   | `./scripts/build/finalize_binary.sh <source> <target> [label]`            |
| `reuse_release_asset.sh`          | Reuse a release asset whose SHA256 matches this run's checksum artifact instead of rebuilding (#2435)                                                              | `./scripts/build/reuse_release_asset.sh <tag> <asset> <artifact> <dest>`  |
| `upload_release_asset.sh`         | Attach a binary to a release by upload-then-swap, never deleting the live asset first (#2435)                                                                      | `./scripts/build/upload_release_asset.sh <tag> <file> [asset-name]`       |
| `build_linux_in_manylinux.sh`     | Build the Linux binary inside the digest-pinned manylinux_2_28 builder image with `docker run`, from the release runner (#3622)                                    | `./scripts/build/build_linux_in_manylinux.sh <x64\|arm64>`                |
| `manylinux_build.sh`              | In-container half of the Linux build: unpack the static libpython, sync outside the mount, compile with `build_linux.py` (#3622)                                   | run by `build_linux_in_manylinux.sh`                                      |
| `glibc_floor.py`                  | The one statement of the Linux glibc floor (2.28), its GLIBC/GLIBCXX/CXXABI ceilings and the images; gates a binary's launcher and unpacked payload (#3622)        | `python3 scripts/build/glibc_floor.py check dist/nuitka/lintro-linux-x64` |
| `smoke_floor_distro.sh`           | Run `--version`, a real `check` and an MCP round trip with the binary on the floor distro (AlmaLinux 8) (#3622)                                                    | `./scripts/build/smoke_floor_distro.sh dist/nuitka/lintro-linux-x64`      |
| `floor_distro_lintro.sh`          | Stand-in for the binary that runs each invocation in the floor container; used by `smoke_floor_distro.sh` (#3622)                                                  | set up by `smoke_floor_distro.sh`                                         |

### 📦 npm Distribution Scripts (`ci/npm/`)

Scripts that verify and stage the release binaries into the npm meta-package +
per-platform packages. The publish itself (ordered, idempotent, verified before and
after) is lgtm-ci's `reusable-publish-npm-set.yml` (#2632). See the
[npm distribution design](../docs/npm-distribution.md).

| Script                         | Purpose                                                              | Usage                                                                                 |
| ------------------------------ | -------------------------------------------------------------------- | ------------------------------------------------------------------------------------- |
| `sync_npm_version.py`          | Sync/check versions and the launcher's glibc floor in `npm/`         | `python scripts/ci/npm/sync_npm_version.py --version 1.2.3`                           |
| `stage_binaries.py`            | Copy downloaded platform binaries into the npm tree                  | `python scripts/ci/npm/stage_binaries.py --artifacts-dir <dir>`                       |
| `download_release_binaries.sh` | Download release binaries plus `SHA256SUMS` for staging              | `./scripts/ci/npm/download_release_binaries.sh v1.2.3 <dir>`                          |
| `verify_release_binaries.sh`   | Check each downloaded binary's digest and attestation before staging | `BINARIES_DIR=<dir> ATTESTATION_REPO=... ./scripts/ci/npm/verify_release_binaries.sh` |
| `smoke_test.sh`                | Install the staged packages and run a real check (Linux: at floor)   | `./scripts/ci/npm/smoke_test.sh`                                                      |
| `smoke_installed_launcher.mjs` | Install the packed tarballs and assert the launcher's behaviour      | run by `smoke_test.sh`                                                                |
| `write_package_checksums.py`   | Write `SHA256SUMS` over every file npm would pack (reusable input)   | `python scripts/ci/npm/write_package_checksums.py --packages-dir npm --output <file>` |
| `test_launcher.sh`             | Run the npm launcher's unit tests (`bun test npm/lintro`)            | `./scripts/ci/npm/test_launcher.sh`                                                   |

### 🍺 Homebrew Formulas (`ci/homebrew/`)

Formula generation lives in `lgtm-hq/homebrew-tap` (single writer). Release automation
sends a `repository_dispatch` with release facts (version, binary checksums); the tap
renders, validates, and auto-merges `Formula/lintro.rb` (binary) and
`Formula/lintro-full.rb` (PyPI full install). Only release-support helpers remain here
(see Homebrew Scripts below).

### 🪞 Mirror Release Scripts (`ci/mirror/`)

Scripts that sync the `lgtm-hq/lintro-pre-commit` pre-commit mirror on each py-lintro
release (see [pre-commit integration](../docs/pre-commit.md)). Driven by
`.github/workflows/mirror-release.yml`.

| Script                      | Purpose                                                          | Usage                                                                                                            |
| --------------------------- | ---------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| `resolve-version.sh`        | Resolve the release tag/version and prerelease flag              | `RELEASE_TAG=v1.2.3 ./scripts/ci/mirror/resolve-version.sh`                                                      |
| `wait-for-pypi-wheel.sh`    | Poll PyPI until a `bdist_wheel` exists for the version           | `./scripts/ci/mirror/wait-for-pypi-wheel.sh lintro 1.2.3`                                                        |
| `verify_release_wheel.sh`   | Verify the PyPI wheel against the release manifest + attestation | `GH_TOKEN=… VERSION=1.2.3 ATTESTATION_REPO=… DIST_SIGNER_WORKFLOW=… ./scripts/ci/mirror/verify_release_wheel.sh` |
| `bump_pin.py`               | Rewrite/verify the `lintro==X.Y.Z` pin in mirror pyproject       | `python3 scripts/ci/mirror/bump_pin.py --pyproject pyproject.toml --version 1.2.3`                               |
| `publish-mirror-release.sh` | Bump pin, merge the version-bump PR, and tag the mirror          | `GH_TOKEN=… ./scripts/ci/mirror/publish-mirror-release.sh 1.2.3`                                                 |

### 🔧 CI/CD Scripts (`ci/`)

Scripts for GitHub Actions workflows and continuous integration.

| Script                                         | Purpose                                                                                                                                                                        | Usage                                                                                                                      |
| ---------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------- |
| `post-pr-delete-previous.sh`                   | Delete previous PR comments by marker                                                                                                                                          | `./scripts/ci/post-pr-delete-previous.sh --help`                                                                           |
| `lintro-report-generate.sh`                    | Generate comprehensive Lintro reports                                                                                                                                          | `./scripts/ci/lintro-report-generate.sh`                                                                                   |
| `pull-lintro-image.sh`                         | Pull lintro Docker image from GHCR and log digest                                                                                                                              | `./scripts/ci/testing/pull-lintro-image.sh`                                                                                |
| `resolve-lintro-image.sh`                      | Resolve GHCR image for scheduled lintro analysis with sha fallback                                                                                                             | `LINTRO_SHA=<sha> ./scripts/ci/testing/resolve-lintro-image.sh`                                                            |
| `maintenance/delete-ci-ghcr-tags.sh`           | Manually delete a specific ephemeral CI GHCR tag (sole-tag versions)                                                                                                           | `CI_TAG=<tag> ./scripts/ci/maintenance/delete-ci-ghcr-tags.sh`                                                             |
| `maintenance/sweep-ci-ghcr-tags.sh`            | Age-based sweep of ephemeral `ci-*` GHCR tags (weekly ghcr-cleanup)                                                                                                            | `./scripts/ci/maintenance/sweep-ci-ghcr-tags.sh`                                                                           |
| `maintenance/report-workflow-commit-status.sh` | Report a scheduled workflow's verdict as a commit status on main (#2603)                                                                                                       | `STATUS_CONTEXT=ghcr-cleanup JOB_RESULTS=success ./scripts/ci/maintenance/report-workflow-commit-status.sh`                |
| `generate-action-runtime.sh`                   | Verify release archives, compile the action wheel lock and run the manifest generator                                                                                          | `./scripts/ci/generate-action-runtime.sh --help`                                                                           |
| `compile_action_lock.py`                       | Verify the released wheel and compile the hashed Actions lock using the release gate's distribution hashes                                                                     | Called by `generate-action-runtime.sh` with the verified uv executable                                                     |
| `update_action_runtime.py`                     | Generate public action pins from the release checkout, GITHUB_REF_NAME, FULL_DIGEST and AI_DIGEST                                                                              | `python3 -m scripts.ci.update_action_runtime`                                                                              |
| `open-action-runtime-pr.sh`                    | Commit the generated manifest and open its pull request                                                                                                                        | `./scripts/ci/open-action-runtime-pr.sh --help`                                                                            |
| `promote-ci-docker-images.sh`                  | Promote CI-validated image to release tags by digest retag                                                                                                                     | `./scripts/ci/promote-ci-docker-images.sh --help`                                                                          |
| `check-tools-manifest-staleness.sh`            | Refuse promoting a tools-image candidate built from a stale tool manifest                                                                                                      | `CANDIDATE_SHA=<sha> MAIN_SHA=<sha> ./scripts/ci/check-tools-manifest-staleness.sh`                                        |
| `resolve-docker-rolling-tags.sh`               | Allow rolling Docker tags only for the current remote default-branch tip                                                                                                       | `./scripts/ci/resolve-docker-rolling-tags.sh --help`                                                                       |
| `resolve-image-digest.sh`                      | Resolve the nightly dogfood image and the manifest ref to verify it against (#2602); waits for docker-ci's image, falls back to `:main` (#3821)                                | `COMMIT_SHA=<sha> ./scripts/ci/resolve-image-digest.sh --help`                                                             |
| `github_api.py`                                | Read GitHub API JSON and check that run, job and artifact listings are complete                                                                                                | Imported by scripts under `scripts/ci/`                                                                                    |
| `smoke-test-ai-tools.sh`                       | Run every baked agent CLI in the ai-tools staging image                                                                                                                        | `IMAGE=<ref> PLATFORM=linux/arm64 ./scripts/ci/smoke-test-ai-tools.sh`                                                     |
| `smoke-test-semgrep-scan.sh`                   | Run the image's version check, then a real semgrep scan under an unlimited hard stack limit (`#3618`)                                                                          | `IMAGE=<ref> PLATFORM=linux/arm64 ./scripts/ci/smoke-test-semgrep-scan.sh`                                                 |
| `cosign-sign-images.sh`                        | Sign promoted image digests with Cosign keyless OIDC                                                                                                                           | `./scripts/ci/cosign-sign-images.sh --help`                                                                                |
| `verify-image-attestations.sh`                 | Verify the GitHub build-provenance attestation of each staged image digest before promotion (#2562)                                                                            | `IMAGES=$'<image@digest>\n<image@digest>' ./scripts/ci/verify-image-attestations.sh` (one ref per line)                    |
| `write-release-manifest.py`                    | Write the release-manifest artifact (image digests per release image) for the tag pipeline (#2562)                                                                             | `OUTPUT=<path> RUN_ID=<id> BASE_DIGEST=… FULL_DIGEST=… AI_DIGEST=… uv run python scripts/ci/write-release-manifest.py`     |
| `coverage-badge-update.sh`                     | Generate and update coverage badge                                                                                                                                             | `./scripts/ci/coverage-badge-update.sh --help`                                                                             |
| `egress-audit-lite.sh`                         | Audit reachability of allowed endpoints                                                                                                                                        | `./scripts/ci/egress-audit-lite.sh --help`                                                                                 |
| `detect-fork-pr.sh`                            | Detect fork PRs and set `is-fork` output for conditional steps                                                                                                                 | `EVENT_NAME=pull_request ./scripts/ci/detect-fork-pr.sh`                                                                   |
| `binary-build-pr.py`                           | Classify a PR for the Linux binary build and judge the result (`#3071`)                                                                                                        | `python3 scripts/ci/binary-build-pr.py classify`                                                                           |
| `resolve-pipeline-relevance.sh`                | Resolve heavy-pipeline path relevance and set `pipeline` output                                                                                                                | `./scripts/ci/resolve-pipeline-relevance.sh --help`                                                                        |
| `release-bump-only.sh`                         | Classify automated version-bump PRs via diff allowlist (#1362)                                                                                                                 | `./scripts/ci/release-bump-only.sh --help`                                                                                 |
| `dogfood-changed-files.sh`                     | Lint only PR-changed files via lintro Docker (full-repo fallback)                                                                                                              | `./scripts/ci/dogfood-changed-files.sh --help`                                                                             |
| `dogfood-skip-gate.sh`                         | Fail dogfood CI on non-allowlisted skipped tools                                                                                                                               | `LINTRO_IMAGE=<image> ./scripts/ci/dogfood-skip-gate.sh`                                                                   |
| `check-dogfood-skips.py`                       | Validate dogfood skip JSON against the committed allowlist                                                                                                                     | `python3 scripts/ci/check-dogfood-skips.py --help`                                                                         |
| `publish-lint-timings.py`                      | Extract per-tool durations from the dogfood lint JSON report, write `lint-timings.json`, and append a top-5 summary table (#3691)                                              | `python3 scripts/ci/publish-lint-timings.py --help`                                                                        |
| `import_matrix.py`                             | Report lintro's package import matrix and two-way cycles (#2290)                                                                                                               | `uv run python scripts/ci/import_matrix.py`                                                                                |
| `classify-lint-timeout.py`                     | Classify a lintro JSON report as a tool-execution-timeout flake (#1653)                                                                                                        | `python3 scripts/ci/classify-lint-timeout.py --help`                                                                       |
| `classify-nightly-dogfood-failure.py`          | Decide whether a nightly dogfood failure pings the tracker (#2246)                                                                                                             | `python3 scripts/ci/classify-nightly-dogfood-failure.py`                                                                   |
| `evaluate-test-gate.sh`                        | Evaluate upstream compat/coverage/shell/npm results for required-check gate                                                                                                    | `COMPAT_RESULT=success COVERAGE_RESULT=success ./scripts/ci/evaluate-test-gate.sh`                                         |
| `evaluate-code-quality-gate.sh`                | Select effective dogfooding lint attempt for code-quality gate                                                                                                                 | `./scripts/ci/evaluate-code-quality-gate.sh --help`                                                                        |
| `run-code-quality-gate.sh`                     | Evaluate + assert docker-ci code-quality gate for required rollup                                                                                                              | `./scripts/ci/run-code-quality-gate.sh --help`                                                                             |
| `assert-required-check.sh`                     | Fail required check unless upstream reported a passing lint verdict                                                                                                            | `./scripts/ci/assert-required-check.sh --help`                                                                             |
| `is-infra-flake-failure.sh`                    | Classify infra flakes (exit 143, cancelled, passed lint, tool timeout, probe timeout)                                                                                          | `./scripts/ci/is-infra-flake-failure.sh --help`                                                                            |
| `summarize-code-quality-gate.sh`               | Explain an infra-flaked code-quality gate in the job summary (#2296)                                                                                                           | `./scripts/ci/summarize-code-quality-gate.sh --help`                                                                       |
| `refresh-all-checks-gate.py`                   | Re-run a stale red All Checks Gate after a watched workflow recovers on the same SHA (#3201)                                                                                   | `python3 scripts/ci/refresh-all-checks-gate.py --help`                                                                     |
| `fail-on-security-audit.sh`                    | Fail CI when security audit finds vulnerabilities                                                                                                                              | `./scripts/ci/fail-on-security-audit.sh`                                                                                   |
| `free-disk-space.sh`                           | Free disk space before every hosted Docker build; skips unless `RUNNER_ENVIRONMENT` is `github-hosted` (notice when self-hosted, warning when empty in Actions)                | `./scripts/ci/free-disk-space.sh`                                                                                          |
| `memory-sampler.sh`                            | Background vmstat/free memory sampler around binary builds (#1707)                                                                                                             | `./scripts/ci/memory-sampler.sh start <log> <pid-file>`                                                                    |
| `run-with-memory-trace.sh`                     | Run a command with a live memory trace streamed to the job log (#1761)                                                                                                         | `./scripts/ci/run-with-memory-trace.sh <command> [args...]`                                                                |
| `collect-oom-evidence.sh`                      | Best-effort dmesg/journal OOM-killer evidence after a failed build (#1707)                                                                                                     | `./scripts/ci/collect-oom-evidence.sh <output-file>`                                                                       |
| `validate-docker-backfill-inputs.sh`           | Validate workflow-dispatch backfill version/ref inputs                                                                                                                         | `BACKFILL_VERSION=<ver> BACKFILL_REF=<ref> ./scripts/ci/validate-docker-backfill-inputs.sh`                                |
| `resolve-allowed-endpoints.sh`                 | Flatten the shared harden-runner egress allowlist into a job output                                                                                                            | `./scripts/ci/resolve-allowed-endpoints.sh --help`                                                                         |
| `security-comment.sh`                          | Run osv-scanner via lintro in Docker and generate security PR comment                                                                                                          | `./scripts/ci/security-comment.sh --help`                                                                                  |
| `install-osv-scanner.sh`                       | Download and verify osv-scanner with curl exit-23 retries                                                                                                                      | `./scripts/ci/security/install-osv-scanner.sh`                                                                             |
| `check-vuln-suppressions.sh`                   | Verbose wrapper for lgtm-ci vulnerability suppression check                                                                                                                    | `./scripts/ci/security/check-vuln-suppressions.sh`                                                                         |
| `run-ai-review.sh`                             | Dogfood `lintro review` on a PR using trusted base-branch lintro                                                                                                               | `PR_NUMBER=123 ./scripts/ci/run-ai-review.sh`                                                                              |
| `resolve_review_request.py`                    | Gate an `@lintro review` PR comment: write access, open same-repo PR (#2795)                                                                                                   | `COMMENT_BODY=... COMMENTER=u COMMENT_ID=1 PR_NUMBER=1 REPO=o/r GH_TOKEN=... python3 scripts/ci/resolve_review_request.py` |
| `resolve_review_lanes.py`                      | Validate the review-lanes manifest, apply the `LINTRO_AI_PROVIDER` lane selector and `LINTRO_AI_MODEL` override, and publish the chain as step outputs (#2869/#2870, ADR-0011) | `python3 scripts/ci/resolve_review_lanes.py --format json`                                                                 |
| `review_lane_env.py`                           | Bind one review attempt to its resolved lane: exports, credential and competing-credential gate (#2870, ADR-0011)                                                              | `LINTRO_REVIEW_CHAIN='[...]' LINTRO_REVIEW_LANES='{...}' python3 -I scripts/ci/review_lane_env.py --phase env`             |
| `review_state_artifacts.py`                    | Locate a prior AI-review state artifact run across Actions (#2158)                                                                                                             | `python3 scripts/ci/review_state_artifacts.py locate`                                                                      |
| `classify_review_outcome.py`                   | Decide whether a `lintro review` run actually produced a review (#1826), and whether its provenance contradicts the declared lane (#2871)                                      | `python3 scripts/ci/classify_review_outcome.py --status 2 --output-file review.log`                                        |
| `review_lane_verdict.py`                       | Apply ADR-0011 C's verdict rows to a produced review's run record: endpoint, model verification and the auth-failure label (#2871)                                             | `PYTHONPATH=scripts/ci python3 -c "import review_lane_verdict"` (loaded by `classify_review_outcome.py`)                   |
| `review_chain.py`                              | Decide whether the dogfood review walks to the next lane after a failed attempt, and keep the dead-lane list it exports (#2872, ADR-0011 D)                                    | `python3 scripts/ci/review_chain.py decide …` / `… lanes-down …` (called by `run-ai-review.sh`)                            |
| `run-ai-contract-tests.sh`                     | Run a tier of the agent-CLI contract suite in the ai-tools image (#1614)                                                                                                       | `IMAGE=<ref> TIER=1 ./scripts/ci/run-ai-contract-tests.sh`                                                                 |
| `ai_tools_image_pin.py`                        | Resolve the digest-pinned lintro-ai-tools image from the root Dockerfile                                                                                                       | `python3 scripts/ci/ai_tools_image_pin.py`                                                                                 |
| `ai_tools_arg_pin.py`                          | Resolve a pinned agent-CLI/Node version ARG from the ai-tools Dockerfile                                                                                                       | `python3 scripts/ci/ai_tools_arg_pin.py CLAUDE_CODE_VERSION`                                                               |
| `install-claude-cli.sh`                        | Install the pinned `@anthropic-ai/claude-code` CLI on a CI runner (#1894)                                                                                                      | `CLAUDE_CODE_VERSION=$(python3 scripts/ci/ai_tools_arg_pin.py CLAUDE_CODE_VERSION) ./scripts/ci/install-claude-cli.sh`     |
| `install-cursor-agent.sh`                      | Install the pinned Cursor `agent` CLI on a CI runner (#1971)                                                                                                                   | `CURSOR_AGENT_VERSION=$(python3 scripts/ci/ai_tools_arg_pin.py CURSOR_AGENT_VERSION) ./scripts/ci/install-cursor-agent.sh` |
| `install-codex-cli.sh`                         | Install the pinned `@openai/codex` CLI on a CI runner (#2472)                                                                                                                  | `CODEX_VERSION=$(python3 scripts/ci/ai_tools_arg_pin.py CODEX_VERSION) ./scripts/ci/install-codex-cli.sh`                  |
| `restore-codex-session.sh`                     | Restore the Codex ChatGPT-plan session (~/.codex/auth.json) from the CODEX_AUTH_JSON secret (#2472)                                                                            | `CODEX_AUTH_JSON=<base64> ./scripts/ci/restore-codex-session.sh`                                                           |
| `run_smoke.py`                                 | Weekly live API smoke for one provider table row (#2600)                                                                                                                       | `python3 scripts/ci/ai_provider_smoke/run_smoke.py --emit-matrix`                                                          |
| `http_capture.py`                              | Record the SDK's HTTP exchange and describe an empty smoke answer (#2748)                                                                                                      | imported by `run_smoke.py`                                                                                                 |
| `post_error_details.py`                        | Quote provider smoke errors on the deduplicated tracker issue (#2600)                                                                                                          | `python3 scripts/ci/ai_provider_smoke/post_error_details.py --help`                                                        |
| `report-commit-status.sh`                      | Report one provider smoke row as a commit status on main (#2600)                                                                                                               | `SMOKE_NAME=anthropic-api ./scripts/ci/ai_provider_smoke/report-commit-status.sh`                                          |
| `record_cli_fixture.sh`                        | Re-record an agent-CLI replay fixture from the real binary (#2600)                                                                                                             | `./scripts/ci/record_cli_fixture.sh claude`                                                                                |
| `classify-osv-results.py`                      | Classify osv_scanner JSON as ok, vulns, or error for CI status                                                                                                                 | `python3 scripts/ci/classify-osv-results.py osv-results.json`                                                              |
| `check-release-version-skew.py`                | Alarm on post-release PyPI/npm/Homebrew version skew; Homebrew version read from the formula's release url (#1712)                                                             | `python3 scripts/ci/check-release-version-skew.py --help`                                                                  |
| `check-last-publish-green.py`                  | Gate the release version PR on the last version-tag publish being green (#2516)                                                                                                | `python3 scripts/ci/check-last-publish-green.py --help`                                                                    |
| `sync-pinned-release-image.py`                 | Point the pinned release image at the newest published release (#1590)                                                                                                         | `uv run python scripts/ci/sync-pinned-release-image.py --help`                                                             |
| `classify-release-tag.py`                      | Classify a release tag as stable or prerelease for publish gating                                                                                                              | `python3 scripts/ci/classify-release-tag.py v1.2.3`                                                                        |
| `release-fault.sh`                             | Fail a release step only when `RELEASE_FAULT` names it (#2633 fault injection)                                                                                                 | `RELEASE_FAULT=fail-build scripts/ci/release-fault.sh fail-build`                                                          |
| `format-security-comment.py`                   | Format lintro osv_scanner JSON as security PR comment markdown                                                                                                                 | `python3 scripts/ci/format-security-comment.py osv-results.json`                                                           |
| `format-changelog.py`                          | Reflow generated `CHANGELOG.md` to lintro 88-col markdown                                                                                                                      | `python3 scripts/ci/format-changelog.py CHANGELOG.md`                                                                      |
| `update-security-support.py`                   | Stamp root `SECURITY.md` support table to the current `major.minor` line                                                                                                       | `python3 scripts/ci/update-security-support.py 0.81.0`                                                                     |
| `finalize-version-pr.py`                       | Validate against live origin, then finalize the release Version-PR (reflow CHANGELOG + stamp SECURITY); requires network access                                                | `NEXT_VERSION=0.174.0 python3 scripts/ci/finalize-version-pr.py`                                                           |
| `test-install-package.sh`                      | Install and verify built package in isolated venv                                                                                                                              | `./scripts/ci/test-install-package.sh wheel`                                                                               |
| `test-built-package-integration.sh`            | Run integration tests for built package in isolated venv                                                                                                                       | `./scripts/ci/test-built-package-integration.sh`                                                                           |
| `test-venv-setup.sh`                           | Create isolated Python 3.13 virtual environment                                                                                                                                | `./scripts/ci/test-venv-setup.sh`                                                                                          |
| `test-verify-cli.sh`                           | Verify lintro CLI entry points in installed package                                                                                                                            | `./scripts/ci/test-verify-cli.sh`                                                                                          |
| `test-verify-imports.sh`                       | Verify critical package imports in installed lintro                                                                                                                            | `./scripts/ci/test-verify-imports.sh wheel`                                                                                |
| `extract-test-summary.sh`                      | Extract pytest test summary to JSON for PR comments                                                                                                                            | `./scripts/ci/testing/extract-test-summary.sh <log> <out.json>`                                                            |
| `load-ci-docker-images.sh`                     | Load Docker images from CI tarball artifact                                                                                                                                    | `./scripts/ci/testing/load-ci-docker-images.sh`                                                                            |
| `pull-ci-docker-images.sh`                     | Pull CI Docker images from GHCR for testing                                                                                                                                    | `./scripts/ci/testing/pull-ci-docker-images.sh`                                                                            |
| `verify-manifest-tools.py`                     | Verify tools in image match manifest versions                                                                                                                                  | `python scripts/ci/verify-manifest-tools.py --help`                                                                        |
| `manifest_package_version.py`                  | Read `version_source: npm-package-json` tool versions for verify-manifest-tools.py without executing the tool (#3758)                                                          | imported by `verify-manifest-tools.py`                                                                                     |
| `verify-image-manifest-tools.sh`               | Run verify-manifest-tools.py inside a container image vs the manifest; newly-added tools must be bridged (#2192)                                                               | `IMAGE=py-lintro:latest scripts/ci/verify-image-manifest-tools.sh`                                                         |
| `compute-new-manifest-tools.sh`                | Print tool names a PR adds vs the merge-base (fails closed to empty)                                                                                                           | `BASE_REF=main scripts/ci/compute-new-manifest-tools.sh`                                                                   |
| `compute-new-manifest-tools.py`                | Diff tool names between an old and new manifest (added names)                                                                                                                  | `python scripts/ci/compute-new-manifest-tools.py --help`                                                                   |
| `generate-tool-versions.py`                    | Generate the gitignored `_generated_versions.py` and render `manifest.json` from `manifest.src.json` (shim over `lintro_build/`)                                               | `python3 scripts/ci/generate-tool-versions.py [--check]`                                                                   |
| `compile-semgrep-lock.sh`                      | Recompile hash-pinned `requirements-semgrep.txt` from the `.in` pin                                                                                                            | `./scripts/ci/compile-semgrep-lock.sh`                                                                                     |
| `check-semgrep-lock.sh`                        | Fail when the committed `requirements-semgrep.txt` drifted from the `.in` pin (docker-ci `semgrep-lock` gate)                                                                  | `./scripts/ci/check-semgrep-lock.sh`                                                                                       |
| `semgrep-lock-lib.sh`                          | Shared compile invocation sourced by the two semgrep lockfile scripts (library; running it prints help)                                                                        | `source scripts/ci/semgrep-lock-lib.sh`                                                                                    |
| `read-tools-uv-version.sh`                     | Emit the tools-image uv pin as a GitHub step output                                                                                                                            | `GITHUB_OUTPUT=<file> ./scripts/ci/read-tools-uv-version.sh`                                                               |
| `generate-builtin-tool-index.py`               | Generate the gitignored `lintro/plugins/_builtin_index.py` from the per-tool packages (shim over `lintro_build/`)                                                              | `python3 scripts/ci/generate-builtin-tool-index.py [--check]`                                                              |
| `smoke-test-binary.py`                         | Assert a built binary's tool registry is populated (`#2006`)                                                                                                                   | `python scripts/ci/smoke-test-binary.py dist/nuitka/lintro`                                                                |
| `stage-python-coverage-html.sh`                | Stage flat HTML coverage for GitHub Pages bundling                                                                                                                             | `./scripts/ci/testing/stage-python-coverage-html.sh --help`                                                                |
| `render-coverage-json-html.py`                 | Render a simple HTML index from CI `coverage.json` for Pages bundling                                                                                                          | `python scripts/ci/testing/render-coverage-json-html.py --help`                                                            |
| `scan_duplicate_test_bodies.py`                | Report test functions sharing a normalised body and module context (#2315)                                                                                                     | `python scripts/ci/testing/scan_duplicate_test_bodies.py`                                                                  |
| `scan_mock_only_tests.py`                      | Report tests whose only assertions read mock call bookkeeping (#2315)                                                                                                          | `python scripts/ci/testing/scan_mock_only_tests.py`                                                                        |
| `update-tools-image-digest.py`                 | Update both Renovate candidate `lintro-tools` Dockerfile digest pins                                                                                                           | `python3 scripts/ci/update-tools-image-digest.py --help`                                                                   |
| `tools_image_paths.py`                         | Shared consumer-only path classifier for the tools candidate and promote flows                                                                                                 | Imported by the two scripts below                                                                                          |
| `resolve-renovate-pr.py`                       | Resolve the open Renovate PR, its candidate image tag, and whether it is consumer-only                                                                                         | `python3 scripts/ci/resolve-renovate-pr.py`                                                                                |
| `promote-tools-candidate.py`                   | Classify main update and resolve the newest Renovate candidate                                                                                                                 | `python3 scripts/ci/promote-tools-candidate.py`                                                                            |
| `tag-action-release.sh`                        | Validate a public action release and optionally push its tag                                                                                                                   | `./scripts/ci/tag-action-release.sh --help`                                                                                |
| `tag-pinned-tools-digest.sh`                   | Tag the digest the Dockerfiles pin as `pinned-<sha7>` without moving `latest` (#2845)                                                                                          | `GITHUB_SHA=<sha> ./scripts/ci/tag-pinned-tools-digest.sh`                                                                 |
| `pinned-digest-needs-tag.py`                   | Exit 0 when a GHCR digest still lacks a `pinned-*` tag; `latest` is not durable                                                                                                | `DIGEST=sha256:<hex> python3 scripts/ci/pinned-digest-needs-tag.py`                                                        |
| `maintenance/sweep-tools-candidate-tags.py`    | Delete closed-unmerged or 14-day-old unreferenced tools candidate versions                                                                                                     | `python3 scripts/ci/maintenance/sweep-tools-candidate-tags.py`                                                             |

#### CI efficiency metrics (`ci/metrics/`)

`collect_ci_metrics.py` runs daily at 03:37 UTC. It reports the previous complete UTC
day by run creation time. The `ci-metrics` artifact contains `metrics.json`,
`metrics.md` (also the job summary) and `history.csv`. Each upload lasts 90 days. The
CSV carries a rolling year plus the 4–5 September 2026 baseline. Repeating a window
replaces its rows. Dates use an exclusive end.

Dispatch **Reporting - CI Efficiency** on the default branch to backfill. The first
dispatch starts the two-day baseline. At 500 calls or ten remaining API requests, the
collector saves selected run and job fields and signature counts in
`baseline_checkpoint` in the JSON report. Subsequent runs resume without downloading
completed pages or logs again. Only the complete baseline enters the CSV.

The daily report takes priority. After the baseline, the collector refreshes
`unfinished_days` until queued and in-progress runs finish, then fills gaps from
`next_backfill` within the rolling year. The same request budget applies between days.
To refresh a later rerun of an already completed workflow, dispatch with `days` (1–365)
covering the original run creation date.

- `actions_api.py` pages Actions data through `gh api`, splitting busy windows at the
  search limit. It restores the default branch's last successful report and samples the
  newest available `lint-timings` artifact for a run in the daily window. If that
  optional request fails, publication continues without the sample.
- `workflow_stats.py` computes medians, nearest-rank p90s and the fraction of runs with
  more than one attempt. The CSV and JSON group runs by workflow ID. Duration covers the
  final attempt only. Queue time runs from creation to start, including earlier attempts
  on reruns. These run metrics do not measure PR open-to-merge time or first-attempt
  gate success.
- Only failed or timed-out runs incur job lookups. Each unsuccessful job counts once per
  matching signature. Timeouts take precedence over shutdowns. Dogfood lint failures at
  11–20 minutes are estimated kills, and finishes within ten seconds of the 30, 45 or 55
  minute ceilings are estimated hangs. Expired logs appear under `missing_logs`. Counts
  that depend on log text are lower bounds.

To run locally with an authenticated GitHub CLI, set `GITHUB_REPOSITORY` to
`owner/repo`, set `DEFAULT_BRANCH` and run
`uv run python -m scripts.ci.metrics.collect_ci_metrics --days 1`.

#### Documentation Site Scripts (`ci/site/`)

Scripts for building, testing, and deploying the Astro documentation site at
`apps/site/`.

| Script                          | Purpose                                                       | Usage                                                    |
| ------------------------------- | ------------------------------------------------------------- | -------------------------------------------------------- |
| `build.sh`                      | Build the docs site for GitHub Pages                          | `./scripts/ci/site/build.sh --help`                      |
| `build-pages.sh`                | Prepare isolated Python/uv dependencies and build Pages       | `./scripts/ci/site/build-pages.sh --help`                |
| `dev.sh`                        | Run the docs site Astro dev server                            | `./scripts/ci/site/dev.sh --help`                        |
| `check.sh`                      | Run Astro type-check (`astro check`)                          | `./scripts/ci/site/check.sh --help`                      |
| `test.sh`                       | Run Vitest with coverage in `apps/site`                       | `./scripts/ci/site/test.sh --help`                       |
| `test-python.sh`                | Run pytest for site maintenance scripts                       | `./scripts/ci/site/test-python.sh --help`                |
| `test-a11y.sh`                  | Build and test rendered WCAG AA accessibility and Pages paths | `./scripts/ci/site/test-a11y.sh --help`                  |
| `test-all.sh`                   | Run Vitest and site script pytest                             | `./scripts/ci/site/test-all.sh --help`                   |
| `preview-serve.sh`              | Serve built `dist/` with production `ASTRO_BASE`              | `./scripts/ci/site/preview-serve.sh --help`              |
| `preview-pages-local.sh`        | Build Pages-like dist with optional local coverage bundles    | `./scripts/ci/site/preview-pages-local.sh --help`        |
| `prepare-lychee-action-args.sh` | Prepare lychee-action args for post-build link checking       | `./scripts/ci/site/prepare-lychee-action-args.sh --help` |
| `migrate-docs-content.py`       | Copy `docs/` into `apps/site/src/content/docs/`               | `uv run python scripts/ci/site/migrate-docs-content.py`  |

The reference pipeline also uses `product-snapshot.py` (tool, command and AI schema
metadata), `public_cli_reference.py` (isolated help inspection) and
`configuration_pages.py` (configuration topic and bookmark generation).

#### Homebrew Scripts (`ci/homebrew/`)

Release-support helpers for the Homebrew tap dispatch. Formula generation itself lives
in `lgtm-hq/homebrew-tap`.

| Script                | Purpose                                      | Usage                                                                           |
| --------------------- | -------------------------------------------- | ------------------------------------------------------------------------------- |
| `wait-for-pypi.sh`    | Poll PyPI until package version is available | `./scripts/ci/homebrew/wait-for-pypi.sh lintro 1.0.0`                           |
| `get-release-info.sh` | Resolve release tag and prerelease metadata  | `GITHUB_EVENT_NAME=workflow_dispatch ./scripts/ci/homebrew/get-release-info.sh` |

### 🚦 Release Gate Scripts (`ci/release-gate/`)

The last job before any irreversible write in `publish-pypi-on-tag.yml` (#2562): every
build artifact is verified and the exact release bytes are assembled here.

| Script                     | Purpose                                                                                                                                                                                        | Usage                                                                                                                                                                                                                   |
| -------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `verify_artifacts.sh`      | Verify `gh attestation` for every dist file and binary (per-kind signer workflow), check dist `SHA256SUMS`, download the Sigstore bundles, assemble `release-assets/` with a full `SHA256SUMS` | `GATE_DIR=gate OUT_DIR=release-assets ATTESTATION_REPO=lgtm-hq/py-lintro DIST_SIGNER_WORKFLOW=… BINARY_SIGNER_WORKFLOW=… ./scripts/ci/release-gate/verify_artifacts.sh`                                                 |
| `write_manifest.py`        | Record `commit_sha`, image digests, primary `files` and `asset_sha256` for all assets including bundles and the checksum list                                                                  | `GITHUB_REF=refs/tags/v1.2.3 GITHUB_SHA=… RELEASE_TAG=v1.2.3 ASSETS_DIR=release-assets OUTPUT=release-manifest.json RUN_ID=… BASE_DIGEST=… FULL_DIGEST=… AI_DIGEST=… python3 scripts/ci/release-gate/write_manifest.py` |
| `read_manifest_sha.sh`     | Read one asset's sha256 from the manifest and export `arm64_sha256` for the Homebrew dispatch                                                                                                  | `./scripts/ci/release-gate/read_manifest_sha.sh release-manifest.json lintro-macos-arm64`                                                                                                                               |
| `require_ci_green.py`      | Require successful `CI - Tests` and `CI - Docker` main push runs for the tagged commit, judged by the newest attempt; waits within a bound and fails closed (#3907)                            | `RELEASE_TAG=… GITHUB_REPOSITORY=lgtm-hq/py-lintro GH_TOKEN=… python3 scripts/ci/release-gate/require_ci_green.py --wait-minutes 120`                                                                                   |
| `late_ci_alert.py`         | Check failed main CI attempts against the tagged publish run and the files on PyPI (#3907)                                                                                                     | Run by `release-ci-alert.yml` on completed main CI attempts                                                                                                                                                             |
| `preflight_pypi_upload.py` | Compare the verified distributions with PyPI and previous upload attempts before publication (#3907)                                                                                           | `python3 scripts/ci/release-gate/preflight_pypi_upload.py dist`                                                                                                                                                         |

The release gate and manifest writer both use `lintro.1` when `MAN_PAGE` is unset or
empty. Set the same override on both steps for a different man page. Older schema-1
manifests lack `commit_sha` and `asset_sha256`.

### 🐳 Docker Scripts (`docker/`)

Scripts for containerized development and testing.

| Script                      | Purpose                                                 | Usage                                        |
| --------------------------- | ------------------------------------------------------- | -------------------------------------------- |
| `docker-build-test.sh`      | Build and test Docker image                             | `./scripts/docker/docker-build-test.sh`      |
| `docker-lintro.sh`          | Run Lintro in Docker container                          | `./scripts/docker/docker-lintro.sh check`    |
| `docker-test.sh`            | Run integration tests in Docker                         | `./scripts/docker/docker-test.sh`            |
| `entrypoint.sh`             | Docker container entrypoint                             | Internal use by Dockerfile                   |
| `fix-permissions.sh`        | Fix mounted volume permissions                          | Internal use by Dockerfile                   |
| `run-docker-test-suite.sh`  | Run the full Docker test suite against built images     | `./scripts/docker/run-docker-test-suite.sh`  |
| `save-ci-images-tarball.sh` | Save built Docker images as tarball for downstream jobs | `./scripts/docker/save-ci-images-tarball.sh` |
| `smoke-test-base-image.sh`  | Smoke-test the base Docker image                        | `./scripts/docker/smoke-test-base-image.sh`  |

### 💻 Local Development Scripts (`local/`)

Scripts for local development and testing.

| Script                      | Purpose                                     | Usage                                       |
| --------------------------- | ------------------------------------------- | ------------------------------------------- |
| `local-lintro.sh`           | Enhanced local Lintro runner                | `./scripts/local/local-lintro.sh check`     |
| `sign-all-tags.sh`          | Re-sign annotated git tags (GPG/SSH) safely | `./scripts/local/sign-all-tags.sh --help`   |
| `validate-docker-buildx.sh` | Validate Docker Buildx driver configuration | `./scripts/local/validate-docker-buildx.sh` |
| `local-test.sh`             | Local test runner stub                      | `./scripts/local/local-test.sh --help`      |
| `run-tests.sh`              | Universal test runner (local + Docker)      | `./scripts/local/run-tests.sh`              |
| `normalize-ascii-art.sh`    | Normalize ASCII art to fixed size           | `./scripts/local/normalize-ascii-art.sh`    |
| `update-coverage-badge.sh`  | Update coverage badge from coverage.xml     | `./scripts/local/update-coverage-badge.sh`  |

Notes:

- Most scripts support `--help` for usage.
- `local-lintro.sh` supports `--install` to install missing tools and `--yes` for
  non-interactive acceptance.
- Set `COVERAGE_DEBUG=1` to enable verbose output in `extract-coverage.py`.

### 🛠️ Utility Scripts (`utils/`)

Shared utilities and helper scripts.

| Script                               | Purpose                                                             | Usage                                                                   |
| ------------------------------------ | ------------------------------------------------------------------- | ----------------------------------------------------------------------- |
| `check-pypi-version.py`              | Check if version exists on PyPI                                     | `python scripts/utils/check-pypi-version.py <version>`                  |
| `delete-previous-lintro-comments.py` | Delete old PR comments                                              | `python scripts/utils/delete-previous-lintro-comments.py`               |
| `merge_pr_comment.py`                | Merge-update PR comment body, collapsing history                    | `python scripts/utils/merge_pr_comment.py --help`                       |
| `extract-coverage.py`                | Extract coverage from XML files                                     | `python scripts/utils/extract-coverage.py`                              |
| `extract_comment_body.py`            | Extract comment body from GitHub API JSON by ID                     | `python scripts/utils/extract_comment_body.py <json> <comment_id>`      |
| `find_comment_with_marker.py`        | Find GitHub comment ID containing a specific marker                 | `python scripts/utils/find_comment_with_marker.py <json> <marker>`      |
| `install-ai-tools.sh`                | Install the AI agent CLIs (claude, codex, agent)                    | `./scripts/utils/install-ai-tools.sh --help`                            |
| `install-semgrep.sh`                 | Install lockfile-pinned semgrep into an isolated venv               | `./scripts/utils/install-semgrep.sh --help`                             |
| `install-tools.sh`                   | Install external tools (hadolint, prettier, etc.)                   | `./scripts/utils/install-tools.sh [--dry-run] [--verbose] --local`      |
| `install.sh`                         | Install Lintro with dependencies                                    | `./scripts/utils/install.sh`                                            |
| `json_encode_body.py`                | JSON encode comment body for GitHub API requests                    | `python scripts/utils/json_encode_body.py <file_or_stdin>`              |
| `utils.sh`                           | Shared utilities for other scripts                                  | Sourced by other scripts                                                |
| `bootstrap-env.sh`                   | Bootstrap CI env with uv and tools                                  | `./scripts/utils/bootstrap-env.sh [--dry-run] [--verbose] --help`       |
| `install-uv.sh`                      | Install uv from GitHub Releases                                     | `./scripts/utils/install-uv.sh [--dry-run] [--verbose]`                 |
| `setup-python.sh`                    | Install/configure specific Python via uv                            | `./scripts/utils/setup-python.sh [--dry-run] [--verbose] [3.13]`        |
| `sync-deps.sh`                       | Sync Python dependencies via uv                                     | `./scripts/utils/sync-deps.sh [--dry-run] [--verbose] [--dev/--no-dev]` |
| `gitleaks/verify_imports.py`         | Reject incomplete or OpenPGP-dependent Gitleaks build import graphs | `uv run python scripts/utils/gitleaks/verify_imports.py < imports.txt`  |
| `bump_deps.py`                       | Bump exact pinned versions in pyproject                             | `uv run python scripts/utils/bump_deps.py --help`                       |
| `convert_asserts_to_assertpy.py`     | Migrate bare asserts in tests to assertpy                           | `uv run python scripts/utils/convert_asserts_to_assertpy.py`            |

## 🔍 Detailed Script Documentation

### CI/CD Scripts

#### `coverage-badge-update.sh`

Generates and updates the coverage badge with color coding.

**Features:**

- Extracts coverage percentage from coverage.xml
- Generates SVG badge with color coding (green ≥80%, yellow ≥60%, red <60%)
- Commits and pushes badge updates in CI
- Creates default badge if no coverage data

**Usage:**

```bash
./scripts/ci/coverage-badge-update.sh
```

#### `extract-test-summary.sh`

Extracts test results from pytest output and generates a JSON summary for PR comments.

**Features:**

- Parses standard pytest output format (`N passed, M failed, K skipped in X.XXs`)
- Parses lintro table format output (pipe-separated columns)
- Extracts coverage data from `coverage.xml` when present
- Falls back to environment variables when no input file is provided
- Supports quiet mode (`--quiet`) to suppress console output

**JSON Output Structure:**

```json
{
  "tests": {
    "passed": 100,
    "failed": 2,
    "skipped": 5,
    "errors": 0,
    "xfailed": 0,
    "xpassed": 0,
    "total": 107,
    "duration": 12.34
  },
  "coverage": {
    "percentage": 85.5,
    "lines_covered": 1200,
    "lines_total": 1404,
    "lines_missing": 204,
    "files": 42
  }
}
```

**Usage:**

```bash
# Extract from pytest output file
./scripts/ci/testing/extract-test-summary.sh test-output.log test-summary.json

# Extract with quiet mode (no console output)
./scripts/ci/testing/extract-test-summary.sh --quiet test-output.log

# Use environment variables (when file not provided)
export TEST_PASSED=100 TEST_FAILED=0 TEST_TOTAL=100
./scripts/ci/testing/extract-test-summary.sh "" test-summary.json
```

**Integration:**

`test-ci.yml` uses lgtm-ci `reusable-test-python.yml` for coverage PR comments. The JSON
format uses single-space after colons for compatibility with grep-based parsers.

### Docker Scripts

#### `docker-lintro.sh`

Run Lintro in a Docker container without installing dependencies locally.

**Features:**

- Builds Docker image if not exists
- Mounts current directory to container
- Handles permission issues
- Delegates to local-lintro.sh inside container

**Usage:**

```bash
# Basic check
./scripts/docker/docker-lintro.sh check

# With specific tools
./scripts/docker/docker-lintro.sh check --tools ruff,prettier

# Format code
./scripts/docker/docker-lintro.sh format --tools ruff
```

#### `docker-test.sh`

Run integration tests in Docker container with all tools pre-installed.

**Features:**

- Uses Docker Compose for test environment
- All tools pre-installed in container
- Delegates to run-tests.sh inside container
- Provides clear success/failure output

**Usage:**

```bash
./scripts/docker/docker-test.sh
```

### Local Development Scripts

#### `local-lintro.sh`

Enhanced local Lintro runner with automatic tool installation.

**Features:**

- Automatically sets up Python environment with uv
- Checks for missing tools and offers installation
- Works in both local and Docker environments
- Provides helpful error messages and tips

**Usage:**

```bash
# Basic usage
./scripts/local/local-lintro.sh check

# Install missing tools first
./scripts/local/local-lintro.sh --install check

# Format code
./scripts/local/local-lintro.sh format --tools ruff
```

#### `run-tests.sh`

Universal test runner that works both locally and in Docker.

**Features:**

- Automatically sets up Python environment
- Runs all tests with coverage reporting
- Generates HTML, XML, and terminal coverage reports
- Handles Docker environment differences
- Copies coverage files to host directory in Docker

**Usage:**

```bash
# Run tests
./scripts/local/run-tests.sh

# Verbose output
./scripts/local/run-tests.sh --verbose
```

#### `update-coverage-badge.sh`

Updates the coverage badge based on current coverage.xml file.

**Features:**

- Extracts coverage percentage from coverage.xml
- Generates SVG badge with appropriate color coding
- Updates assets/images/coverage-badge.svg file locally
- Provides helpful error messages if coverage.xml missing

**Usage:**

```bash
# Update badge from existing coverage.xml
./scripts/local/update-coverage-badge.sh

# Run tests then update badge
./scripts/local/run-tests.sh && ./scripts/local/update-coverage-badge.sh
```

### Utility Scripts

#### `install-semgrep.sh`

Installs the lockfile-pinned semgrep into an isolated venv and puts `semgrep`,
`pysemgrep`, and `semgrep-core` onto PATH. Semgrep is not part of `lintro[tools]`
(#2104); this script is the supported install path for the committed
`requirements-semgrep.txt` pin. Also called by `install-tools.sh`.

**Usage:**

```bash
./scripts/utils/install-semgrep.sh --local
./scripts/utils/install-semgrep.sh --docker
```

#### `compile-semgrep-lock.sh` / `check-semgrep-lock.sh`

`compile-semgrep-lock.sh` re-resolves `requirements-semgrep.txt` from the
`requirements-semgrep.in` pin (hash-pinned, Python 3.11 floor). Run it by hand whenever
the `.in` pin changes and commit the result. The `semgrep-lock-renovate.yml` workflow
also recompiles on Renovate semgrep branches, and uses `--upgrade` on weekly
lock-file-maintenance to refresh compatible transitives. The Mend-hosted Renovate app
itself never executes `postUpgradeTasks` (#2436).

`check-semgrep-lock.sh` is the CI enforcement: the `semgrep-lock` job in `docker-ci.yml`
re-resolves into a temporary file through the same shared helper, diffs it against the
committed lockfile ignoring uv's generated header comments, and fails with the diff plus
the recompile command. The named check goes red and `publish` will not promote an image;
the image build itself still reports, because it is a required check.

**Usage:**

```bash
./scripts/ci/compile-semgrep-lock.sh
./scripts/ci/compile-semgrep-lock.sh --upgrade
./scripts/ci/check-semgrep-lock.sh
```

#### `install-tools.sh`

Installs all external tools required by Lintro.

**Features:**

- Installs hadolint, prettier, ruff, yamllint, pydoclint
- Supports local and Docker installation modes
- Uses consistent installation methods
- Verifies installations

**Usage:**

```bash
# Local installation
./scripts/utils/install-tools.sh --local

# Docker installation
./scripts/utils/install-tools.sh --docker
```

#### `install-ai-tools.sh`

Installs the agent CLIs lintro's `--transport cli` providers shell out to. Used by
`docker/ai-tools.Dockerfile` to build `ghcr.io/lgtm-hq/lintro-ai-tools`; not part of a
normal local setup, where the CLIs are bring-your-own.

**Features:**

- Installs `claude`, `codex` and Cursor's `agent` under one prefix
- Runs them on the Node.js the `lintro-tools` image already carries in `/opt/node`, and
  refuses to install when that is missing or is Bun
- Pins every version and the Cursor tarball hashes through the environment, and verifies
  each binary runs

**Usage:**

```bash
NPM_CLI=/path/to/npm/bin/npm-cli.js \
CLAUDE_CODE_VERSION=2.1.220 \
CODEX_VERSION=0.145.0 \
CURSOR_AGENT_VERSION=2026.07.23-e383d2b \
CURSOR_AGENT_SHA256_X64=<sha256 of the linux/x64 tarball> \
CURSOR_AGENT_SHA256_ARM64=<sha256 of the linux/arm64 tarball> \
  ./scripts/utils/install-ai-tools.sh
```

#### `utils.sh`

Shared utilities used by multiple scripts. See
[Shell Script Style Guide](../docs/SHELL-SCRIPT-STYLE-GUIDE.md) for usage patterns.

**Logging Functions:**

| Function      | Purpose               | Example                      |
| ------------- | --------------------- | ---------------------------- |
| `log_info`    | Blue info message     | `log_info "Processing..."`   |
| `log_success` | Green success message | `log_success "Done!"`        |
| `log_warning` | Yellow warning        | `log_warning "File missing"` |
| `log_error`   | Red error message     | `log_error "Failed"`         |
| `log_verbose` | Debug (VERBOSE=1)     | `log_verbose "Details..."`   |

**GitHub Actions Helpers:**

| Function                | Purpose                  | Example                               |
| ----------------------- | ------------------------ | ------------------------------------- |
| `set_github_output`     | Set workflow output      | `set_github_output "version" "1.0.0"` |
| `set_github_env`        | Set environment variable | `set_github_env "MY_VAR" "value"`     |
| `configure_git_ci_user` | Set github-actions[bot]  | `configure_git_ci_user`               |

**Utility Functions:**

| Function                  | Purpose               | Example                             |
| ------------------------- | --------------------- | ----------------------------------- |
| `create_temp_dir`         | Temp dir with cleanup | `tmpdir=$(create_temp_dir)`         |
| `show_help`               | Display help message  | `show_help "script" "desc" "usage"` |
| `get_coverage_percentage` | Extract from XML      | `pct=$(get_coverage_percentage)`    |
| `check_file_exists`       | Check and log         | `check_file_exists "$f" "Config"`   |
| `check_dir_exists`        | Check and log         | `check_dir_exists "$d" "Output"`    |

**Usage:**

```bash
# Source in other scripts
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/../utils/utils.sh"
```

## 🔧 Script Dependencies

### System Requirements

- **Bash**: All shell scripts require bash
- **Python 3.11+**: For Python utility scripts
- **Docker**: For Docker-related scripts
- **uv**: Python package manager

### External Tools (installed by `install-tools.sh`)

- **hadolint**: Docker linting
- **prettier**: JavaScript/JSON formatting
- **ruff**: Python linting and formatting
- **yamllint**: YAML linting
- **pydoclint**: Python docstring validation

### GitHub Actions Requirements

- **GITHUB_TOKEN**: For PR comment scripts
- **GITHUB_REPOSITORY**: Repository information
- **GITHUB_RUN_ID**: Workflow run ID

## 🚨 Troubleshooting

### Common Issues

<!-- markdownlint-disable MD029 -- numbering restarts after nested blocks -->

1. **Permission Denied**

```bash
chmod +x scripts/**/*.sh
```

2. **Missing Tools**

```bash
./scripts/utils/install-tools.sh --local
```

3. **Docker Not Running**

```bash
# Start Docker Desktop or Docker daemon
docker info
```

4. **Python Environment Issues**

```bash
# Reinstall with uv
uv sync --dev
```

### Getting Help

- **Script Help**: Most scripts support `--help` flag
- **Verbose Output**: Use `--verbose` flag for detailed output
- **Debug Mode**: Set `VERBOSE=1` environment variable

## 📝 Contributing

When adding new scripts:

1. **Follow the style guide**: See
   [Shell Script Style Guide](../docs/SHELL-SCRIPT-STYLE-GUIDE.md)
2. **Use standard preamble**: `set -euo pipefail` and source `utils.sh`
3. **Add help documentation** with `--help` flag
4. **Use shared utilities** from `utils.sh` (don't duplicate logging, colors, etc.)
5. **Add to this README** with purpose and usage
6. **Test in both local and Docker environments**

## 🔗 Related Documentation

- [Main README](../README.md) - Project overview
- [Getting Started](../docs/getting-started.md) - Installation guide
- [Docker Usage](../docs/docker.md) - Docker documentation
- [GitHub Integration](../docs/github-integration.md) - CI/CD setup

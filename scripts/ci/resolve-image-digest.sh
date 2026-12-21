#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# For license details, see the repository root LICENSE file.
set -euo pipefail

# resolve-image-digest.sh
#
# Resolve, at run time, the py-lintro image the nightly dogfood run should
# lint with — and the git ref whose tool manifest that image must be compared
# against (#2602).
#
# The nightly used to carry a hand-maintained `py-lintro:<version>@sha256:...`
# pin at five sites. Nothing moved it automatically (the Renovate docker
# datasource cannot page past thousands of `sha-<commit>` tags, and the release
# sync script reaches CI without a token, lgtm-hq/lgtm-ci#849), so the pin
# froze at 0.148.0 while main moved to 0.156.x. Verifying a frozen image
# against main's CURRENT manifest then failed every single night on tool
# version mismatches, and a permanently red nightly hides real regressions.
#
# Resolution order — first hit wins:
#   1. `<repo>:sha-<COMMIT_SHA>`, then `<repo>:sha-<short sha>`  the image
#      docker-ci promoted for the exact commit this run checked out. Both tag
#      shapes are tried because the two publishers disagree: docker-ci's
#      promote step asks docker/metadata-action for `format=long` while the
#      release build emits the default short form. The tag is a hint, not
#      proof: tags are mutable and the short form is seven characters, so a
#      candidate is accepted only once its own
#      `org.opencontainers.image.revision` label says it was built from this
#      commit. A candidate that does not attest to it is ignored, not used.
#   2. The same per-commit tags again, after a bounded wait (#3821). When a
#      `push` run of docker-ci for COMMIT_SHA is still queued or in progress,
#      the image this run wants is minutes away. The resolver polls for it
#      until a wall-clock deadline (WAIT_TIMEOUT_SECONDS, default one hour)
#      and stops early once that docker-ci run finishes without publishing
#      one. An Actions API error keeps the wait going; only MAX_API_ERRORS
#      consecutive errors end it early.
#   3. `<repo>:<FALLBACK_TAG>` (default `main`)  the newest main build
#      docker-ci promoted. The manifest ref is read back from the image's own
#      `org.opencontainers.image.revision` label, so the verify job compares
#      the image against the commit that BUILT it, not against main. `main`
#      rather than `latest`: `latest` only moves on releases, so it can be days
#      behind main, which is how the v0.190.0 image came to lint a main whose
#      manifest already required a newer trufflehog (#3821).
#
# The fallback guard (#3821). dogfood-full lints the event commit through
# lgtm-ci's reusable lint workflow, which has no input for checking out any
# other ref, and the container runs that checkout's lintro package, tool
# minimums included. A fallback image built from another commit is therefore
# accepted only when every path in GUARD_PATHS (the tool manifest, the
# dependency declarations and the files that pick the image's binaries) has
# the same git blob at both commits, read from one recursive git/trees listing
# per commit. A path ending in "/" names a directory and stands for every file
# under it, so a file added, changed or removed there is a difference. Every
# path in REQUIRED_GUARD_PATHS must exist at both, so an unreadable or wrong
# repository cannot pass as "absent at both". Any difference, or an
# answer the API cannot give, fails this script as "no image matches this commit" rather than letting the
# lint report a false "tool too old" against code the image was not built for.
#
# Every path therefore satisfies the invariant the old pin broke: the image
# under test, the manifest it is checked against, and the tool minimums of the
# code it lints all describe the same tool set. A genuine manifest-vs-image
# drift still fails loudly; a stale image can no longer manufacture one.
#
# Fail-loud, not fail-open: an unresolvable image, a fallback image whose
# revision label cannot be read, or a fallback the guard cannot prove
# equivalent exits non-zero. A night with no coverage must reach the tracker,
# never pass silently.
#
# Usage:
#   COMMIT_SHA=$GITHUB_SHA scripts/ci/resolve-image-digest.sh

show_help() {
	cat <<'EOF'
Resolve the dogfood image ref and the manifest ref to compare it against.

Usage:
  COMMIT_SHA=<40-hex sha> scripts/ci/resolve-image-digest.sh

Environment:
  COMMIT_SHA    Required. Commit this run checked out (github.sha).
  IMAGE_REPO    Optional. Image repository
                (default: ghcr.io/lgtm-hq/py-lintro).
  COMMIT_TAG_PREFIX  Optional. Per-commit tag prefix (default: sha-).
                A per-commit candidate is used only when its
                org.opencontainers.image.revision label names COMMIT_SHA.
  FALLBACK_TAG  Optional. Tag used when no per-commit image exists
                (default: main, the newest main build).
  GITHUB_REPOSITORY  owner/repo for the GitHub API calls (set by Actions).
                Without it the resolver cannot wait for docker-ci and
                refuses any fallback image built from another commit.
  DOCKER_CI_WORKFLOW  Optional. Workflow file that publishes the per-commit
                image (default: docker-ci.yml).
  WAIT_TIMEOUT_SECONDS  Optional. Longest wait for an in-flight docker-ci
                run to publish the per-commit image (default: 3600; 0
                disables the wait).
  POLL_INTERVAL_SECONDS  Optional. Seconds between polls (default: 60).
  GUARD_PATHS   Optional. Whitespace-separated repository paths that must be
                identical at COMMIT_SHA and at a fallback image's build
                commit (default: the tool manifest and its source, the
                dependency files, the version generators and the files that
                pick the image's binaries). A path ending in "/" is a
                directory: every file under it is compared.
  REQUIRED_GUARD_PATHS  Optional. Guarded paths that must exist at both
                commits (default: lintro/_tool_versions.py,
                lintro/tools/manifest.src.json and lintro_build/versions/).
  MAX_API_ERRORS  Optional. Consecutive Actions API failures tolerated while
                waiting before giving up on the wait (default: 3).
  DOCKER_BIN    Optional. Docker executable (default: docker).
  GH_BIN        Optional. GitHub CLI executable (default: gh).
  SLEEP_BIN     Optional. Sleep executable (default: sleep).
                Tests point the three *_BIN variables at stubs.
  GITHUB_OUTPUT Optional. When set, the outputs below are appended to it.
  GITHUB_STEP_SUMMARY  Optional. When set, a summary block is appended.

Outputs (stdout, and appended to GITHUB_OUTPUT when set):
  image         Fully resolved ref, always <repo>@sha256:<digest>
  version       Release version of the resolved image, or "unknown"
  manifest-ref  Git ref whose manifest the image must be verified against
  source        commit | fallback
  tag           The tag the digest was resolved through

Exit codes:
  0  an image and a manifest ref were resolved
  1  no image could be resolved, the fallback carried no revision label, or
     the fallback was built from a commit whose tool manifest differs
  2  usage error
EOF
}

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
	show_help
	exit 0
fi

commit_sha="${COMMIT_SHA:-}"
image_repo="${IMAGE_REPO:-ghcr.io/lgtm-hq/py-lintro}"
commit_tag_prefix="${COMMIT_TAG_PREFIX:-sha-}"
fallback_tag="${FALLBACK_TAG:-main}"
github_repo="${GITHUB_REPOSITORY:-}"
docker_ci_workflow="${DOCKER_CI_WORKFLOW:-docker-ci.yml}"
wait_timeout="${WAIT_TIMEOUT_SECONDS:-3600}"
poll_interval="${POLL_INTERVAL_SECONDS:-60}"
# Everything the image's tool set and the linted code's tool minimums are
# derived from. lintro/_tool_versions.py holds the binary minimums and
# re-exports the rest, which scripts/ci/generate-tool-versions.py computes from
# pyproject.toml, package.json and requirements-semgrep.txt; the lockfiles pin
# what the image installs. The binaries themselves are picked by the Dockerfile
# (the lintro-tools digest it copies from, and the `install-tools.sh --docker
# --tools` bridge) and by the two install scripts, so a digest-only tools bump
# counts as a difference too.
#
# lintro/tools/manifest.src.json is the hand-authored source the manifest is
# rendered from, tool minimums included: the verify job regenerates the
# manifest at the image's build commit, so a minimum-only change there must
# count (#3828). The generators that do the rendering are part of the image as
# well: the two scripts/ci shims the Dockerfile copies and runs, and the
# lintro_build/ package behind them (a trailing "/" guards every file under a
# directory). scripts/utils/utils.sh is sourced by install-tools.sh.
guard_paths="${GUARD_PATHS:-lintro/_tool_versions.py lintro/_tool_packages.py lintro/tools/manifest.src.json pyproject.toml uv.lock package.json bun.lock requirements-semgrep.txt Dockerfile scripts/utils/install-tools.sh scripts/utils/install-semgrep.sh scripts/utils/utils.sh scripts/ci/generate-tool-versions.py scripts/ci/generate-builtin-tool-index.py lintro_build/}"
# Paths that must exist at both commits. Every guarded path being absent on
# both sides would otherwise compare equal, which is exactly what a tree from
# the wrong repository or an unreadable one looks like. A required directory
# must hold at least one file at both commits.
required_paths="${REQUIRED_GUARD_PATHS:-lintro/_tool_versions.py lintro/tools/manifest.src.json lintro_build/versions/}"
# Consecutive Actions API failures tolerated while waiting for docker-ci.
max_api_errors="${MAX_API_ERRORS:-3}"
docker_bin="${DOCKER_BIN:-docker}"
gh_bin="${GH_BIN:-gh}"
sleep_bin="${SLEEP_BIN:-sleep}"

lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }

log_info() { echo "[INFO] $*"; }
log_warn() { echo "::warning::$*"; }
log_error() { echo "[ERROR] $*" >&2; }

if [[ -z "$commit_sha" ]]; then
	log_error "COMMIT_SHA is required (e.g. \${{ github.sha }})"
	exit 2
fi
if ! [[ "$commit_sha" =~ ^[0-9a-fA-F]{40}$ ]]; then
	log_error "COMMIT_SHA must be a 40-character commit sha (got: ${commit_sha})"
	exit 2
fi
if [[ -z "$image_repo" || -z "$fallback_tag" ]]; then
	log_error "IMAGE_REPO and FALLBACK_TAG must be non-empty"
	exit 2
fi
if ! [[ "$wait_timeout" =~ ^[0-9]+$ && "$poll_interval" =~ ^[1-9][0-9]*$ && "$max_api_errors" =~ ^[1-9][0-9]*$ ]]; then
	log_error "WAIT_TIMEOUT_SECONDS must be >= 0, POLL_INTERVAL_SECONDS and MAX_API_ERRORS >= 1 (got: ${wait_timeout}, ${poll_interval}, ${max_api_errors})"
	exit 2
fi

# resolve_digest <ref> — print the manifest digest a tag resolves to.
resolve_digest() {
	local ref="$1" digest
	digest="$("$docker_bin" buildx imagetools inspect \
		--format '{{.Manifest.Digest}}' "$ref" 2>/dev/null)" || return 1
	[[ "$digest" == sha256:* ]] || return 1
	printf '%s\n' "$digest"
}

# image_label <ref> <label> — print an OCI label from the image config.
#
# Multi-platform refs expose `.image` as a platform->image map; single-manifest
# refs expose it as the image itself. Both shapes carry the same labels, so the
# first entry is representative. A missing label prints nothing.
image_label() {
	local ref="$1" label="$2"
	"$docker_bin" buildx imagetools inspect --format '{{json .}}' "$ref" \
		2>/dev/null |
		jq -r --arg label "$label" '
			(.image // {}) as $image
			| (if ($image | type) == "object" and ($image | has("config"))
				then $image
				else ($image | to_entries | map(.value) | first // {})
				end)
			| ((.config // {}).Labels // {})[$label] // ""
		' 2>/dev/null || true
}

commit_sha_lower="$(lower "$commit_sha")"
commit_tags=(
	"${commit_tag_prefix}${commit_sha_lower}"
	"${commit_tag_prefix}${commit_sha_lower:0:7}"
)
source=""
tag=""
digest=""

# find_commit_image — set digest/source/tag from the first per-commit tag
# whose image attests to COMMIT_SHA; return 1 when none does.
find_commit_image() {
	local candidate candidate_digest candidate_revision
	for candidate in "${commit_tags[@]}"; do
		candidate_digest="$(resolve_digest "${image_repo}:${candidate}")" || continue
		# Trust the image's own attestation, never the tag that led to it. A
		# stale, re-pointed or (at seven characters) ambiguous tag would
		# otherwise hand this run an image built from some other commit and
		# verify it against THIS commit's manifest — the mismatch this script
		# exists to prevent, reintroduced through the preferred path.
		candidate_revision="$(
			image_label "${image_repo}@${candidate_digest}" \
				org.opencontainers.image.revision
		)"
		if [[ "$(lower "$candidate_revision")" != "$commit_sha_lower" ]]; then
			log_warn "${image_repo}:${candidate} does not attest to ${commit_sha} (revision: '${candidate_revision:-none}'); ignoring it"
			continue
		fi
		digest="$candidate_digest"
		source="commit"
		tag="$candidate"
		log_info "Resolved the per-commit image for ${commit_sha} via ${candidate}"
		return 0
	done
	return 1
}

# docker_ci_in_flight — return 0 while a docker-ci push run for COMMIT_SHA is
# still queued or running (the per-commit image may yet appear), 1 when none
# is, and 2 when the Actions API could not answer. Pull-request runs are
# excluded: they never promote a `sha-` tag, so waiting on one (a dispatch on a
# PR branch) would only burn the timeout.
docker_ci_in_flight() {
	local statuses
	[[ -n "$github_repo" ]] || return 1
	if ! statuses="$("$gh_bin" api -X GET \
		"repos/${github_repo}/actions/workflows/${docker_ci_workflow}/runs" \
		-f head_sha="$commit_sha_lower" -f event=push -f per_page=20 \
		--jq '.workflow_runs[].status' 2>/dev/null)"; then
		log_warn "Could not list ${docker_ci_workflow} runs for ${commit_sha}"
		return 2
	fi
	grep -qxE 'queued|in_progress|waiting|requested|pending' <<<"$statuses"
}

# tree_blobs <ref> — print "<blob sha> <path>" for every file at <ref>, from
# one recursive git/trees call (blob shas only; no file is downloaded). A
# missing commit, an unreadable repository or a truncated tree returns 1,
# which the caller treats as "cannot prove equivalence".
tree_blobs() {
	local ref="$1" listing
	listing="$("$gh_bin" api "repos/${github_repo}/git/trees/${ref}?recursive=1" \
		--jq '(if .truncated then "TRUNCATED" else empty end),
			(.tree[] | select(.type == "blob") | "\(.sha) \(.path)")' \
		2>/dev/null)" || return 1
	! grep -qx TRUNCATED <<<"$listing" || return 1
	printf '%s\n' "$listing"
}

# blob_in <listing> <path> — print <path>'s blob sha from a tree_blobs
# listing, or "absent" when the commit has no such file. A <path> ending in
# "/" is a directory: print the sorted "<blob sha> <path>" line of every file
# under it (so an added, changed, removed or renamed file changes the answer),
# or "absent" when it holds none. tree_blobs lists files only, at any depth,
# which is why a directory is matched by prefix and never looked up itself.
blob_in() {
	local sha
	if [[ "$2" == */ ]]; then
		sha="$(awk -v dir="$2" 'index(substr($0, 42), dir) == 1' <<<"$1" | LC_ALL=C sort)"
	else
		sha="$(awk -v path="$2" 'substr($0, 42) == path { print substr($0, 1, 40) }' <<<"$1")"
	fi
	printf '%s\n' "${sha:-absent}"
}

write_mismatch_summary() {
	local detail="$1"
	[[ -n "${GITHUB_STEP_SUMMARY:-}" ]] || return 0
	{
		echo "### Nightly dogfood image"
		echo
		echo "No image matches \`${commit_sha}\`: there is no per-commit image,"
		echo "and the fallback \`${image_repo}:${fallback_tag}\` was built from"
		echo "\`${revision}\`. ${detail}"
		echo
		echo "Linting this commit with that image would report its tools as"
		echo "too old for code it was not built for, so the night fails here."
	} >>"$GITHUB_STEP_SUMMARY"
}

# Bounded wait (#3821). Enter it when docker-ci for this commit is in flight,
# or when the API cannot say: a transient API error must not cost the night
# its per-commit image. Inside, only MAX_API_ERRORS consecutive errors, the run
# finishing, or the wall-clock deadline end the wait.
if ! find_commit_image && [[ "$wait_timeout" -gt 0 ]]; then
	in_flight=0
	docker_ci_in_flight || in_flight=$?
	api_errors=0
	[[ "$in_flight" -ne 2 ]] || api_errors=1
	if [[ "$in_flight" -ne 1 ]]; then
		log_info "Waiting up to ${wait_timeout}s for ${docker_ci_workflow} to publish the ${commit_sha} image"
		deadline=$((SECONDS + wait_timeout))
		outcome="timeout"
		while [[ "$SECONDS" -lt "$deadline" ]]; do
			if [[ "$api_errors" -ge "$max_api_errors" ]]; then
				outcome="api-errors"
				break
			fi
			"$sleep_bin" "$poll_interval"
			find_commit_image && break
			in_flight=0
			docker_ci_in_flight || in_flight=$?
			case "$in_flight" in
			0) api_errors=0 ;;
			2) api_errors=$((api_errors + 1)) ;;
			*)
				# The run finished after the lookup above. Publishing is its
				# last job, so look once more before giving up.
				find_commit_image || outcome="finished"
				break
				;;
			esac
		done
		if [[ -z "$source" ]]; then
			case "$outcome" in
			finished) log_warn "${docker_ci_workflow} for ${commit_sha} finished without publishing an image" ;;
			api-errors) log_warn "Stopped waiting for the ${commit_sha} image after ${api_errors} consecutive Actions API errors" ;;
			*) log_warn "Stopped waiting for the ${commit_sha} image: ${docker_ci_workflow} was still running after ${wait_timeout}s" ;;
			esac
		fi
	fi
fi

if [[ -z "$source" ]]; then
	log_warn "No per-commit image attesting to ${commit_sha} (tried: ${commit_tags[*]}); falling back to :${fallback_tag}"
	if ! digest="$(resolve_digest "${image_repo}:${fallback_tag}")"; then
		log_error "Could not resolve ${image_repo}:${fallback_tag}"
		log_error "The nightly has no image to lint with; failing loudly rather than skipping coverage."
		exit 1
	fi
	source="fallback"
	tag="$fallback_tag"
fi

image="${image_repo}@${digest}"
version="$(image_label "$image" org.opencontainers.image.version)"
revision="$(image_label "$image" org.opencontainers.image.revision)"
[[ -n "$version" ]] || version="unknown"

if [[ "$source" == "commit" ]]; then
	# The image attested to this very commit above, so the checkout already
	# holds the manifest it must be verified against.
	manifest_ref="$commit_sha"
else
	# Verify against the manifest of the commit that built the fallback image,
	# never against main's — comparing an older image with main's manifest is
	# exactly the mismatch #2602 exists to stop.
	if ! [[ "$revision" =~ ^[0-9a-fA-F]{40}$ ]]; then
		log_error "${image} carries no usable org.opencontainers.image.revision label (got: '${revision}')"
		log_error "Without it the manifest to verify against is unknown, and a mismatch would be meaningless."
		exit 1
	fi
	manifest_ref="$revision"
fi

# The fallback guard (#3821): the lint jobs check out COMMIT_SHA, not
# manifest-ref, so a fallback built from another commit is usable only when
# the two commits declare the same tools.
if [[ "$(lower "$manifest_ref")" != "$commit_sha_lower" ]]; then
	if [[ -z "$github_repo" ]]; then
		log_error "GITHUB_REPOSITORY is unset, so ${image} (built from ${manifest_ref}) cannot be shown to match ${commit_sha}"
		write_mismatch_summary "GITHUB_REPOSITORY was unset, so the two tool manifests could not be compared."
		exit 1
	fi
	if ! image_tree="$(tree_blobs "$manifest_ref")" ||
		! head_tree="$(tree_blobs "$commit_sha")"; then
		log_error "Could not list the files of ${manifest_ref} and ${commit_sha} in ${github_repo} from the GitHub API"
		write_mismatch_summary "The two commits' files could not be listed through the GitHub API."
		exit 1
	fi
	read -r -d "" -a required_list <<<"$required_paths" || true
	for path in "${required_list[@]}"; do
		if [[ "$(blob_in "$image_tree" "$path")" == absent ||
			"$(blob_in "$head_tree" "$path")" == absent ]]; then
			log_error "${path} is missing at ${manifest_ref} or ${commit_sha}; refusing to call the two commits equivalent"
			write_mismatch_summary "\`${path}\` is missing at one of the two commits."
			exit 1
		fi
	done
	changed=()
	read -r -d "" -a guard_list <<<"$guard_paths" || true
	for path in "${guard_list[@]}"; do
		[[ "$(blob_in "$image_tree" "$path")" == "$(blob_in "$head_tree" "$path")" ]] ||
			changed+=("$path")
	done
	if [[ "${#changed[@]}" -gt 0 ]]; then
		log_error "No image matches ${commit_sha}: the fallback ${image} was built from ${manifest_ref}, and these differ between the two commits: ${changed[*]}"
		log_error "Linting ${commit_sha} with it would report false 'tool too old' failures (#3821); failing loudly instead."
		write_mismatch_summary "These files differ between the two commits: \`${changed[*]}\`."
		exit 1
	fi
	log_info "Fallback ${image} (built from ${manifest_ref}) declares the same tools as ${commit_sha}: ${guard_paths}"
fi

log_info "Image:        ${image}"
log_info "Tag:          ${tag} (${source})"
log_info "Version:      ${version}"
log_info "Manifest ref: ${manifest_ref}"

outputs=(
	"image=${image}"
	"version=${version}"
	"manifest-ref=${manifest_ref}"
	"source=${source}"
	"tag=${tag}"
)
for line in "${outputs[@]}"; do
	printf '%s\n' "$line"
done
if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
	for line in "${outputs[@]}"; do
		printf '%s\n' "$line" >>"$GITHUB_OUTPUT"
	done
fi

if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
	{
		echo "### Nightly dogfood image"
		echo
		echo "- Image: \`${image}\`"
		echo "- Version: \`${version}\`"
		echo "- Resolved through: \`${tag}\` (${source})"
		echo "- Manifest verified at: \`${manifest_ref}\`"
		if [[ "$source" != "commit" ]]; then
			echo
			echo "No per-commit image existed for \`${commit_sha}\`, so the"
			echo "newest main build was used. Its own build commit supplies the"
			echo "manifest under comparison, and its tool manifest and dependency"
			echo "files match this commit's."
		fi
	} >>"$GITHUB_STEP_SUMMARY"
fi

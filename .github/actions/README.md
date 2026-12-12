# Composite Actions

Centralized, reusable steps to keep workflows small and DRY. Each action exposes clear
inputs in its action.yml.

## Versioning Strategy

**Local composite actions** in this repository (referenced as
`uses: ./.github/actions/<name>`) ship with the py-lintro repo. They are not tagged or
versioned separately. When you change a local action, update the workflows that call it
in the same commit/PR — there is no `@actions-v*` pin to bump.

**External actions** (Marketplace, other repos, or lgtm-ci) must stay pinned to
**release commit SHAs** with a trailing `# vX.Y.Z` comment on the same line, per org
policy ([lgtm-ci#221](https://github.com/lgtm-hq/lgtm-ci/pull/221),
[.github#12](https://github.com/lgtm-hq/.github/pull/12)). Breaking changes to those
actions are absorbed by repinning the SHA and updating the version comment in caller
workflows. Enforcement is via `validate-action-pinning.yml`; Renovate updates are
handled by the org preset — not duplicated in this repo’s `renovate.json`.

## .github/actions/setup-docker

- Purpose: Set up Docker Buildx; optionally log in to a registry (e.g., GHCR)
- **Note**: This action does NOT include hardened runner - use in workflows that already
  have hardening
- Inputs:
  - login (string, default 'false'): set to 'true' to enable login
  - registry (string, default ghcr.io)
  - username (string)
  - password (string)
  - driver (string, default 'docker'): buildx driver

Example:

```yaml
- name: Setup Docker (Buildx + login)
  uses: ./.github/actions/setup-docker
  with:
    login: 'true'
    registry: ghcr.io
    username: ${{ github.actor }}
    password: ${{ secrets.GITHUB_TOKEN }}
```

## .github/actions/binary/\*

- Purpose: the Linux standalone-binary build phases (#3071), shared by
  `build-binaries.yml` (release) and `binary-build-pr.yml` (pull requests) so a pull
  request proves exactly the steps the release runs. Each action runs one script and
  passes its inputs through `env`.
- **Note**: these actions do NOT include hardened runner, checkout, attestation or any
  upload. Callers own those, and composite steps cannot carry `timeout-minutes`, so
  callers bound the long phases themselves.
- Actions:
  - `setup` (`uv-version`, `python-version`): host Python and the pinned uv with one
    setup-uv retry
  - `compile-linux` (`arch`): compile inside the manylinux builder
  - `verify` (`binary`): CLI, interactive review and MCP verification
  - `registry-smoke` (`binary`): tool registry smoke test
  - `finalize` (`source`, `destination`, `label`; output `sha256`)
  - `builtin-index`: regenerate the builtin tool index on the host
  - `glibc-floor` (`binary`): glibc / GLIBCXX / CXXABI ceiling check
  - `floor-smoke` (`binary`): smoke test on the glibc floor distro

## .github/actions/extract-version

- Purpose: Extract version from git tag reference, stripping the 'v' prefix
- Inputs:
  - strip-prefix (string, default 'true'): whether to strip the 'v' prefix
- Outputs:
  - version: the extracted version (without 'v' prefix if strip-prefix is true)
  - tag: the original tag name

Example:

```yaml
- name: Extract version from tag
  id: version
  uses: ./.github/actions/extract-version

- name: Use version
  run: echo "Version is ${{ steps.version.outputs.version }}"
```

Notes:

- Workflows must remain in .github/workflows/ (no subdirectories supported).
- Prefer scripts under scripts/ for any logic beyond orchestration.

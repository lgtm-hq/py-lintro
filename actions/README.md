# Public GitHub Actions

This directory holds Lintro's public composite actions. The actions under
`.github/actions/` are internal. Pin each public action to the full commit SHA of its
release and keep the tag in the comment.

| Action                                     | Does                                                        |
| ------------------------------------------ | ----------------------------------------------------------- |
| [commit-message](commit-message/README.md) | Checks one commit message or pull request title.            |
| [review](review/README.md)                 | Runs an AI review and reports when none was produced.       |
| [check](check/README.md)                   | Runs `chk` or verify-only `fmt` and posts a sticky comment. |

```yaml
- uses: lgtm-hq/py-lintro/actions/<name>@<sha> # actions-v2.x.y
```

## Releasing an action

Each stable CLI publication proposes [runtime.json](runtime.json) after PyPI upload and
image promotion, together with the hashed Python requirements for the action. The
rolling `chore/action-runtime` PR tracks the newest proposal. Review the pins before
merging. The generator reads uv and Bun from `UV_VERSION` and `BUN_VERSION` in
`docker/tools.Dockerfile`, provider versions from `docker/ai-tools.Dockerfile` and both
commitlint packages from `package.json`.

The release job runs `scripts/ci/generate-action-runtime.sh` to fetch the Linux x86-64
archives and vendor checksum files, compile the wheel hashes with the verified uv
release, and run the manifest generator. The job checks the exact wheel against the
release manifest in an isolated directory. Each attempt uses a fresh local uv cache. If
the index lacks that version or wheel, the job retries after 5, 10 and 20 seconds, then
every 30 seconds up to three more times. Verification and lock resolution share a
150-second limit. Hash mismatches and unrelated resolution errors stop the proposal
immediately.

If the root commitlint pins change, update both exact versions in
`commit-message/package.json` and run `bun install --lockfile-only --ignore-scripts` in
that directory in the same change. The generator rejects stale direct versions and
unhashed packages. The tag script checks the locks from the selected commit.

Check **Propose public action runtime** on the tag run before tagging an action release.
A failed proposal leaves CLI publication intact. For a visibility delay, rerun only that
job once the wheel is available. It reuses the rolling PR. A rerun uses the original
tag, so changes to the generator or newer pins on main require regeneration on main
using the verified release hashes and promoted digests. Never republish the CLI to
repair the proposal. Rerunning an older proposal can cancel a waiting newer one. Check
the newest tag run afterward.

A maintainer or authorized agent runs the following from a trusted checkout with Git,
Python 3, jq, curl, Docker Buildx and lgtm-ai installed. Start at `2.0.0` once the first
action has landed. For a manifest-only update increment the patch number. For a new
action input or output increment the minor number and reset patch to zero. Never bump
the major without a migration note. This script accepts only v2.

1. Choose the reviewed merge commit on main. Replace `<sha>` with its full SHA and
   `2.0.0` with the intended version in both commands.
2. Run `./scripts/ci/tag-action-release.sh 2.0.0 <sha>` to preview. The script fetches
   main, verifies ancestry (on main, and not older than the newest action tag) and the
   next unused tag, validates the selected manifest, checks the PyPI wheel, and requires
   each pinned digest to be the Linux amd64 and arm64 index published under the pinned
   lintro version.
3. Confirm the printed commit and tag. Run
   `./scripts/ci/tag-action-release.sh 2.0.0 <sha> --push` to repeat validation, create
   the tag locally and push it through lgtm-ai. Action tags skip CLI publication.

Run
`LINTRO_CONTRACT_NETWORK=1 uv run pytest tests/contract/test_action_runtime_network.py`
to check the published wheel's CLI options against the checked-out manifest.

Action scripts read one pin at a time, for example
`python3 -I "$GITHUB_ACTION_PATH/../_lib/runtime.py" lintro`. The reader validates the
whole manifest and exits with status 2 on invalid input.

## Runtime provenance

Each action writes one line to the job summary as soon as its runtime is resolved, and
sets the `lintro-version` and `lintro-source` outputs:

```text
Lintro 1.2.3 · action manifest (`actions-v2.0.0`) · sha256:<image digest>
```

| `lintro-source`         | Meaning                                                      |
| ----------------------- | ------------------------------------------------------------ |
| `action manifest`       | The version or image pinned in `actions/runtime.json`        |
| `preprovisioned (bare)` | The `lintro` on `PATH`, as `lintro --version` reports it     |
| `source checkout`       | `actions/review` with `runtime: source`: the trusted build   |
| `not run (skipped)`     | The action stopped before any runtime was resolved           |
| `rejected`              | The pinned runtime is invalid or older than the action needs |

`caller override` is reserved: no action accepts a version override. The digest appears
for image runs only, and `actions/check` also sets it as the `lintro-digest` output.
When the installed or containerised lintro reports another version than `runtime.json`
pins, the reported one is shown with a warning. Provenance never goes into a pull
request comment.

## Renovate

Merge these entries into the consumer's Renovate configuration. The custom manager owns
the three paths because the native manager can interpret the prefixed tag as a branch.
Each update replaces the full SHA and its tag together. Use unquoted `uses:` values in
`.github/workflows/`. Quoted references and pins inside a composite `action.yml` are
outside this custom manager. Check those manually. The native manager reports the
repository as the package name, so the first rule checks the path in the original
reference as well.

```json
{
  "customManagers": [
    {
      "customType": "regex",
      "managerFilePatterns": ["/^\\.github/workflows/.*\\.ya?ml$/"],
      "matchStrings": [
        "uses: +lgtm-hq/py-lintro/actions/(?<depName>commit-message|review|review/finalize|check)@(?<currentDigest>[a-f0-9]{40}) +# +(?<currentValue>actions-v2\\.[0-9]+\\.[0-9]+)(?:\\s|$)"
      ],
      "packageNameTemplate": "lgtm-hq/py-lintro",
      "datasourceTemplate": "github-tags",
      "versioningTemplate": "regex:^actions-v(?<major>2)\\.(?<minor>[0-9]+)\\.(?<patch>[0-9]+)$"
    }
  ],
  "packageRules": [
    {
      "matchManagers": ["github-actions"],
      "matchPackageNames": ["lgtm-hq/py-lintro"],
      "matchJsonata": [
        "$substringBefore(replaceString, '@') in ['lgtm-hq/py-lintro/actions/commit-message', 'lgtm-hq/py-lintro/actions/review', 'lgtm-hq/py-lintro/actions/review/finalize', 'lgtm-hq/py-lintro/actions/check']"
      ],
      "enabled": false
    },
    {
      "matchManagers": ["custom.regex"],
      "matchPackageNames": ["lgtm-hq/py-lintro"],
      "matchDepNames": ["commit-message", "review", "review/finalize", "check"],
      "groupName": "Lintro actions"
    }
  ]
}
```

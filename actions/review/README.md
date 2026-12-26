# Review action

`actions/review` runs `lintro review` on one pull request with a provider credential and
makes sure the pull request learns when no review was produced.
`actions/review/finalize` is the matching step for the caller's finalizer job.

The action runs the lintro release pinned in the committed
[runtime manifest](../runtime.json). Its install step checks that this release's
`review` command offers `--result-file` and `--expect-head-sha`, and refuses a runtime
without either flag (`unsupported_runtime`).

## Usage

```yaml
# One whole workflow run per pull request at a time, so a finalizer always
# finishes before the next run's review starts.
concurrency:
  group: lintro-review-${{ github.event.pull_request.number }}
  cancel-in-progress: false

jobs:
  review:
    runs-on: ubuntu-26.04
    timeout-minutes: 55
    # Same-repository pull requests only.
    if: github.event.pull_request.head.repo.full_name == github.repository
    outputs:
      comment-status: ${{ steps.review.outputs.comment-status }}
      comment-url: ${{ steps.review.outputs.comment-url }}
    steps:
      # Mint the posting token in a step with id `app`. No checkout, or a
      # checkout of github.workflow_sha only. No step before this one runs
      # pull request code.
      - id: review
        uses: lgtm-hq/py-lintro/actions/review@<sha> # actions-v2.x.y
        with:
          repository: ${{ github.repository }}
          pr-number: ${{ github.event.pull_request.number }}
          expected-head-sha: ${{ github.event.pull_request.head.sha }}
          lane: anthropic
          read-token: ${{ github.token }}
          post-token: ${{ steps.app.outputs.token }}
          timeout-minutes: '40'
        env:
          CLAUDE_CODE_OAUTH_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}

  finalize:
    needs: review
    if: always()
    runs-on: ubuntu-26.04
    steps:
      # Mint the posting token in a step with id `app`; no checkout.
      - uses: lgtm-hq/py-lintro/actions/review/finalize@<sha> # actions-v2.x.y
        with:
          job-result: ${{ needs.review.result }}
          repository: ${{ github.repository }}
          pr-number: ${{ github.event.pull_request.number }}
          expected-head-sha: ${{ github.event.pull_request.head.sha }}
          run-url:
            ${{ github.server_url }}/${{ github.repository }}/actions/runs/${{
            github.run_id }}
          comment-status: ${{ needs.review.outputs.comment-status }}
          comment-url: ${{ needs.review.outputs.comment-url }}
          comment: 'true'
        env:
          GITHUB_TOKEN: ${{ steps.app.outputs.token }}
```

Provider credentials come only from the step's `env`, under the lane's
`credential_secret` name from
[`scripts/ci/ai_review_lanes.json`](../../scripts/ci/ai_review_lanes.json). There is no
credential input. The read token reads the pull request and its diff. The separate post
token writes the review and the notice, and needs pull request read access too: every
write is preceded by a read of the pull request's head.

Deleting a notice needs a verified posting account: the GraphQL viewer, the author of a
comment this run confirmed writing (the review's result, or the finalizer's
`comment-url` input), or the author of the notice the step has just created.
`notice-author` is only a hint for lintro's edit lookup; it never authorizes a deletion.
An installation token that GraphQL cannot name, with nothing confirmed, reports
`uncleared` rather than guess.

Pass the review's `comment` setting to the finalizer too: with `comment: false` the
finalizer writes nothing, even when the review job never reported.

Keep `timeout-minutes` below the job's timeout with room for setup (a few minutes) and
the final notice step (about one minute). The job timeout itself is the finalizer's
case.

The runner needs `/bin/bash`, `/bin/ps` and `/usr/bin/python3` (3.10 or later), and
`uv`, `node`, `npm`, `gh` and `git` on `PATH` outside the workspace. GitHub-hosted
Ubuntu runners have all of them. Linux X64 and ARM64 runners only.

## `runtime: source`

py-lintro's [own review](../../.github/workflows/ai-review.yml) reviews with the
unreleased lintro of its base branch. It sets `runtime: source`, which is of no use to
other callers: the action accepts it only as `uses: ./actions/review` inside a checkout
of `github.workflow_sha` of the repository that holds this action. A downloaded action
is refused (`unsupported_runtime`).

It differs from the default `release` runtime in these ways:

- The install step runs `uv sync --frozen --extra ai` on that commit's `uv.lock`, into
  `RUNNER_TEMP`. The caller installs the lane's agent CLI before the action, so any
  declared lane works, Cursor included.
- The review step runs [`run-ai-review.sh`](../../scripts/ci/run-ai-review.sh) from the
  checkout, which owns lane fallback, resumed review state, the lint-report wait and the
  lane verdicts. Its exit status is the check's colour; `blocking` does not change it. A
  deadline or a cancellation is red.
- A full or path review requested by comment (`REVIEW_REQUEST_MODE`) is not dropped when
  the head moves: each attempt is bound to one head, and a moved head gets up to two new
  attempts under the same deadline. If none delivers, the check is red and the pull
  request gets a "Requested review not delivered" comment. Push and `delta` rounds end
  green as `superseded`. A full or path request whose post GitHub does not confirm is
  red too, and its notice asks for the command again instead of a push.
- The caller's step `env` carries `LINTRO_REVIEW_CHAIN` (led by `lane`),
  `LINTRO_REVIEW_LANES` and each chain lane's credential under its secret name. Only
  those, the on-request `REVIEW_REQUEST_*` values, the artifact runtime token and the
  runner's event variables reach the wrapper. A credential outside the chain is still
  `competing_credential`.
- `comment` must stay `true`, and `mode` and `paths` stay unset.

## What the caller must guarantee

A composite action cannot protect a secret from a workflow the pull request already
controls. The caller's job must:

- run on `pull_request_target`, `issue_comment` or `workflow_run`, whose workflow file
  comes from the base or default branch (the action refuses every other event);
- guard the job to same-repository pull requests (the action also refuses a fork once it
  has verified the pull request);
- run no step that executes pull request code before the credential enters the job, and
  check out nothing but `github.workflow_sha`, if anything;
- serialise the whole workflow per pull request with a workflow-level concurrency group,
  as in the example, so an older run's finalizer cannot run after a newer run's review.

## Trust model

Every script step runs `/usr/bin/python3 -I -S` from `/bin/bash --noprofile --norc`,
with `BASH_ENV` and `ENV` set to `/dev/null`, so no interpreter, shell or startup hook
is looked up on `PATH` or in the workspace. The step logs a fixed label for each command
it starts, never the argument vector.

Before any refusal can post a notice, the action verifies the pull request with the read
token: the number must be a pull request (not an issue) of this repository, and its head
must still be `expected-head-sha`. Then, with a provider credential in scope, it refuses
before it installs anything:

| Refusal                                  | Reason code            | Notice |
| ---------------------------------------- | ---------------------- | ------ |
| Missing or invalid target                | `target_missing`       | No     |
| Repository not this one, or another base | `target_mismatch`      | No     |
| Head no longer `expected-head-sha`       | `target_mismatch`      | No     |
| Not a readable pull request              | `target_unreadable`    | No     |
| Invalid input                            | `invalid_input`        | No     |
| Not Linux X64 or ARM64                   | `unsupported_runtime`  | Yes    |
| lintro without the needed flags          | `unsupported_runtime`  | Yes    |
| Undeclared or Cursor lane                | `unsupported_lane`     | Yes    |
| No lane credential                       | `no_credential`        | Yes    |
| Another credential is set                | `competing_credential` | Yes    |
| Base URL, provider, cloud                | `endpoint_mismatch`    | Yes    |
| Event other than the three above         | `untrusted_event`      | Yes    |
| Workspace not verifiably safe            | `workspace_checkout`   | Yes    |
| A tool resolves into the workspace       | `workspace_tool`       | Yes    |
| Fork pull request                        | `fork_pr`              | Yes    |

- **Workspace.** Only two layouts pass: no `.git` anywhere in `GITHUB_WORKSPACE`, or
  every one at `github.workflow_sha`. The whole tree is walked, `node_modules` included.
  A symlinked directory, an unreadable directory, a symlinked or oversized piece of git
  metadata, an unreadable HEAD and a tree of more than 200,000 entries are refused
  rather than skipped. The head SHA alone is not enough: a `pull_request` checkout is a
  synthetic merge commit that differs from the head and still holds pull request code.
  HEAD is read from files; nothing in the checkout is run. A matching HEAD cannot attest
  the working files, so the review never reads the workspace.
- **Events.** On `pull_request` the workflow file itself comes from the merge commit, so
  `github.workflow_sha` is pull request code. `workflow_dispatch` runs the workflow file
  of any branch or tag the dispatcher picks, so it is refused too.
- **Tools.** `uv`, `npm`, `node`, `gh` and `git` must resolve, through any symlink, to
  files outside the workspace; `PATH` entries that resolve into it are dropped.
- **Isolation.** lintro and the agent CLI install into `RUNNER_TEMP` with an installer
  `HOME` and an allowlisted environment that holds no credential (the composite steps
  also blank every credential name). The review step verifies the pull request again
  before the credential is bound, then starts `lintro review --expect-head-sha` from an
  empty directory with a fresh review `HOME`, removed whatever happens; a removal
  failure is reported and turns the check red. A workspace `.lintro-config.yaml`, `.env`
  or `.venv` is never loaded, and caller variables such as `LINTRO_AI_*`, `VIRTUAL_ENV`
  and `PYTHONPATH` are not passed on. The agent CLI receives neither GitHub token.
- **Head binding.** With `--expect-head-sha` lintro refuses a pull request whose head
  differs at collection (`pr-head-moved`) and re-reads the head before every GitHub
  write, so a review of a superseded head never reaches the pull request. A result file
  for another head is treated the same way.
- **Deadline.** On the deadline or a cancellation the whole process tree gets TERM, then
  KILL, by process and by group, including agent CLIs in sessions of their own; on Linux
  the step adopts orphans as a subreaper.
- **Lane binding.** The lane row is resolved by `scripts/ci/resolve_review_lanes.py`,
  the same validator the dogfood review uses. The credential is rebound to the row's
  `credential_env` (or written to the review `HOME` for a file-form session). A gateway
  row's endpoint is set through `base_url_env`. The `release` runtime runs one lane and
  never falls back to another.

Without a working tree the agent reviews the diff that `gh` returns; the PR head is not
fetched into the isolated directory.

## Who owns the notice

| Cause                                            | Owner                   | Where                                    |
| ------------------------------------------------ | ----------------------- | ---------------------------------------- |
| Provider or context failure the CLI classifies   | CLI (`lintro review`)   | Separate notice, `posting: confirmed`    |
| Size refusal, budget skip, nothing reviewed      | CLI (`lintro review`)   | Notice or skip banner                    |
| Refusal, missing credential, install failure     | Action's last step      | `notice.py report`                       |
| CLI crash or deadline, result `started`/missing  | Action's last step      | `notice.py report`                       |
| CLI post unconfirmed (`failed` or `unknown`)     | Action's last step      | Reconciles by marker, author and attempt |
| Cleanup GitHub refused in the job                | Caller's finalizer job  | Retries the cleanup, never posts         |
| Failure before the action starts (token minting) | Caller's finalizer job  | `actions/review/finalize`                |
| Runner loss, job timeout, cancellation           | Caller's finalizer job  | `actions/review/finalize`                |
| A later delivered review                         | CLI, then the last step | Deletes this account's older notices     |

Rules every writer follows, the CLI included:

- The pull request and its head are verified before anything is decided, and again
  immediately before every POST and DELETE. A moved head is `superseded`; unreadable
  metadata writes nothing and is `unverified`. The review step's second read also
  repeats the fork check. A completed result that names no head is refused
  (`result_unverified`).
- A delivered review (board or skip banner) is never turned into a failure notice: if
  the report step cannot re-verify the target, it reports `uncleared`, and the finalizer
  only retries the cleanup. A deadline that fires after lintro finished does not
  override the finished result.
- A delivered board ends with a hidden
  `<!-- lintro-ai-review-delivered: RUN:ATTEMPT -->` stamp. A finalizer that finds a
  newer attempt's stamp is `superseded`; one that finds its own attempt's stamp only
  clears.
- A notice opens with `<!-- lintro-ai-review-failure-notice -->` and
  `<!-- attempt_id: RUN_ID:RUN_ATTEMPT -->`, uses the CLI's heading and closing line,
  and is matched by marker and author together. Another account's marked comment is
  never edited or deleted.
- Attempts are ordered by `(RUN_ID, RUN_ATTEMPT)`, not by comment ID. An attempt never
  publishes over, clears or deletes a newer attempt's notice. After writing, it lists
  again and withdraws its own notice if a newer one appeared meanwhile.
- A refused deletion or listing is never reported as settled.

The finalizer never reads pull request content. It reads the pull request's metadata
(number, base repository, head), the token's login and that login's own notices.

| `comment-status`         | Meaning                                       | Finalizer           |
| ------------------------ | --------------------------------------------- | ------------------- |
| `posted`, `reconciled`   | This attempt's notice is the current one      | Nothing             |
| `cli`                    | The CLI's notice is current, cleanup verified | Nothing             |
| `not-owed`, `disabled`   | No notice was owed, or comments are off       | Nothing             |
| `skipped`, `superseded`  | Unverified target, or a newer head owns it    | Nothing             |
| `unsettled`              | Notice in place, older cleanup refused        | Retries the cleanup |
| `uncleared`              | Review delivered, clearing refused            | Retries the clear   |
| `failed`, `unverified`   | Notice not written                            | Posts after failure |
| empty (action never ran) | Nothing known                                 | Posts after failure |

## Verdict

| Outcome                                                         | Check                    |
| --------------------------------------------------------------- | ------------------------ |
| Reviewed, with or without P1 findings                           | Green                    |
| Reviewed with `comment: false`                                  | Green                    |
| Skipped: `already_reviewed`, `converged`, `no_changes`          | Green                    |
| Superseded by a newer head                                      | Green                    |
| Partial coverage, nothing reviewed, budget                      | Red                      |
| Authentication failure, missing or invalid credential           | Red                      |
| Any refusal                                                     | Red                      |
| `failed`, `unverified`, `unsettled` or `uncleared` notice state | Red                      |
| Review `HOME` not removed                                       | Red                      |
| Any other no-review (provider down, crash, timeout, cancelled)  | Green, red if `blocking` |

The `lintro-version` and `lintro-source` outputs name the installed or rejected Lintro;
under `runtime: source` that is the checkout's own build. See
[runtime provenance](../README.md#runtime-provenance).

## Network hosts

The action changes no egress allowlist. A hardened caller allows:

| Need                   | Hosts                                                                                                                       |
| ---------------------- | --------------------------------------------------------------------------------------------------------------------------- |
| GitHub API and `gh`    | `api.github.com:443`, `github.com:443`                                                                                      |
| uv (setup-uv download) | `github.com:443`, `release-assets.githubusercontent.com:443`, `objects.githubusercontent.com:443`, `releases.astral.sh:443` |
| lintro from PyPI       | `pypi.org:443`, `files.pythonhosted.org:443`                                                                                |
| Agent CLI from npm     | `registry.npmjs.org:443`                                                                                                    |
| Lane `anthropic`       | `api.anthropic.com:443`                                                                                                     |
| Lane `zai`             | `api.z.ai:443`                                                                                                              |
| Lane `kimi`            | `api.moonshot.ai:443`                                                                                                       |
| Lane `openai`          | `api.openai.com:443`, `auth.openai.com:443`, `chatgpt.com:443`                                                              |

uv downloads a Python only when the runner has none at 3.11 or later (`github.com:443`,
`release-assets.githubusercontent.com:443`). The npm packages' own install scripts run,
as in the dogfood workflow. No live run has measured the hosts they reach.

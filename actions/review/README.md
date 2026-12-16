# Review action

`actions/review` runs `lintro review` on one pull request with a provider credential and
makes sure the pull request learns when no review was produced.
`actions/review/finalize` is the matching step for the caller's finalizer job.

> The committed [runtime manifest](../runtime.json) pins lintro 0.188.2, which has no
> `--result-file`. The action refuses that runtime (`unsupported_runtime`) until the
> manifest pins lintro 0.190.0 or later.

## Usage

```yaml
jobs:
  review:
    runs-on: ubuntu-26.04
    timeout-minutes: 55
    outputs:
      comment-status: ${{ steps.review.outputs.comment-status }}
    steps:
      # Mint the posting token in a step with id `app`. No checkout, or a
      # checkout of github.workflow_sha only.
      - id: review
        uses: lgtm-hq/py-lintro/actions/review@<sha> # actions-v2.x.y
        with:
          repository: ${{ github.repository }}
          pr-number: ${{ github.event.pull_request.number }}
          expected-head-sha: ${{ github.event.pull_request.head.sha }}
          lane: anthropic
          read-token: ${{ github.token }}
          post-token: ${{ steps.app.outputs.token }}
          notice-author: lintro-review[bot]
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
          notice-author: lintro-review[bot]
        env:
          GITHUB_TOKEN: ${{ steps.app.outputs.token }}
```

Provider credentials come only from the step's `env`, under the lane's
`credential_secret` name from
[`scripts/ci/ai_review_lanes.json`](../../scripts/ci/ai_review_lanes.json). There is no
credential input. The read token reads the pull request and its diff; the separate post
token writes the review and the notice.

Keep `timeout-minutes` below the job's timeout with room for setup (a few minutes) and
the final notice step (about one minute). The job timeout itself is the finalizer's
case.

The runner needs `python3` (3.11 or later), `node` and `npm`, `gh` and `git` on `PATH`
outside the workspace. GitHub-hosted Ubuntu runners have all of them. Linux X64 and
ARM64 runners only.

## Trust model

With a provider credential in scope the action refuses, before it installs anything:

| Refusal                   | Reason code            | Notice |
| ------------------------- | ---------------------- | ------ |
| Missing or invalid target | `target_missing`       | No     |
| Repository not this one   | `target_mismatch`      | No     |
| Moved head or other base  | `target_mismatch`      | No     |
| Unreadable pull request   | `target_unreadable`    | No     |
| Invalid input             | `invalid_input`        | No     |
| Not Linux X64 or ARM64    | `unsupported_runtime`  | Yes    |
| lintro older than 0.190.0 | `unsupported_runtime`  | Yes    |
| Undeclared or Cursor lane | `unsupported_lane`     | Yes    |
| No lane credential        | `no_credential`        | Yes    |
| Another credential is set | `competing_credential` | Yes    |
| Base URL, provider, cloud | `endpoint_mismatch`    | Yes    |
| Event other than trusted  | `untrusted_event`      | Yes    |
| Workspace checkout        | `workspace_checkout`   | Yes    |
| Fork pull request         | `fork_pr`              | Yes    |

- **Workspace.** Only two layouts pass: no `.git` within three levels of
  `GITHUB_WORKSPACE`, or every one at `github.workflow_sha`. The head SHA alone is not
  enough: a `pull_request` checkout is a synthetic merge commit that differs from the
  head and still holds pull request code. HEAD is read from files; nothing in the
  checkout is run.
- **Events.** `pull_request_target`, `issue_comment`, `workflow_dispatch` and
  `workflow_run`. On `pull_request` the workflow file itself comes from the merge
  commit, so `github.workflow_sha` is pull request code and the workspace check could
  not tell.
- **Isolation.** lintro and the agent CLI install into `RUNNER_TEMP`, with an
  allowlisted environment that holds no credential (the composite steps also blank every
  credential name). `lintro review` starts from an empty directory under `RUNNER_TEMP`
  with its own `HOME`, so a workspace `.lintro-config.yaml`, `.env` or `.venv` is never
  loaded. `PATH` entries inside the workspace are dropped, and caller variables such as
  `LINTRO_AI_*`, `VIRTUAL_ENV` and `PYTHONPATH` are not passed on.
- **Lane binding.** The lane row is resolved by `scripts/ci/resolve_review_lanes.py`,
  the same validator the dogfood review uses. The credential is rebound to the row's
  `credential_env` (or written to the isolated `HOME` for a file-form session). A
  gateway row's endpoint is set through `base_url_env`. The action runs one lane and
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
| Failure before the action starts (token minting) | Caller's finalizer job  | `actions/review/finalize`                |
| Runner loss, job timeout, cancellation           | Caller's finalizer job  | `actions/review/finalize`                |
| A later delivered review                         | CLI, then the last step | Deletes this account's notices           |

Every notice opens with `<!-- lintro-ai-review-failure-notice -->` and
`<!-- attempt_id: RUN_ID:RUN_ATTEMPT -->`, uses the CLI's heading and closing line, and
is matched by marker and author together. A notice for the current attempt is kept;
after a confirmed write every older notice by the same account is deleted. Neither step
edits the findings board.

The finalizer never reads pull request content. It reads the head SHA (a moved head
means a newer run owns the notice), the token's login and that login's own notices. It
posts nothing when the job succeeded, was skipped, or the action's `comment-status`
shows the notice was settled in the job.

## Verdict

| Outcome                                                | Check                    |
| ------------------------------------------------------ | ------------------------ |
| Reviewed, with or without P1 findings                  | Green                    |
| Skipped: `already_reviewed`, `converged`, `no_changes` | Green                    |
| Partial coverage, nothing reviewed, budget             | Red                      |
| Authentication failure, missing or invalid credential  | Red                      |
| Any refusal                                            | Red                      |
| A notice that is owed but GitHub refused               | Red                      |
| Any other no-review (provider down, crash, timeout)    | Green, red if `blocking` |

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

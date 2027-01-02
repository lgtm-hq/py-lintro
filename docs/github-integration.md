# GitHub Integration Guide

This guide explains how to set up Lintro with GitHub Actions for automated code quality
checks, coverage reporting, and CI/CD integration.

## Pinning public actions

For each published action, resolve its `actions-v2.x.y` tag to a full commit SHA. That
commit pins the CLI, image digests and companion packages. Keep the tag comment in sync
with the SHA using the [Renovate rule](../actions/README.md#renovate).

```yaml
- uses: lgtm-hq/py-lintro/actions/<name>@<sha> # actions-v2.x.y
```

## Quick Setup

The repository includes pre-configured GitHub Actions workflows. To activate them:

1. **Enable GitHub Pages** in repository settings (for coverage badges)
2. **Push to main branch** to trigger workflows
3. **Add badges** to your README.md (optional)

## Available Workflows

### 1. Quality Check Workflow

**File:** `.github/workflows/docker-ci.yml` (`dogfooding-quality` job)

Delegates to lgtm-ci `reusable-quality.yml`, linting with the Docker image built in the
same workflow run (`lintro-image: ghcr.io/lgtm-hq/py-lintro:ci-<run_id>`). Posts results
as a PR comment.

**Triggers:** Pull requests, pushes to main, merge queue, manual dispatch (via
docker-ci).

### 1b. Required Lint Check (`lintro-code-quality`)

**File:** `.github/workflows/docker-ci.yml` (`code-quality-gate` and
`lintro-code-quality` jobs)

The `code-quality-gate` job rolls the effective dogfooding lint attempt up into the
single required `lintro-code-quality` check.

**The gate fails closed (#2296).** When the lint job is killed (SIGTERM, `exit 143`),
cancelled, or times out, it produced **no lint verdict** — and a check that never ran
must not report success. The gate writes `status=no-verdict`, `infra-flake=true` and
goes **red**. The job summary then says the following, so the red check is not mistaken
for a lint violation:

```text
No lint verdict (runner loss); auto-rerun will retry (run attempt N; up to 3 automatic reruns)
```

`.github/workflows/auto-rerun-on-infra-failure.yml` reruns the failed jobs on that
signature, up to three **reruns** — the original run is attempt 1, so the last eligible
attempt is 4, and the summary says so once the budget is spent. The check turns green
only once a rerun produces a real lint verdict. For pull requests,
`all-checks-gate-rerun.yml` refreshes failed gates on that commit that finished before
the latest successful retry. For other events the infrastructure watcher's
`refresh-gate` job handles this through `scripts/ci/refresh-all-checks-gate.py`. It acts
on any successful attempt 2+, automatic or manual, and the re-run gate judges every
check again. Runner noise is still _classified_ (`scripts/ci/is-infra-flake-failure.sh`)
— it is just no longer absorbed into a green check.

The one failure still absorbed is the mirror image: lint reported `status=passed` /
`exit-code=0` and only a post-lint step of the surrounding job failed. That is a real
verdict, so the check stays green with `infra-flake=true` — and image promotion in the
`publish` job still refuses to promote an image built on an `infra-flake=true` run.

### 2. Test Suite & Coverage

**File:** `.github/workflows/test-ci.yml` and `.github/workflows/docker-ci.yml`

**Features:**

- 🧪 **Unit test coverage** via lgtm-ci `reusable-test-python.yml` (Python 3.11 + 3.14)
- 🐳 **Docker integration tests** in `docker-ci.yml`

### 4. Lintro Report Workflow

**File:** `.github/workflows/lintro-report-scheduled.yml`

**Features:**

- 📊 **Comprehensive codebase analysis** with Lintro
- 📈 **Report generation** in multiple formats (Grid, Markdown)
- 📋 **GitHub Actions summary** with detailed results
- 📦 **Artifact upload** for report retention
- 🌐 **Optional GitHub Pages deployment** for report hosting

If you want to publish the weekly report to Pages, prefer using a dedicated
`deploy-pages` job gated on the report workflow.

### 4b. AI Review (Dogfood) Workflow

**File:** `.github/workflows/ai-review.yml`

py-lintro dogfoods its own `lintro review` command on every eligible pull request. The
workflow runs an AI diff review and prints the JSON result to the job log.

**Features:**

- 🤖 **AI diff review** via `lintro review --pr <n> --depth 1 --output json`
- 🛡️ **Trusted install** — lintro is installed from the **commit that supplied the
  workflow** (`github.workflow_sha`: the tip of the PR's base branch, or the default
  branch on a comment-triggered run), never the PR head. The code that runs with the
  credential is always trusted, so a PR cannot substitute its own `lintro/**` to
  exfiltrate it. The PR is still reviewed: `lintro review --pr` fetches the diff through
  `gh` (GitHub API), so the PR's changes are reviewed as data and never executed with
  the secret. Trade-off: a PR that breaks the review code itself isn't caught by this
  job — that is covered by the unit tests.
- 🔑 **A declared lane, selected by a variable (ADR-0011)** — runs the `cli` transport
  on the lane the repository variable `LINTRO_AI_PROVIDER` names in the committed
  manifest `scripts/ci/ai_review_lanes.json` (`anthropic`, `openai`, `cursor`, `zai` or
  `kimi`; unset means the manifest's default). `LINTRO_AI_MODEL` overrides that row's
  default model. Transport, endpoint, egress and the credential binding come from the
  row: a secret-free `lane` job resolves it, the review job's allowlist and credentials
  follow from the outputs, and `run-ai-review.sh` exports the row's values over the
  committed `.lintro-config.yaml` and refuses when the effective config, a competing
  credential or a base-URL override disagrees with the row. `LINTRO_AI_MAX_COST_USD` and
  `LINTRO_AI_REVIEW_PR_BUDGET_USD` remain the budget variables. The default lane is the
  Claude subscription: the pinned `claude` CLI authenticated by
  `CLAUDE_CODE_OAUTH_TOKEN`. `ANTHROPIC_API_KEY` is deliberately **not** in scope, and
  `LINTRO_CLI_BARE: never` keeps `--bare` off the command line so an OAuth session is
  actually used (#1838). CLI versions are pinned in `docker/ai-tools.Dockerfile` and
  installed from npm at those exact versions.
- 💸 **Operator-set spend ceiling (advisory under the CLI transport)** — the trusted
  base config ships **no** `ai.max_cost_usd`, so there is no committed default cap. A PR
  still cannot raise spend: the workflow installs lintro from `github.workflow_sha` and
  forwards `LINTRO_AI_MAX_COST_USD` from the repository Actions variable. Operators set
  that variable to a positive USD cap or to `uncapped` (overlay `0` is rejected as
  ambiguous). It prices only the tokens lintro billed itself, so on the `cli` transport
  — where the call bills the subscription — it bounds lintro's own accounting rather
  than enforcing spend. Setting a cap does **not** serialize provider calls: the budget
  checks and charges the ceiling around each call rather than holding a lock across it,
  so budgeted chunk reviews still run concurrently. The trade-off is that calls already
  in flight when the ceiling is reached still finish, so the final total can overshoot
  `ai.max_cost_usd` by roughly one round of concurrent calls.
- 🟡 **Loud but non-blocking** — the check is deliberately **not** required, but it is
  not unconditionally green either: it reddens whenever no review was produced (missing
  or dead credential, depleted balance, unreachable provider, lintro-side failure). See
  the No-Silent-Skip note in #1826 — a `continue-on-error` job rewrites its conclusion
  to `success`, which is how "AI Review ✓" meant nothing for months.
- ⏭️ **Skipped, not failed, where it cannot run** — draft PRs and fork PRs (which cannot
  read secrets) never start the job at all.

To activate it, add the secret the lane's row binds (**Settings → Secrets and variables
→ Actions**): `CLAUDE_CODE_OAUTH_TOKEN` (mint with `claude setup-token`) for
`anthropic`, `CODEX_AUTH_JSON` for `openai`, `CURSOR_API_KEY` for `cursor`,
`ZAI_AUTH_TOKEN` for `zai`, `KIMI_API_KEY` for `kimi`. To switch lanes, set the
repository variable `LINTRO_AI_PROVIDER` to the lane id, and optionally
`LINTRO_AI_MODEL`; the switch reaches every open PR on its next run. Optionally set
`LINTRO_AI_MAX_COST_USD=uncapped`. Because reviews run using lintro from the commit that
supplied the workflow, the credential is safe to enable.

#### Activation precondition (security audit #1317)

Before enabling the provider credential, confirm the dogfood workflow still satisfies
all four controls (also asserted in `tests/scripts/test_run_ai_review.py`):

1. **Same-repo only** — the job `if` guard requires
   `pull_request.head.repo.full_name == github.repository` (fork PRs never run).
2. **Trusted install** — the checkout step uses `github.workflow_sha`, never the PR
   head, so code that runs with the credential is always the commit that supplied the
   workflow. The `claude` CLI is installed at a version pinned in that same trusted
   checkout.
3. **Secret ordering** — `CLAUDE_CODE_OAUTH_TOKEN`, `CURSOR_API_KEY`, `CODEX_AUTH_JSON`,
   `ZAI_AUTH_TOKEN` and `KIMI_API_KEY` are injected only into the final review step's
   `env`, after checkout, the CLI install, and dependency install.
4. **Lane-selected credentials** — each secret is forwarded by one literal expression
   gated on its lane being in the resolved chain, never by a variable's presence.

These controls landed with #1074; #1317 verified them against current `main`. A
dedicated GitHub Environment with required reviewers is optional once (1–4) hold. Re-run
the audit if the checkout ref, job guard, secret injection site, or the chain-gated
credential-forwarding expressions change.

#### JSON error contract

Under `--output json`, a **provider failure** (invalid key, rate limit, depleted
quota/credits, 5xx, or a malformed model response) emits a stable machine-readable error
envelope on **stdout** and exits with code **`2`**, so CI consumers can classify
failures without scraping human-readable stderr prose:

```json
{
  "error": {
    "kind": "auth_failed",
    "code": null,
    "provider": "anthropic",
    "status": 401,
    "retryable": false,
    "message": "Anthropic authentication failed: Error code: 401 - authentication_error"
  }
}
```

| Field       | Type            | Meaning                                                                 |
| ----------- | --------------- | ----------------------------------------------------------------------- |
| `kind`      | string (enum)   | Canonical classification (see below). Stable across providers.          |
| `code`      | string \| null  | Context error code, or `null` for provider failures.                    |
| `provider`  | string          | Provider identifier, lowercased (e.g. `anthropic`, `openai`, `cursor`). |
| `status`    | integer \| null | Provider HTTP status, or `null` when absent or for context errors.      |
| `retryable` | boolean         | `true` for transient conditions safe to retry unchanged.                |
| `message`   | string          | The most specific underlying cause text.                                |

`kind` is one of: `auth_failed`, `insufficient_credits`, `quota_exceeded`,
`rate_limited`, `context_length`, `server_error`, `timeout`, `invalid_response`,
`provider_unavailable`, `context_unavailable`, `unknown`. `retryable` is `true` only for
`rate_limited`, `server_error`, and `timeout`.

**Exit codes under `--output json`:**

| Code | Meaning                                                                              |
| ---- | ------------------------------------------------------------------------------------ |
| `0`  | Review completed without P1 findings, or explicit no-changes skip.                   |
| `1`  | Review completed **with** P1 findings. Success envelope on stdout.                   |
| `2`  | Provider/execution/context collection failure. **Error** envelope (above) on stdout. |

Context failures carry `error.code` (the stable `ReviewContextErrorCode`) and the full
command/cause in `error.message`. They are not provider-unavailable or provider fallback
conditions. Exit 0 can instead carry a disclosed skip: `outcome: no_changes`,
`review_ran: false`, and `skipped_files` with paths and reasons. No review ran, no
coverage is claimed, and no state or findings are advanced. Under `--post`, stored
findings are kept with a skip note when state is recoverable; otherwise nothing is
posted. A raw PR diff missing despite GitHub reporting changed files is an exit-2
context failure, checked before filters.

Exit `2` disambiguates a provider or context error from the P1-findings exit `1`, so
consumers never have to guess whether stdout holds a review or an error — check for the
top-level `error` key.

#### Review result file (schema 1)

Use `lintro review --pr 7 --post --result-file result.json` to capture the outcome
independently of stdout and stderr. The parent directory must exist and be writable. In
a container, mount the **directory** rather than a single result file. Lintro writes a
temporary file beside the destination and atomically renames it over the result. Both
records use mode `0644` so another runner user can read them.

After argument parsing and before loading review configuration, the CLI atomically
replaces any previous result with a `started` record. An unwritable result path exits 2
before any review or posting runs. An initial write failure or argument parsing error
can leave an older file in place. Treat a record whose `attempt_id` differs from the
current attempt as missing. Use a fresh path for each standalone invocation. A handled
exit replaces the start record again. A crash or kill can leave `started` even after
GitHub accepted a comment.

The JSON object always has these fields. Unknown or inapplicable values are `null`.

| Field                                    | Meaning                                                                                                                                                                                                          |
| ---------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `schema`, `lintro_version`               | Integer `1` and the CLI version string.                                                                                                                                                                          |
| `attempt_id`                             | `GITHUB_RUN_ID:GITHUB_RUN_ATTEMPT` in Actions, otherwise a generated UUID in hex.                                                                                                                                |
| `repository`, `pull_request`, `head_sha` | Repository slug, integer PR number and reviewed head when known.                                                                                                                                                 |
| `started_at`, `finished_at`              | ISO 8601 UTC strings. The finish time is null until exit.                                                                                                                                                        |
| `status`                                 | `started`, then `reviewed`, `skipped` or `no-review`.                                                                                                                                                            |
| `reason`, `reason_text`                  | Stable code and safe description without raw provider or command output.                                                                                                                                         |
| `exit_code`                              | Null until exit, then the original integer exit code (0, 1 or 2).                                                                                                                                                |
| `posting`                                | `disabled` without `--post`, `not-attempted` when no write was tried, `confirmed` for an acknowledged write by this invocation, `failed` for rejection or publication failure, `unknown` for uncertain delivery. |
| `comment_kind`                           | `sticky` for a board or skip banner, `failure_notice` for an error notice.                                                                                                                                       |
| `comment_id`, `comment_url`              | Numeric GitHub issue comment ID and API-supplied `html_url` after confirmation, when available.                                                                                                                  |
| `posting_error`                          | Safe failure description, including HTTP status when available.                                                                                                                                                  |
| `notice_lookup`                          | Author lookup method. `viewer` and `environment` identify a login before posting. `marker` creates first without editing any candidate.                                                                          |
| `notice_author`                          | REST login used for matching or learned from the create response.                                                                                                                                                |

A failed post leaves the review exit code unchanged. Confirmation covers only a primary
comment write acknowledged during this invocation. Looking up an old board, archiving it
or posting inline findings cannot confirm delivery. HTTP 4xx means `failed`. HTTP 5xx, a
timeout or a missing create ID means `unknown` because GitHub may have accepted the
write. With `--post` and no token, `posting` is `failed` and `posting_error` is
`missing_github_token`.

For a caller that requested posting, reconcile an unknown outcome by marker and current
attempt ID before issuing a notice. Treat a missing, unparseable or mismatched record as
`unknown`. Use the author rules below during reconciliation. If delivery is already
confirmed, no fallback notice is owed. `disabled` also requires no notice.

**Yes** means post a “review did not run” notice. **Delivery** means post “review
produced but not delivered”, including a partial review interrupted before posting.
**No** means no notice is owed. A dash means the combination cannot occur.

| Status      | Reason                                                                 | `not-attempted` | `failed` | `unknown` |
| ----------- | ---------------------------------------------------------------------- | --------------- | -------- | --------- |
| Missing     | Absent, unparseable or wrong `attempt_id`                              | —               | —        | Yes       |
| `started`   | `started`                                                              | —               | —        | Yes       |
| `reviewed`  | `completed`                                                            | Delivery        | Delivery | Delivery  |
| `reviewed`  | `partial`                                                              | Delivery        | Delivery | Delivery  |
| `skipped`   | `already_reviewed`                                                     | No              | No       | No        |
| `skipped`   | `converged`                                                            | No              | No       | No        |
| `skipped`   | `no_changes`                                                           | No              | No       | No        |
| `skipped`   | `diff-too-large`                                                       | Yes             | Yes      | Yes       |
| `skipped`   | `gh-diff-size-refused`                                                 | Yes             | Yes      | Yes       |
| `skipped`   | `budget` before any work                                               | Yes             | Yes      | Yes       |
| `no-review` | `nothing_reviewed`                                                     | Yes             | Yes      | Yes       |
| `no-review` | `command_error`                                                        | Yes             | Yes      | Yes       |
| `no-review` | Any other context code or provider kind above, including `auth_failed` | Yes             | Yes      | Yes       |
| `no-review` | `no_review_requested`                                                  | No              | No       | No        |

A size refusal still exits 2. A skip banner needs recoverable board state, so
`no_changes` or `converged` can legitimately leave the board untouched.

With the flag, a failure leaves the board intact and posts a separate notice. A fallback
must use the same GitHub account. Resolve GraphQL `viewer.login`, adding `[bot]` for a
`Bot`. If GitHub refuses that query, use the `LINTRO_NOTICE_AUTHOR` environment variable
(there is no flag). Set it to the exact REST `user.login`, for example
`lintro-review[bot]` or `github-actions[bot]`. It only names an edit candidate: deleting
a notice needs the viewer login, or the REST author of a write this invocation made.

With a known login, edit only that author's newest comment matching both opening lines
below, substituting the current attempt ID. Create if no match exists or the edit
returns 403 or 404. Without a known login, **always create first**. Anyone can copy the
marker and public attempt ID. Only a create response can establish a new author. Skip
cleanup if the response lacks a login.

```html
<!-- lintro-ai-review-failure-notice -->
<!-- attempt_id: 314:2 -->
```

Attempts are ordered by `(GITHUB_RUN_ID, GITHUB_RUN_ATTEMPT)`, never by comment ID,
because comment IDs order writes, not reviews. The current attempt comes from the result
file's record, or from those two variables without one, so ordering does not depend on
`--result-file`. Outside Actions the attempt cannot be ordered, and its cleanup leaves
every ordered notice alone.

- An attempt does not post while the same author already has a notice for a newer
  attempt. After its own write it lists again and withdraws its notice if a newer one
  appeared meanwhile.
- After a confirmed write it deletes the same author's notices for older attempts, for
  attempt IDs that cannot be ordered (a legacy notice), and its own duplicates with
  lower IDs. A same-attempt notice with a higher ID belongs to a concurrent writer,
  whose cleanup retires this one.
- A delivered round (board, skip banner or recovered error page) clears only the posting
  account's notices up to its own attempt. Another account's marked comment and a newer
  attempt's notice are never deleted. Without a verified login nothing is cleared.
- With `--result-file` inside Actions, a delivered board or skip banner ends with
  `<!-- lintro-ai-review-delivered: RUN:ATTEMPT -->`. No notice is posted while the
  posting account's board names a newer attempt.

#### Binding a review to one head

`lintro review --pr 7 --expect-head-sha <sha>` reviews pull request 7 only while its
head is `<sha>`. The value must be a full lowercase commit SHA, and the flag needs
`--pr`. A different head at collection ends the review with the context error
`pr-head-moved` (exit 2) and posts nothing. With `--repo`, the diff is then fetched by
commit (`base...head` through the compare API) rather than by the mutable pull request
number. With `--post`, every GitHub write first re-reads the pull request without
following redirects, and a moved or unreadable head skips the write, so a review of a
superseded head never reaches the pull request. The public review action passes the
flag.

#### Requesting a review from a pull-request comment

A user with write access (`admin`, `maintain` or `write`) can ask for a review round by
commenting on an open, non-draft pull request from a branch of this repository. The
command must be the first line of the comment:

| Comment                              | Review                                                                  |
| ------------------------------------ | ----------------------------------------------------------------------- |
| `@lintro review`                     | Full review of the whole diff; carried coverage is discarded (`--full`) |
| `@lintro review delta`               | The change since the last recorded round, like a push                   |
| `@lintro review <path> [<path> ...]` | Only files under these path prefixes (`--path`)                         |

Path arguments are prefixes, not globs: `*`, `?`, `..` segments, absolute paths, a
leading `-`, and characters outside `A-Z a-z 0-9 . _ / -` are refused. At most 20
prefixes per request, each up to 200 characters.

- An accepted request gets a 👀 reaction and runs the same review job as a push: the
  same sticky comment, the same review state, the same review slot (see
  [Review slots and the per-PR budget](#review-slots-and-the-per-pr-budget)) and
  55-minute cap. A request never cancels a push's review and a push never cancels a
  request's review: both run, one after the other, and the later one updates the sticky
  comment.
- A head that moves does not drop a full or path request. The request follows it: the
  review is bound to the new head, at most twice more after it has started, within the
  same deadline. Nothing is ever posted for the old head. If the request still cannot be
  delivered, the check fails and a comment on the pull request asks you to comment
  again. `@lintro review delta` and push reviews leave the new head to its own push run.
- A malformed request from a writer gets a reaction and the usage text as a reply, on
  any pull request (the pull-request checks apply only to a well-formed request).
- A request from anyone without write access or from a bot account, and a well-formed
  request on a closed, draft or fork pull request, are ignored: the workflow logs why
  and posts nothing.
- The review job checks the pull request again when it starts, after any wait in the
  queue. If it has since been closed, turned into a draft, or is no longer from this
  repository, the review is skipped and logged. If it cannot be read at that point, the
  job fails with a visible reason, so the requester can ask again.
- Other comments never start or cancel a review.

The request is validated in a separate `request` job that holds no secrets and only a
read-only token (`scripts/ci/resolve_review_request.py`, with the parser in
`lintro/ai/review/commands.py`). The comment text reaches it only through the
environment, never a shell line. On `issue_comment` there is no pull-request base
commit, so the review job installs lintro from the commit that supplied the workflow
(`github.workflow_sha`). `issue_comment` is not affected by GitHub's 2026-11-02 default
restriction on `pull_request_target`.

#### Review slots and the per-PR budget

**Two review slots (#2796).** At most two review jobs run at once across the repository.
Each job waits in one of two queues, `ai-review-slot-even` or `ai-review-slot-odd`,
chosen by the parity of the pull request's number. Every round of one pull request, push
or on-request, uses the same slot, so two rounds of one pull request never run at the
same time and never race on the sticky comment or the review state. A queued review
waits (`cancel-in-progress: false`, `queue: max`); it is never dropped. The split is
static: two busy pull requests of the same parity queue behind each other while the
other slot is idle. The per-pull-request cancel group for pushes and the job's 55-minute
cap are unaffected.

**Per-PR review budget (#2796).** `ai.review_pr_budget_usd` caps the total review spend
across every round of one pull request: push, delta, full and targeted on-request rounds
alike. It is unset by default: there is no check and no sticky line.

- **Spend** is the pull request's cumulative review spend (`pr_spend_usd` in the review
  state) plus the running round's spend so far. Every round adds its cost when it
  finishes: everything it charged, including a call whose result was dropped (a chunk
  cancelled at a budget stop), so the sticky line shows the figure the next round
  enforces against (#2814). Every mid-run checkpoint stores the running round's spend
  too. So a round that is killed after a checkpoint still counts, and the next round
  starts from that figure. The total only grows: pruning the run history to the newest
  30 rounds never lowers it. A state written before this total existed seeds it from the
  rounds it kept. The spend a round incurs after its last checkpoint (for example,
  synthesis or verification) counts only when the round finishes or stops gracefully; a
  hard kill after that point loses it.
- **Enforcement** mirrors `ai.max_cost_usd`. The `LINTRO_AI_REVIEW_PR_BUDGET_USD`
  Actions variable, which the workflow forwards, always enforces. A budget set only in
  `.lintro-config.yaml` enforces only when spend is billed or estimated. So under the
  `cli` transport, a budget set only in the config is display-only, and the sticky line
  says so. The variable still enforces there. The variable takes a positive USD figure
  or `uncapped`; `0` is rejected as ambiguous.
- **Checks** run before the round's first provider call and at the round cap's existing
  check points, before each chunk and each later pass. A budget already spent stops the
  round before any provider call. A round that crosses the budget finishes the call in
  flight and stops before the next one. The limit is whichever is tighter: the budget or
  `ai.max_cost_usd`.
- **Parallelism is unchanged** by a budget, enforced or not. Chunk calls still run
  concurrently, so a round can overshoot the budget, but only by the calls already in
  flight when it is reached: each call reserves its estimate against the budget before
  it starts, and a call that would start past the limit does not. This is the same trade
  `ai.max_cost_usd` accepts.
- **On the `cli` transport** the figures are a runtime bound, not a bill: the sticky
  line and the stop reason both end with "(runtime bound on the cli transport)".
- **The stop is graceful.** Findings so far are posted, coverage is saved, and the stop
  reason reads `PR budget ($40.00) reached`. The sticky comment shows
  `PR budget: $X of $Y` on every round, where `X` includes the current round.
- **The check's outcome at the budget:**
  - Coverage of the head is incomplete: the check goes red (exit 1) with its own
    `pr_budget` outcome and the headline
    `PR review budget reached — N/M files covered at HEAD`. Later rounds stop at the
    same budget, so raise the variable to review the rest, or leave the pull request as
    it is.
  - Coverage carried from earlier rounds is complete: every file is already covered at
    the head, so the check is green (exit 0), like any complete review.
- **Choosing a figure:** on #2806, the round on the second head cost
  **$10.03** and the
  round on the third **$7.63**, so two rounds cost about
  $17.66. A budget that stops a
  runaway pull request without cutting off a normal three-to-four-round one sits around
  **$40–60**.
  Unset keeps today's behaviour.

### 5. Docker Image Publishing

**File:** `.github/workflows/docker-build-publish.yml`

**Features:**

- 🐳 **Automated Docker image building** and publishing to GHCR
- 🏷️ **Smart tagging** - Latest, main branch, and semantic versions
- 🔄 **Release integration** - Images published on releases
- 📦 **GHCR integration** — Full image at `ghcr.io/lgtm-hq/py-lintro`
- 📦 **GHCR base image** — Minimal image at `ghcr.io/lgtm-hq/py-lintro-base`

The **full** image (`ghcr.io/lgtm-hq/py-lintro`) includes the runtime and optional
tooling so you can run Lintro out of the box. The **base** image
(`ghcr.io/lgtm-hq/py-lintro-base`) is a slimmer layer with core dependencies only—use it
when you want a smaller footprint, CI-only steps, or a foundation for a custom image.
Add your own packages or layers on top of the base as needed.

```dockerfile
FROM ghcr.io/lgtm-hq/py-lintro-base
# Install project-specific tools or copy your app here
```

### 7. OpenSSF Allstar (Repository Security Enforcement)

Allstar is an OpenSSF GitHub App that enforces repository security policies org-wide or
per-repo. To enable at the repo level:

- Create `.allstar/` with:
  - `allstar.yaml` → enable opt-in at repo level
  - `branch_protection.yaml`, `binary_artifacts.yaml`, `outside.yaml`, `security.yaml`
    each with `optConfig: { optIn: true }` and `action: issue` as a safe default.

Install and configure via the Allstar app and docs:

- App install: `https://github.com/apps/allstar-app`
- Policies and schema: `https://github.com/ossf/allstar#policies`
- Manual install guide: `https://github.com/ossf/allstar/blob/main/manual-install.md`

Notes:

- Org-wide management prefers an org `.allstar` repository with opt-out strategy.
- Repo-level configs require org `disableRepoOverride` to be false to take effect.

**Usage in CI/CD:**

You can use the published Docker image in your own CI/CD pipelines:

```yaml
# GitHub Actions example
- name: Run Lintro with Docker
  run: |
    docker run --rm -v ${{ github.workspace }}:/code \
      ghcr.io/lgtm-hq/py-lintro:latest check --output-format grid

# GitLab CI example
lintro:
  image: ghcr.io/lgtm-hq/py-lintro:latest
  script:
    - lintro check --output-format grid
```

## Setting Up in Your Repository

### 1. Copy Workflow Files

Copy the workflow files from this repository to your project:

```bash
mkdir -p .github/workflows
cp .github/workflows/*.yml your-project/.github/workflows/
```

### 2. Customize for Your Project

Edit the workflow files to match your project structure:

```yaml
# .github/workflows/docker-ci.yml — dogfooding-quality calls lgtm-ci reusable-quality
# with lintro-image set to the CI-built ghcr.io/lgtm-hq/py-lintro:ci-<run_id> tag.
```

### 3. Configure Repository Settings (optional for Pages)

**Enable GitHub Pages:**

1. Go to repository **Settings** → **Pages**
2. Select **Source:** "GitHub Actions"
3. Your coverage badge will be available at:
   `https://lgtm-hq.github.io/py-lintro/badges/coverage.svg`

## Release Automation (Single Release Train)

The repository ships with fully automated releases and PyPI publishing via lgtm-ci
reusable workflows.

- **Automated Release PR** (`.github/workflows/release-version-pr.yml`)
  - On push to `main`, computes the next version from Conventional Commits
  - Updates version files via lgtm-ci ecosystem updaters
  - Opens a Release PR (no direct push to main); it is merged deliberately once its
    generated changelog has been read, never auto-merged (#2694)

- **Auto Tag on Main** (`.github/workflows/release-auto-tag.yml`)
  - After the Release PR is merged, creates/pushes the version tag
  - GitHub Release is created by `publish-pypi-on-tag.yml` on tag push

- **Publish to PyPI on Tag** (`.github/workflows/publish-pypi-on-tag.yml`)
  - On tag push (e.g., `1.2.3`), verifies tag equals `pyproject.toml` version
  - Uses Trusted Publishing (OIDC) to upload to PyPI
  - Also creates a GitHub Release and attaches built artifacts

> End-to-end: Conventional commits → Release PR (merged by hand) → Tag created → PyPI
> publish.

### Permissions Model (least privilege)

- Default each workflow to `permissions: { contents: read }`.
- Grant elevated permissions only where required:
  - Tag creation job: `contents: write`.
  - PyPI publish job: `id-token: write` (for OIDC) and `contents: write` only if
    creating a GH Release.
  - PR comment jobs: `pull-requests: write`.

### Why we do not allow `astral-sh/setup-uv`

Our Actions policy requires that all actions (including transitive actions used by
composites) are allowlisted and pinned to a full commit SHA. The `astral-sh/setup-uv`
action invokes `actions/setup-python@v5` internally, which is both not on our allowlist
and referenced by tag (not a 40-char SHA). This causes policy enforcement to block any
job that uses `setup-uv`.

To comply, we replaced it with an internal composite `setup-env` that:

- installs `uv` via `pip` (no nested actions),
- provisions the requested Python version via `uv python install`, and
- syncs dependencies, keeping our pipeline policy-compliant.

Deprecated/manual flows (e.g., direct Release creation workflows) are removed to avoid
parallel release paths.

### Labels & guards

- Release PRs are labeled `release-bump` to make them easy to target in policies.
- Automatic tagging is handled by `release-auto-tag.yml` after Release PR merges. Use
  the squash title `chore(release): version X (#PR)`, where `X` is the version without a
  `v` prefix, for example `chore(release): version 0.175.1 (#3110)`.

### Recover a missing release tag

If a release PR was merged with an unsupported squash title and its tag is absent, use
the auto-tag workflow's optional `version` dispatch input. After the recovery workflow
change reaches `main`, confirm that main still contains the intended version in its
version files, then dispatch (for #3052):

```bash
lgtm-ai gh workflow run release-auto-tag.yml --repo lgtm-hq/py-lintro \
  --ref main -f version=0.175.1
```

The override tags the dispatched main snapshot and starts the normal tag publication
flow. It does not rewrite the release commit. Existing tag collision checks still apply.
Leave `version` empty for normal commit-title detection; pushes to main also keep that
default behavior.

### Security & Pinning

- Third-party actions are pinned to commit SHAs for reproducibility and supply-chain
  safety.
- Official GitHub actions can also be pinned; we’ve pinned most for consistency.
- `pypa/gh-action-pypi-publish` remains on `release/v1` by policy (Trusted Publishing
  updates). If desired, pinning to a SHA is possible.

## Example Workflows

### Basic Quality Check

```yaml
name: Code Quality

on:
  pull_request:
  push:
    branches: [main]

jobs:
  quality:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - name: Set up Python
        uses: actions/setup-python@v4
        with:
          python-version: '3.13'

      - name: Install UV
        run: pip install uv

      - name: Install dependencies
        run: uv sync

      - name: Run Lintro
        run: |
          # Run core tools, then post-checks (Black) per pyproject config
          uv run lintro check --output-format grid --output lintro-results.txt
          cat lintro-results.txt

      - name: Upload results
        uses: actions/upload-artifact@v3
        if: always()
        with:
          name: lintro-results
          path: lintro-results.txt
```

### Auto-fix Pull Request

```yaml
name: Auto-fix Code Issues

on:
  pull_request:
    types: [opened, synchronize]

jobs:
  autofix:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          token: ${{ secrets.GITHUB_TOKEN }}

      - name: Set up Python
        uses: actions/setup-python@v4
        with:
          python-version: '3.13'

      - name: Install UV and dependencies
        run: |
          pip install uv
          uv sync

      - name: Run Lintro auto-fix
        run: uv run lintro format --output-format grid

      - name: Check for changes
        id: verify-changed-files
        run: |
          if [ -n "$(git status --porcelain)" ]; then
            echo "changed=true" >> $GITHUB_OUTPUT
          else
            echo "changed=false" >> $GITHUB_OUTPUT
          fi

      - name: Commit changes
        if: steps.verify-changed-files.outputs.changed == 'true'
        run: |
          git config --local user.email "action@github.com"
          git config --local user.name "GitHub Action"
          git add .
          git commit -m "style: auto-fix code issues with Lintro"
          git push
```

### Quality Gate

```yaml
name: Quality Gate

on:
  pull_request:

jobs:
  quality-gate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - name: Set up Python
        uses: actions/setup-python@v4
        with:
          python-version: '3.13'

      - name: Install UV and dependencies
        run: |
          pip install uv
          uv sync

      - name: Run quality checks
        run: |
          # Try to auto-fix first
          uv run lintro format --output-format grid

          # Then check for remaining issues
          uv run lintro check --output-format grid --output quality-report.txt

          # Fail if critical issues remain
          if grep -q "error" quality-report.txt; then
            echo "❌ Critical quality issues found"
            cat quality-report.txt
            exit 1
          else
            echo "✅ Quality gate passed"
          fi
```

## Badge Integration

### Coverage Badge

Add to your README.md:

```markdown
![Coverage](https://lgtm-hq.github.io/py-lintro/badges/coverage.svg)
```

### Quality Badge

```markdown
![Code Quality](https://github.com/lgtm-hq/py-lintro/workflows/CI%20-%20Quality/badge.svg)
```

### Custom Lintro Badge

```markdown
![Lintro](https://img.shields.io/badge/code%20quality-lintro-blue)
```

### OpenSSF Scorecard Badge

Add to your README.md:

```markdown
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/lgtm-hq/py-lintro/badge)](https://scorecard.dev/viewer/?uri=github.com/lgtm-hq/py-lintro)
```

Reference installation docs:
`https://github.com/ossf/scorecard?tab=readme-ov-file#installation`.

## Advanced Configuration

### Tool-Specific Workflows

```yaml
# Python-only quality check
- name: Python Quality
  run: uv run lintro check src/ tests/ --tools ruff,pydoclint --output-format grid

# Frontend-only quality check
- name: Frontend Quality
  run: uv run lintro check assets/ --tools prettier --output-format grid

# Infrastructure quality check
- name: Infrastructure Quality
  run: uv run lintro check --tools hadolint --output-format grid -- Dockerfile*
```

### Matrix Builds

```yaml
strategy:
  matrix:
    python-version: ['3.11', '3.12', '3.13']
    tool: ['ruff', 'pydoclint', 'oxfmt']
```

### Conditional Execution

```yaml
- name: Run Lintro on changed files
  run: |
    # Get changed files
    git diff --name-only --diff-filter=ACMR -z HEAD^ HEAD > "$RUNNER_TEMP/changed-files"

    # Run Lintro only on changed files
    if [ -s "$RUNNER_TEMP/changed-files" ]; then
      xargs -0 uv run lintro check --output-format grid -- < "$RUNNER_TEMP/changed-files"
    else
      echo "No files changed"
    fi
```

## Troubleshooting

### Common Issues

**1. Workflow not triggering:**

- Check workflow file syntax
- Ensure proper indentation (YAML)
- Verify trigger conditions

**2. Permission denied:**

```yaml
- uses: actions/checkout@v4
  with:
    token: ${{ secrets.GITHUB_TOKEN }}
```

**3. Dependencies not installed:**

```yaml
- name: Install dependencies
  run: |
    pip install uv
    uv sync --dev
```

**4. Tool not found:**

```yaml
- name: Install system dependencies
  run: |
    sudo apt-get update
    sudo apt-get install -y hadolint
```

### Debug Workflow

```yaml
- name: Debug Lintro
  run: |
    echo "=== Environment ==="
    python --version
    uv --version

    echo "=== Available tools ==="
    uv run lintro list-tools

    echo "=== File structure ==="
    find . -name "*.py" | head -10

    echo "=== Running Lintro ==="
    uv run lintro check --output-format grid || true
```

## Integration Benefits

Using Lintro in GitHub Actions provides:

1. **Early Issue Detection** - Catch problems before they reach production
2. **Consistent Quality** - Enforce coding standards across all contributors
3. **Automated Fixes** - Reduce manual work with auto-fixing
4. **Comprehensive Reporting** - Multi-tool analysis in one place
5. **Quality Gates** - Block problematic code from merging
6. **Coverage Tracking** - Monitor test coverage over time

## Best Practices

1. **Run Lintro early** in your CI pipeline (before tests)
2. **Use auto-fix first**, then check for remaining issues
3. **Separate workflows** for different file types when needed
4. **Cache dependencies** to speed up workflows
5. **Use artifacts** to preserve reports
6. **Set up quality gates** to maintain code standards
7. **Monitor coverage trends** over time

This integration transforms your repository into a high-quality, maintainable codebase
with automated quality assurance! 🚀

## Review history and failure notices

Inside GitHub Actions, prior review state comes only from the workflow artifacts. State
found in a PR comment is ignored there, because anyone who can comment could have
written it. When the artifacts are missing or expired, the next round starts a fresh
history. A local `--post` run without a ledger entry still reads state left in the
sticky comment by an older lintro.

When finished prior review state is recoverable, a failed attempt re-renders the
findings board with a failure banner and removes any separate failure notice. When state
is unavailable, lintro leaves an existing board byte-for-byte unchanged and upserts a
separate **latest review attempt did not complete** notice. That notice uses its own
marker, gives the cause and head commit when known, and says the sticky findings board
was not updated. Repeated failures attempt to update the existing notice, even when the
board is at GitHub's comment size limit. A refused edit leaves it in place without a
replacement. When duplicate notices are found, lintro keeps one and attempts to delete
the rest.

An older failure banner can remain inside the untouched board after a recoverable
failure followed by an unrecoverable one. The separate notice names the latest attempt
and its head commit when known; lintro cannot safely remove the older banner without
recovering state. A successful sticky write removes all listed notices even when inline
comments fail. Recoverable error and skip re-renders remove notices only after the
sticky write succeeds. A nothing-to-review skip without recoverable state also attempts
notice cleanup. Cleanup failures are logged and never fail the run; a skip with no
recoverable state writes nothing else.

If the sticky is confirmed absent, lintro posts the error-only sticky. An existing
error-only page is replaced only when its complete layout is recognized. If listing
comments fails, lintro writes nothing to the PR and logs a warning; the terminal or JSON
error report and exit 2 still disclose the failure. Context failures do not name the AI
provider as their cause.

A PR review detected from the CI environment rejects `--base` and `--uncommitted`, just
like an explicit `--pr`; these usage errors post nothing.

## Pull request diff size fallback

When GitHub refuses a diff for size, review can reconstruct it from verified local
commits. See
[Pull request diff size fallback](ai-features.md#pull-request-diff-size-fallback) for
requirements, shallow-checkout handling, metadata, and remedies.

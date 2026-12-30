# AI-Powered Features

Lintro includes optional AI-powered features that provide actionable insights and
interactive fix suggestions on top of standard linting results.

> **Requirements:** Optional provider dependencies plus a credential for the selected
> transport. API keys and CLI sessions have different billing and authentication rules;
> see [AI review transports](ai-review-transports.md).
>
> ```bash
> uv pip install 'lintro[ai]'
> # Cursor SDK transport additionally needs: uv pip install 'lintro[cursor]'
> # Set the API-key variable your chosen provider declares — see "Providers".
> export ANTHROPIC_API_KEY=sk-ant-...   # anthropic
> export CURSOR_API_KEY=...            # cursor
> export OPENAI_API_KEY=sk-...         # openai
> ```

## Quick Start

```bash
# Enable AI in your config
# .lintro-config.yaml
# ai:
#   enabled: true
#   lint: true
#   provider: anthropic | cursor | openai   # required, no default
#   transport: api | cli                    # set explicitly; omitted transport falls back by provider

# With ai.enabled and ai.lint enabled, request an AI summary after deterministic checks
lintro check

# Add interactive fix suggestions
lintro check --fix

# Auto-fix with AI post-fix summary
lintro format
```

## Features Overview

### AI Summary (opt-in with `check` / `chk`)

With `ai.enabled` and `ai.lint` enabled and a configured provider/transport, the check
pipeline can request an AI summary that provides:

- **Overview** — high-level assessment of code quality
- **Key patterns** — systemic issues, not individual occurrences
- **Priority actions** — ordered by impact (fixes that resolve the most issues first)
- **Estimated effort** — rough time estimate to address all issues

The summary is one logical provider request; retries, failures and optional fix requests
can change the number of calls. Provider availability, credentials and budgets still
apply. The CLI transport is also supported.

```text
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
AI SUMMARY — actionable insights
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

  Code quality is generally good but 12 type annotation issues
  in src/utils/ suggest a systematic gap in utility functions.

  Key Patterns:
  • Missing type annotations in 8 utility functions in src/utils/
  • Unused imports in 4 test files (likely copy-paste artifacts)

  Priority Actions:
  1. Add return type annotations to src/utils/ (resolves 8 issues)
  2. Remove unused imports in test files (resolves 4 issues)

  Estimated effort: 20-30 minutes of focused cleanup
```

### Interactive Fix Suggestions (`--fix`)

The `--fix` flag generates AI-powered code diffs and presents them for interactive
review:

```bash
lintro check --fix
```

For each group of issues, you're prompted:

```text
[y]accept group / [a]accept group + remaining / [r]reject / [d]iffs / [s]kip / [v]validate-after-group / [q]quit
```

- **Accept group** — applies only the current group
- **Accept group + remaining** — applies current group, then auto-accepts the rest
- **Reject** — skips this group
- **Diffs** — shows the unified diff before deciding
- **Skip** — moves to the next group
- **Validate-after-group** — toggles immediate tool validation after each accepted group
  (does not accept/apply fixes by itself)
- **Quit** — stops the review

Each group now includes:

- **Risk label** — `safe-style` vs `behavioral-risk` (classified by the AI model)
- **Patch stats** — files touched, `+/-` lines, and hunk count

Risk classification is AI-driven: the model self-reports whether each fix is purely
cosmetic (`safe-style`) or affects behavior (`behavioral-risk`). Unknown or empty
classifications default to `behavioral-risk` for safety.

For safe-style groups, pressing `Enter` defaults to accepting the group.

When Lintro rechecks a fix, it reads each finding relative to the directory where the
tool ran. In a nested project, a finding in `pkg/src/notes.md` therefore stays with that
file even if the tool reports `src/notes.md` from inside `pkg`. If the tool skips the
file or rule, the fix stays unverified.

After the review session, a post-fix AI summary contextualizes what was fixed and what
remains.

### Fix Response Validation

Fix confidence labels ignore case and surrounding whitespace. Omitted, null, or
non-string confidence defaults to `medium`; an explicitly blank string (including
whitespace only) or an unknown label becomes `low`. Unknown risk labels remain
unclassified and follow the conservative behavior described above.

Both `original_code` and `suggested_code` must be strings. Empty strings and identical
snippets are valid responses that yield no suggestion. Missing or non-string snippets
are malformed. Batch rule identifiers (`code`) retain legacy scalar-to-string
conversion, including numeric codes; omitted or null identifiers default to an empty
string. Mappings and lists are rejected instead of being stringified. Non-finite batch
line numbers are also malformed.

One malformed entry rejects the whole batch, including any valid entries before or after
it. Generation then retries every issue individually, keeping no suggestions from the
rejected batch. An empty batch or a batch whose usable suggestion count differs from the
issue count also triggers this fallback; valid empty or no-op patches do not produce
parse-failure diagnostics. Malformed generation and refinement replies produce concise
debug diagnostics without a generic traceback.

### Git Checkpoints & Rollback

Before an AI fix batch mutates files, lintro captures a snapshot under
`refs/lintro/checkpoints/<run-id>` using git plumbing on a temporary index
(`GIT_INDEX_FILE`). This does **not** touch your index, stash, or `HEAD`.

- **Rollback** restores only the files lintro targeted from that checkpoint tree. Every
  blob is read before anything is written, each file is replaced atomically and keeps
  its mode, and paths that were not part of the snapshot are never touched.
- **Diff** against the checkpoint shows how the targeted files differ from their
  pre-batch state. When a run changed anything, lintro prints the ref so you can run
  `git diff <ref>` or `git restore --source=<ref> --worktree -- <path>` after it exits.
  `restore --worktree` is deliberate: `git checkout <ref> -- <path>` would also rewrite
  your index. This is a diff of the _files_, not an audit trail of lintro alone — an
  edit you made to a targeted file after capture appears in it too.
- **Interactive reject** restores rejected files from the checkpoint tree, not from
  in-memory copies. Files an earlier accepted group already changed are left alone, so
  rejecting one group never discards fixes you just accepted.
- **Retention** keeps the last N checkpoint refs (default 10), pruning older ones via
  `git update-ref -d` before allocating the temporary index. This best-effort pruning
  attempts to reserve a slot for the new ref, leaving at most `max(N - 1, 0)` older
  refs. If pruning succeeds but index allocation fails, those refs stay pruned and no
  new ref is created; for `N=0` or `N=1`, none remain. A successful capture with `0`
  keeps only the current run's checkpoint.
- **Fallback:** outside a git work tree (or in a bare repo), lintro falls back to
  file-content snapshots / the legacy reverse patch under `.lintro-cache/ai`. AI fix
  preparation also uses this fallback when checkpoint capture returns no checkpoint or
  raises `CheckpointError` or `OSError`, including index allocation failure. It does not
  restore pruned refs. If reading the fallback snapshot fails, preparation aborts before
  the batch mutates files or writes its reverse patch.

Optional: set `ai.checkpoint_fmt: true` to capture the same style of checkpoint before
`lintro format` mutates files. This one is git-only — an in-process snapshot would not
outlive the run, so nothing is captured outside a git work tree.

> **Semantics:** Rolling back a lintro target overwrites that file with the pre-batch
> snapshot — including any edits you made to that same file between capture and
> rollback. Non-target files and your staged/unstaged index state are left alone.

### AI Fixes in `format`

When running `lintro format`, tools auto-fix what they can. For remaining unfixable
issues, the AI generates fix suggestions and presents them interactively (same UX as
`--fix` in `check`). After the session, a post-fix summary wraps up what was
accomplished.

### Advisory AI finders (`idiom-review`)

Unlike the AI summary and `--fix` flows (where AI _explains_ or _fixes_ issues that
linters found), an **AI finder** uses AI to _find_ issues that syntax-matching linters
structurally cannot. `idiom-review` is the first one. It has no external binary — it
runs through the existing AI provider abstraction, respecting the same retry, fallback,
and cost-budget controls.

> **Migration (#1308).** AI finders used to run under `lintro chk`. They now run under
> `lintro review` only. Every tool declares an execution class — `deterministic` (all
> classic linters) or `advisory` (AI finders) — and `chk` runs deterministic tools
> exclusively. Running `lintro chk --tools idiom-review` is now an error that points at
> the review verb.
>
> ```bash
> # before
> lintro chk --tools idiom-review
>
> # now (both forms still require the tool's own `enabled` opt-in, from
> # `tools.idiom-review` config or `--tool-options`)
> lintro review --advisory-only --advisory-tools idiom-review
> ```
>
> Why: advisory findings are opinions produced by a nondeterministic model. Letting them
> share `chk` meant two identical runs could disagree, its reported issue counts could
> move on model mood rather than on regressions, and every contributor paid API latency
> and dollars on a command meant to be reflexive and offline. Your `tools.idiom-review`
> config section is unchanged — only the invoking verb moved.

Advisory tools under `lintro review`:

| Flag                       | Meaning                                                              |
| -------------------------- | -------------------------------------------------------------------- |
| _(default)_                | Advisory tools run alongside the diff review, over the changed files |
| `--advisory-tools <names>` | Comma-separated advisory tools, `all` (default), or `none`           |
| `--advisory-only`          | Skip the diff review; scan `--path` values (default `.`)             |
| `--fail-on-findings`       | Exit 1 when advisory tools report findings (default: exit 0)         |
| `--tool-options`           | `tool:option=value` overrides, as in `chk`                           |

Advisory findings never affect the exit code unless `--fail-on-findings` is passed, and
they never contribute to the `chk` issue counts. One exception: a round short-circuited
by the [convergence stop rule](#review-convergence-deterministic-re-review-stop) returns
before the advisory tools run at all, so `--fail-on-findings` is inert on that
invocation. With `--output json`, they appear under an additive `advisory` key so
existing consumers of the review JSON keep working. Each entry carries three
completeness fields:

| Field               | Meaning                                                                                                                                                                     |
| ------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `incomplete`        | The verdict: the tool failed, timed out, was refused, printed output that could not be fully parsed, or left its result unmeasured. This is what fails `--advisory-only`.   |
| `execution_failed`  | The tool's own flag that a run failed to execute (a refused command, an npx integrity refusal, a crash).                                                                    |
| `findings_complete` | The tool's own certification that every invocation finished. Older plugins never set it, so `false` on its own does not mean incomplete; read `incomplete` for the verdict. |

An advisory tool that did not complete is an error rather than a result, even when it
reported findings from the invocations that did run. The output still shows its
findings, with a `did not run / incomplete: <reason>` line under the tool's header
naming the cause: the refusal text, `timed out`,
`N part(s) of <tool>'s output could not be parsed`, `remaining issues unknown (<why>)`,
or `failed with no findings`. `--advisory-only` then exits 2. An unavailable tool is a
skip, not a failure: it is listed as `unavailable: <reason>` and does not change the
exit code.

**Behaviour change (#3497).** `--advisory-only` used to exit 0 when an unfinished tool
also reported findings, and a tool whose output could not be fully parsed passed. Both
now exit 2. A tool failure other than a missing AI provider no longer replaces the
output with an error report: the normal advisory output (or the `advisory` JSON
document) is printed first, then the run exits 2. A missing provider still exits 2 with
the review-error report.

`idiom-review` offers two modes:

- **per-file** (Mode 1) — flags _idiomatic misses_: code that is correct but verbose,
  e.g. `found = False; for x in items: ...` instead of `any(cond for x in items)`.
- **duplication** (Mode 2) — flags the same utility logic reimplemented across files,
  invisible to any per-file linter, with a suggested extraction point.

The tool ships **disabled by default** and is a no-op until you opt in. Findings are
cached by a content hash under `.lintro-cache/idiom`, so unchanged files cost nothing on
repeat runs. When no AI provider is available (missing SDK, key, or credits), the tool
degrades gracefully to a skipped result rather than failing the run.

```yaml
# .lintro-config.yaml
ai:
  enabled: true
  provider: anthropic # or cursor / openai — required, no default
  transport: api # or cli; omitted: api for Anthropic/OpenAI, cli for Cursor
```

```toml
# pyproject.toml — persisted options for this tool
[tool.lintro.idiom-review]
enabled = true # opt-in gate (default: false)
mode = "per-file" # per-file | duplication | both
min_confidence = "medium" # drop findings below this confidence
max_files = 25 # cap files reviewed per run (cost bound)
```

In 0.180.34 a `tools.idiom-review.options` mapping in `.lintro-config.yaml` is reported
by `lintro config validate` as an unknown option and never reaches the tool, so the
opt-in gate stays closed. Persist these options in the `pyproject.toml` table above.

Or enable it ad hoc from the CLI:

```bash
lintro review --advisory-only --tool-options idiom-review:enabled=true
```

### Custom Review Agents (`.lintro/review-agents/*.md`)

`lintro review` ships a built-in checklist corpus, but house rules ("no raw SQL outside
the repository layer", "every Effect service follows X") are prose, not YAML. Write them
as markdown files under `.lintro/review-agents/` — YAML front matter carries the
machine-readable scope and policy, and the body carries the review instruction.

```markdown
---
name: no-raw-sql
description: SQL must go through the repository layer
include:
  - 'src/**/*.py'
exclude:
  - 'src/repositories/**'
severity: high
strictness: focused
model: default
enabled: true
---

Review the changed code for raw SQL strings executed outside the repository layer. Flag
any direct `cursor.execute` / `connection.execute` call with a string literal, and point
at the repository method that should be used instead.
```

**Front-matter fields:**

| Field         | Type      | Default    | Description                                                      |
| ------------- | --------- | ---------- | ---------------------------------------------------------------- |
| `name`        | string    | _required_ | Unique agent id; becomes the `source` attribution on findings    |
| `include`     | list[str] | _required_ | Globs selecting the changed files the agent reviews              |
| `description` | string    | `""`       | One-line summary shown by `--list-agents`                        |
| `exclude`     | list[str] | `[]`       | Globs removing files from the `include` set                      |
| `severity`    | string    | `P2`       | `P1`/`P2`/`P3` or `high`/`medium`/`low`; applied to all findings |
| `strictness`  | string    | `balanced` | `focused` · `balanced` · `thorough`                              |
| `model`       | string    | `default`  | Optional per-agent model override                                |
| `enabled`     | bool      | `true`     | Set `false` to keep the file but stop running it                 |

**Behavior:**

- Agents are **enabled by default**. Control them with `review.custom_agents` in
  `.lintro-config.yaml`: `true` (run alongside the built-in checklist), `false` (skip
  discovery entirely), or `only` (run agents _instead of_ the built-in checklist).
- An agent runs only when at least one changed file matches its `include` globs after
  `exclude` is applied. Agents that match nothing — and agents with `enabled: false` —
  are reported as skipped and cost nothing.
- Findings merge into the normal terminal, JSON, and PR-comment output, attributed with
  `source: <agent-name>`. The agent's declared `severity` is the severity its findings
  carry, so a `severity: high` agent produces P1 findings that fail the exit gate.
- Each scoped agent is one extra provider call and counts against `ai.max_cost_usd`
  exactly like a built-in checklist chunk.
- An unusable response counts toward `custom_agents_skipped` and earns no file coverage.
  This includes invalid JSON, a non-object payload, a missing or non-list `findings`
  field, or any non-object entry in that list. A mixed list rejects the entire agent
  pass, even when other entries are valid findings. The call still consumes budget.
  `{"findings": []}` remains a completed pass.
- Provider or transport failures raised as `AIError` during an agent call also count
  toward `custom_agents_skipped` and earn no file coverage. Cost-budget exhaustion
  instead stops the run so the caller can finalize a partial review.
- A file with invalid front matter is reported with the offending field and skipped —
  never fatal, and the rest of the review still runs.

**Safety:** agent bodies are maintainer-authored workspace content, so they are treated
as untrusted data. A body never becomes the system prompt; it is redacted for secrets,
sanitized, and embedded in the user prompt inside a per-call unique boundary marker with
explicit instructions that nothing inside it can change the model's role or output
contract.

List what would run without spending anything:

```bash
lintro review --list-agents
```

```yaml
# .lintro-config.yaml
review:
  custom_agents: true # true | false | only
```

### Addressed lifecycle on inline threads

When `lintro review --post` runs again on a PR, every finding the new round no longer
reproduces is stamped on its own inline comment rather than only in the sticky summary:

- **Addressed** — the comment gets a `✔ Addressed in <sha> · round N` banner, its
  copy-paste agent prompt is retitled `(historical)`, and the thread is resolved when
  `review.auto_resolve` is true — which it is by default; set it to `false` to opt out
  and resolve the thread by hand.
- **Partially addressed** — a finding reported at several locations resolves only when
  the whole pattern is gone. Progress shows as `✔ 14/20 addressed in <sha> · round N`
  and the thread stays open.
- **Regressed** — a finding that comes back is re-raised on a _fresh_ thread carrying
  `regression · first raised round X, fixed round Y` plus a link to the original. The
  old thread is stamped `↩ Regressed in <sha>` and is never reopened.

Thread resolution is the only configurable half; the banner is always written.

```yaml
# .lintro-config.yaml
review:
  auto_resolve: true # default; set false to resolve threads by hand
```

### Confidence gate on inline posting

Every finding carries a model-reported `confidence` (`high`, `medium`, `low`) and a
`kind` (`finding` or `question`). `lintro review --post` opens an inline thread only for
findings that clear the posting policy; the rest become _notes_:

- **Inline** — `confidence` at or above `ai.review_inline_min_confidence` (default
  `medium`), and `kind: finding` unless `ai.review_post_questions_inline` is `true`, in
  which case questions that clear the same floor open threads too. These open threads,
  count in the review body's header, feed the derived verdict, and are tracked across
  rounds. A P1 `kind: finding` entry is always inline, whatever its confidence: a note
  opens no record, so a P1 routed there would drop out of the verdict while the claim
  still stood.
- **Notes** — everything else: `low` confidence P2 and P3 findings, P3 findings whose
  `category` is listed in `ai.review_note_categories` (default `[code-smell]`, whatever
  their confidence), and questions unless `ai.review_post_questions_inline` is `true`.
  Notes render in the sticky comment under a collapsed **💬 Notes and questions (N)**
  block, each linked to its `file:line` at the reviewed commit. They open no thread, are
  excluded from the verdict, the severity tiles, the open-findings table and the fix
  prompts, and open no record of their own. Notes are round-scoped, like the summary and
  the reasoning block: nothing persists them, so a sticky comment re-rendered from state
  alone — a converged skip, an error surface — shows no notes block. The comment posted
  by the round that routed them still carries it.

A note never resolves an existing thread. When a finding posted inline in an earlier
round comes back as a note, its record is carried forward open — the model still asserts
it, only below the floor, or as a question the policy does not post — so the thread
stays, the round does not count it as fixed, and the notes entry is tagged with the
reason: _(below the inline confidence floor this round)_ for a finding, _(questions are
not posted inline)_ for a question. Notes are paired to prior records one at a time, so
a sibling at another line that stopped being reported still resolves. The record
resolves only once the finding stops being reported at all, and a finding whose
confidence recovers matches the record it already had rather than reappearing as new.

Nothing is dropped. JSON and MCP output keep every finding and add two fields per
finding. `posted_inline` (`true` / `false`) is **eligibility**: whether the policy would
open a thread for the finding or route it to the notes. It keeps its old name for
compatibility and is set before anything is posted, so it stays `true` when the inline
POST is refused or never made. `inline_delivered` is **delivery**, set from what posting
actually did: `true` when the finding's inline comment reached the pull request, `false`
when posting ran and no inline comment was confirmed (not eligible, not on a diff line,
or the inline POST was refused), and `null` when posting was not attempted (no `--post`,
no GitHub context, a SIGTERM partial, or the MCP tool, which never posts). With `--post`
the JSON is written after posting so it can carry the outcome. A SIGTERM that lands
during posting stops the post, still writes the JSON, and exits 143; posting was already
attempted, so findings report `false` there, not `null`, unless their inline review was
already confirmed. The terminal verdict, the JSON `readiness_verdict`, and the exit code
are derived from tracked records rather than from what posted inline: a P3 opens a
record and moves the verdict to `nits only` even though it renders in the sticky, while
a finding routed to notes opens no record and never moves it.

A P1 is never one of those notes. A P1 `kind: finding` entry opens a record and reads
`blocked` at any confidence, including when its inline comment could not be anchored or
was refused. An open P1 record from an earlier round blocks the same way when the
current round did not report it again — carried on an unread file, or held as
`⏸ not re-verified` — so the sticky heading, the JSON `readiness_verdict` and the exit
code agree, and none of them reads `ready` above an open P1. The record stops blocking
once it resolves: the anchor changed and the finding is gone, or the moved-finding check
answered "fixed". A P1 the verification pass refutes in the round that reported it is
dropped before any record opens. A P1 `kind: question` entry is still a question and
never blocks.

The same holds for category routing: a P3 in a routed category (default `code-smell`)
opens no record and does not move the verdict, so a PR whose only nits are `code-smell`
reads `ready`, not `nits only`. That applies to findings first seen after the category
was routed. A `code-smell` P3 recorded by an earlier round, before the upgrade or before
the category was added to the list, is an existing record: its note re-asserts it, so
the record is carried open, keeps its row and the `nits only` verdict, and resolves when
the smell is fixed or the model stops reporting it, exactly as it did before.

```yaml
# .lintro-config.yaml
ai:
  review_inline_min_confidence: medium # low | medium | high
  review_post_questions_inline: false # true opens a thread per question
  review_note_categories: [code-smell] # categories that are always notes
```

Set `review_inline_min_confidence: low` to restore posting every `kind: finding` entry
inline; P1 findings are posted inline at every setting. Questions stay in the notes
block regardless of the floor — set `review_post_questions_inline: true` to open threads
for them too. The keys are independent; making every entry eligible for a thread again
takes all three (an empty `review_note_categories`), and even then P3 findings stay in
the sticky comment under the
[posting tiers](#posting-tiers-p1p2-inline-p3-in-the-sticky).

`review_note_categories` routes a category's P3 findings to the notes block; a P1 or P2
in a routed category still goes through the confidence floor and opens a thread, so the
routing can shorten the nit list but never hide a blocking finding. It defaults to
`code-smell` because, on the review corpus (32 labelled bugs across 26 pull requests,
two models), only 2 of the 35 distinct `code-smell` findings described a defect, both P3
nits, and none sat on a labelled bug; routing keeps them readable in the notes block
without a thread each. Values are review categories (`logic-bug`, `silent-failure`,
`integration`, `test-gap`, `contract-drift`, `security`, `breaking-change`,
`code-smell`, `architecture`), compared after the same normalization the parser applies
to a model's label; a label that is not a category is a configuration error. An empty
list routes by confidence alone.

### Posting tiers: P1/P2 inline, P3 in the sticky

On top of the confidence gate, findings are tiered by severity for posting. Only **P1
and P2** findings that clear the policy open inline threads. **P3** findings never open
a thread: they are listed in the sticky comment under a collapsed **🟡 N P3 nits (not
posted inline)** block directly below the round's Δ table, each row carrying the title,
a compressed description, the fix when there is one, and the location, so the sticky is
a complete surface for a nit. The tier is rendering only: a P3 is still a tracked
record, still counts toward the derived verdict (`nits only`), still appears in the fix
prompts, and still shows as **✔ fixed** in the Δ table when a later round stops
reporting it. The review body's _N findings posted_ header counts threads, so it
excludes P3s as it excludes notes. There is no setting for the boundary; it is the
constant `INLINE_SEVERITIES` in `lintro/ai/review/posting_tiers.py`.

### When inline comments cannot be posted

A finding always has a surface. When GitHub refuses the inline review batch — or a
finding anchors to a line that is not in the PR's diff — the affected findings are
folded into the sticky comment in full, and the sticky says which of the two happened:

- `GitHub rate limit (HTTP <status>)` — the token was throttled: any HTTP 429, or a 403
  whose message names a rate limit (primary API quota or the secondary content-creation
  limit); the next round retries posting the comments and may be throttled again.
- `some findings map to no line in this PR's diff (HTTP 422)` — GitHub rejected a
  comment's anchor (a 422 whose errors name `line` or `position`). The same phrase
  without an `HTTP` suffix marks findings lintro itself could not map to a diff line
  before posting; no request was rejected in that case.
- `this token is not permitted to post reviews on this PR (HTTP 403)` — a 401 or 403
  whose message names no rate limit; the status shown is the one GitHub returned.
- `the inline review comments could not be posted` — anything else, including a request
  that never reached GitHub.

The cause is classified from the status and message GitHub actually returned, so a
throttled round is never reported as a diff-mapping problem. When GitHub rejects the
inline POST, the CI job summary reads the same classification and says the findings
reached the sticky comment only, instead of claiming they were posted inline. Exit codes
are unaffected: the review still ran.

### Suggested-patch validation

A GitHub `suggestion` block is a one-click commit, so every one is checked against the
real file at HEAD before any surface renders it — the terminal panels, the JSON payload,
and `--post` alike. The file is read at the head revision (locally, or through `gh` in
`--pr` mode); this read uses git objects, never a checkout, and runs nothing.

- **Exact match** — the suggestion is posted as-is.
- **Drifted but unique** — the change's `before` block occurs exactly once elsewhere in
  the file, so the hunk and the comment anchor are re-anchored to it.
- **Too wide** — the `before` block occurs exactly once, at the named start line, but
  covers fewer lines than the named range. The range is narrowed to the block, so the
  suggestion never replaces lines past it.
- **Anything else** — the one-click patch is withheld. The finding keeps its prose and
  its described `fix`, and is tagged with why: `stale_anchor` (the block is not there),
  `ambiguous_anchor` (it is there more than once), or `file_missing` (the file is
  unreadable at HEAD).

A change that carries no `before` block has nothing to compare against, so it gets a
weaker check: its line range must exist in the file at HEAD, and it is never
re-anchored.

Drops are never silent. Terminal output marks each affected finding and prints a run
total, `--output json` carries `suggestions_dropped` plus a
`suggestions_dropped_by_reason` tally alongside a per-finding `suggestion_dropped` tag,
and the sticky comment states the count and reasons.

### Linter facts in the review prompt

The review protocol puts facts before opinion: the model is given the deterministic
linter results for the changed files before it reads the diff. Two flags feed them.
`--with-lint` runs the check tools in-process on the working tree, which is right when
the tree _is_ the revision under review (a local branch or `--uncommitted`).
`--lint-report PATH` reads a saved lintro JSON report instead
(`lintro chk --output-format json`, or the `.lintro/artifacts/json/results.json` side
channel CI emits) and is the form the dogfood review uses: the trusted `--pr` job checks
out the base branch and never executes PR code, so the untrusted `docker-ci` lint job
lints the PR head, uploads the report as the `linting-json-report` artifact, and the
review job downloads it for the exact head SHA it is reviewing. Either way the digest is
restricted to the changed files, size-capped, fenced into the prompt as untrusted data
alongside the diff, and never acted on by lintro itself. A report that is missing,
oversized, or malformed is not fatal: the review runs from the diff alone and the posted
header says `linter facts unavailable for this head`. The two flags are mutually
exclusive.

A tool that did not run or did not complete (lintro refused its command, its npx cache
failed the integrity check, it crashed or timed out, its output could not be fully
parsed, or its result is unmeasured) gets one line in the digest,
`Tool: <name> | did not run / incomplete: <reason>`, ahead of the findings, so the model
never reads its silence as a clean result. An unavailable tool gets
`Tool: <name> | unavailable: <reason>`. Findings an unfinished tool did report are kept;
it is counted apart from the tools that ran, and a skipped or unavailable tool is
counted as neither. A saved `--lint-report` carries every one of these states, so it
gives the same answer as the live run. Because the report is untrusted, nothing in it
can make a tool look finished on bad evidence: an entry with a missing or non-boolean
`success`, an unknown `status`, a `null` or mistyped flag, a `null` `issues` or an
`issues_count` that does not match its issues makes the report unusable (the header note
names the entry), and an entry whose `status` and flags disagree (a skip beside a
failure status, a clean status beside a failed verdict) is reported as incomplete with
the contradiction as its reason. A report written by a fix run (`lintro fmt`) lists each
tool's findings from before and after the fix together, so its verdict is the
`remaining` count: with nothing remaining the tool is clean, when every listed finding
remains they are all shown, and otherwise none is shown and the digest notes how many
remain, since the report does not say which (no note when none of the listed findings is
on a changed file). `remaining` is read only on a fix row: it must come with `fixed` and
`net_resolved`, fit the listed findings, and never appear in a report whose `action` is
not `fix`, or the report is rejected; and it never overrides a failure, timeout or other
incomplete evidence. Tool text in the digest has `&`, `<` and `>` escaped, and the whole
section sits inside the prompt's random boundary fence as untrusted data.

### Review coverage completeness

There is **no per-call findings cap** (lintro-ops milestone 0, decision A): a chunk
reports every finding it has, on every transport. What can still reduce a run's finding
depth is recorded and surfaced rather than left silent. Under `--transport cli`, a chunk
whose answer exhausts the provider's output-token ceiling is **split by file into two
halves** that are each reviewed once (a single-file chunk is retried once unchanged);
unless one half fails (`split_half_failed` below), every file is still reviewed, but the
model never saw that chunk in one view, so findings that need the whole chunk in view
may go unreported.

- `ReviewMetadata.coverage_degradations` holds one `CoverageDegradation` per limit
  event, each with a `reason` (`output_exhaustion_retried`, `split_half_failed` when one
  half of a split chunk failed and the files in that half were left unreviewed,
  `diff_truncated` when a single file's diff exceeded the context window and was cut
  (the file is still credited as covered at its current hash so the review converges;
  its coverage record carries a `truncated` marker, and every later round that skips the
  file as covered re-records the degradation with a `chunk_index` of `-2` until the
  file's diff changes and it is reviewed again), `turn_limit_reached` when a chunk hit
  the per-call turn limit twice and its files were left unreviewed, a failed depth pass
  (`adversarial_sweep_failed` for the depth-3 sweep), or — when the synthesis pass ran —
  `synthesis_truncated` / `synthesis_failed`) and the `chunk_index`. The synthesis
  reasons carry a placeholder `chunk_index` of `-1`. A chunk that was split and whose
  depth-3 sweep also failed contributes two entries with the same `chunk_index`.
  `findings_coverage_complete` is the derived "per-file finding depth was not limited"
  boolean: any per-file entry in `coverage_degradations` makes it false. The two
  synthesis reasons do **not** (#2702): findings coverage is per file and every file was
  reviewed at depth whether or not the whole-PR narrative pass saw all of it, so a
  truncated or failed synthesis is a narrative degradation, exposed as
  `ReviewMetadata.synthesis_degraded` and described by the synthesis note, never as a
  partial review. The persisted run record carries the same flag as
  `synthesis_degraded`, so the sticky's run history marks the round
  `ℹ️ synthesis limited`; it never keys the convergence stop rule or forces another
  round, because per-file coverage is complete and a large PR would otherwise re-review
  forever (#2704). A failed per-PR question pass (`generated_questions_failed`) is
  narrative too (#2803): every file was still reviewed against the full rubric, so it is
  shown as a note beside the synthesis and verification notes, and the CI check passes
  with a `::warning::`. The other narrative reasons are `verification_failed`,
  `delegated_diff_embedded` and `no_tree_for_agent`. `diff_budget_deferred` (files left
  unreviewed because the diff is over `ai.cli_max_diff_bytes`, described below) is a
  coverage loss, recorded once with a `chunk_index` of `-1`.
- The terminal prints a `⚠ Coverage limited` banner under the run header.
- The GitHub review body (in **📊 Run stats**) and the sticky comment both carry the
  same warning row, and the sticky's run history marks the round `⚠️ coverage limited`.
- `--output json` exposes `findings_coverage_complete`, `coverage_degradations` and
  `output_exhaustion_retried` at the payload root (and `coverage_degradations` inside
  `metadata`). The MCP `lintro_review` payload carries all three on its `run` block and
  hoists only `findings_coverage_complete` to the tool-result root, next to `coverage`.

A `lintro_review` result with no reviewable changes includes top-level
`findings_coverage_complete: false`, `outcome: "no_changes"`, `review_ran: false` and
`skipped_files` with exclusion reasons. No review ran; this is not clean coverage.

**Coverage limitation is a separate axis from `partial`.** `partial` / `stopped_reason`
mean the run _stopped early_ and planned review work was left undone (built-in chunks or
custom-agent passes, on a cost cap or an interrupt). A degraded run finished its planned
work, just not at full depth, so it is reported as its own signal with equal prominence
instead of being folded into `partial`. A run can be both. It is also distinct from
`coverage.complete` in the JSON payload, which says whether every eligible file was
covered at HEAD.

A complete run renders exactly as it always has — no banner, no warning row,
`findings_coverage_complete: true` — however many findings its chunks returned.

**Generated files and lockfiles are left out by default (#3785).** Before the diff is
measured or chunked, `lintro review` drops the changed files that are regenerated
artefacts, so their bulk never counts against `cli_max_diff_bytes`:

- dependency lockfiles (`uv.lock`, `bun.lock`, `package-lock.json`, `pnpm-lock.yaml`,
  `yarn.lock`, `Cargo.lock`, `poetry.lock`, `go.sum` and the like); manifests such as
  `pyproject.toml` and `package.json` stay in the review;
- paths the base tree's `.gitattributes` files mark `linguist-generated`, with git's
  precedence: the file nearest the path wins over the root, a later line over an earlier
  one, `/client.py` is the root file only, and `-linguist-generated` or
  `linguist-generated=false` unsets the mark. Patterns are matched as git matches them:
  POSIX classes such as `[[:alpha:]]` work, `*` and `?` stop at a slash, and `gen/**` is
  everything under `gen/`, never a file named `gen`;
- files whose first five lines carry a generated-file marker in a comment:
  `<!-- BEGIN GENERATED`, `Code generated by`, `@generated`, `DO NOT EDIT` or
  `This file is automatically generated`. Prose about the markers, a quoted mention or a
  string literal is not a marker.

Each one is listed as skipped with the signal and its diff size, and the review body and
the terminal total them. `--include-generated`, or `ai.review_include_generated: true`,
reviews them instead.

"This file is generated" takes code out of the review, so the claim is only read from
content the change under review cannot write:

- `.gitattributes` files and the header of an existing file are read at the **base**
  commit. A pull request's own edit to a `.gitattributes`, or a marker it adds to an
  existing file, changes nothing. The index and the working tree are never read: a base
  commit that cannot be resolved yields no attribute rules, and every file is reviewed.
- An attribute rule that cannot be followed keeps its files in the review: an attributes
  file that cannot be read, a macro (`[attr]`) that sets the attribute, a quoted or
  escaped pattern, a bracket that is never closed or names an unknown class.
- A file the head adds has no base header, so its own marker is honoured only for plain
  documents (`.md`, `.markdown`, `.rst`). A new HTML page, MDX file, template or source
  file can carry a script, so its own marker is ignored and it is reviewed.
- A renamed or copied file is left out only when the signal holds for both its old and
  its new path. Renaming a workflow to `archive/uv.lock`, or moving hand-written code
  into a generated tree, stays in the review.
- Whatever the signal, a `.gitattributes` at any depth, everything under `.github/` and
  agent configuration files are always reviewed, on either side of a rename and in any
  spelling a case-insensitive filesystem would accept (`.GitHub/`).

One limit remains: a change to a file the base already marks generated is not reviewed,
so check the skipped list when a generated file is edited by hand.

A change made only of generated files reviews nothing. The run says so, lists each file
with its reason (on `--post`, in the sticky comment too) and resolves no earlier
finding. If an earlier round, for example one run with `--include-generated`, left an
open P1, the JSON envelope carries `open_p1` and the command exits 1, as a converged
skip does. A first `--post` round has no sticky comment yet, so it posts a short notice
that lists the files and reasons; the first round that reviews something rewrites that
notice into the board.

**A diff over `cli_max_diff_bytes` is reviewed in part (#3785).** On the CLI transport,
a hand-authored diff still over the ceiling no longer refuses the whole review. Files
are taken in priority order (security and CI workflow files, then source, then
configuration and manifests, then tests, then documentation and fixtures; smallest first
within a priority) until the ceiling is reached, and the rest are deferred. The deferral
is never silent:

- each deferred file is listed as skipped with its category and diff size;
- the run records a `diff_budget_deferred` degradation carrying the ceiling (`limit`)
  and the reviewed, deferred and generated byte counts per category (`detail`), so the
  coverage-limited warning names the gap and says to raise `ai.cli_max_diff_bytes` or
  narrow with `ai.exclude_paths`;
- the deferred files stay review-eligible, deleted files included, so
  `coverage.complete` is false and the verdict is **Incomplete**, never Ready;
- the command exits 1 even without a finding. A rerun does not resume the deferred
  files: it fits the same diff to the same ceiling and defers them again. The sticky
  comment, the terminal and the CI check all give the same way out: raise
  `ai.cli_max_diff_bytes` or narrow with `ai.exclude_paths`;
- a round that also stopped early (the cost cap, the PR budget) keeps its stop reason,
  and the sticky comment and the CI check then say both things. After a cost-cap stop
  the next round resumes only the files within the ceiling. After a PR-budget stop no
  round resumes until `ai.review_pr_budget_usd` is raised, because that budget counts
  every round of the pull request. Either way the deferred files still need the ceiling
  raised or the diff narrowed.

The ceiling counts bytes as the agent CLI receives them. A diff holding a byte that is
not UTF-8 (a Latin-1 source file) is measured and sent with that byte intact, never
refused with an encoding error.

`ai.cli_strict_diff_ceiling: true` keeps the old fail-closed behaviour: a diff over the
ceiling is refused with `DIFF_TOO_LARGE`. The same error is raised when no single file
fits the ceiling. Both name the bytes per category.

### Cross-chunk contradiction guard

A chunked review shows each chunk the _other_ files at the base commit. When a source
file and its test, or a module and its importer, land in different chunks, a chunk can
report in good faith that the other side "was never updated" — and a phantom P1 like
that is enough to render the whole PR blocked.

A deterministic guard runs at finalize, next to the P1 evidence gate, and never asks the
model anything. It fires only when both halves hold for one finding:

- its own text (title, description, cause, failure scenario) carries an explicit
  unchanged claim — `is untouched`, `was never updated`, `is not in the diff`,
  `at the base revision`, and the rest of the phrase set in
  `lintro/ai/review/severity_gate.py`. Incomplete-update wording such as
  `is not updated to accept the new flag` or `was not changed to handle it` is
  deliberately not a claim: that is a real finding about a changed file; **and**
- that text names a file the PR actually changed, other than the finding's own file.
  Matching folds case, `\` to `/`, and `-` to `_`, and falls back to a path-suffix or
  basename match, so `migrate-docs-content.py` still matches
  `scripts/migrate_docs_content.py`.

Both halves must sit in the same sentence of the same field. Within that sentence,
co-occurrence is enough: the claim is not parsed for which file it predicates, so a
sentence that mixes an unchanged claim about one file with a changed file it also names
is treated as a contradiction. That is deliberate; the cost of a false positive is a
visible one-band downgrade, never a dropped finding. A bare basename such as `utils.py`
only counts when exactly one changed file has that name; a directory-qualified path must
match the changed path or be a `/`-delimited suffix of it.

On a hit the finding is tagged
`cross_chunk_contradiction: unchanged_file_claim_downgraded` (or
`unchanged_file_claim_tagged` when it was already P3, which has no lower band) and moved
down one severity band (P1 → P2, P2 → P3, P3 stays P3 and is tagged). Nothing is
dropped: the prose is kept, and a downgraded P1 can no longer drive `Blocked` on its
own. Questions are never touched.

The pairing is deliberate. A missed contradiction only leaves a finding at its reported
severity, while a false positive would quietly demote a real defect — so the guard
prefers false negatives, and an ordinary cross-file reference with no unchanged claim
never fires it.

The downgrade is visible everywhere: the terminal prints the count under the findings
header, `--output json` carries `cross_chunk_contradictions` at the payload root plus a
per-finding `cross_chunk_contradiction` tag, and the GitHub review body (in **📊 Run
stats**) and the sticky comment share one note. A run the guard did not touch renders
exactly as before on the terminal and the GitHub surfaces; the JSON keys are always
present, carrying `0` at the root and `null` per finding.

Prevention runs ahead of that downgrade. Every chunk prompt now carries the **whole**
PR's changed-file list, not just the chunk's own slice, with the chunk's files marked
`— **(this chunk)**` and a note that the unmarked files are on disk at the base commit
and must never be read as this PR's state. CI checks the base out shallow, so a chunk
that opened one of those files previously saw the pre-PR version and reported it as
never updated; with the full list in the prompt, the contradiction that the guard
downgrades mostly stops being written in the first place, for a few hundred extra tokens
per chunk.

### The synthesis pass (summary, verdict reasoning, duplicates, cross-file findings)

Every review chunk reports **findings only** and sees only its own files' diff
(lintro-ops milestone 0, decision A): the chunk answer is the `findings` list plus its
`flagged_files` re-read requests, and no chunk writes a summary, answers the checklist,
or describes files. The round's narrative comes from one extra provider call made after
the chunk findings are merged, `review.synthesis`, which sees the whole changed-file
list, a digest of every reported finding (severity, `file:line`, title), and as much of
the whole-PR diff as its token budget allows. It is asked for four things:

1. `summary` — one headline sentence on what the change does and a 3–6 bullet
   walkthrough, each bullet optionally pointing at a finding by `file:line`.
2. `verdict_reasoning` — the single issue that decides mergeability and how it fails in
   production. The verdict itself is still derived in code from the open severities.
3. `duplicates` — chunk findings that report the same root cause at different sites. The
   digest prints an id in front of every finding (`F1`, `F2`, ..., its position in the
   merged list) and a group names those ids (`keep: "F3"`, `drop: ["F7"]`); a
   `file:line` is accepted only when exactly one finding occurs there. lintro applies
   groups deterministically: a group is used only when every reference resolves and all
   its members are the same kind (a question never merges with a finding); the highest
   severity survives, then the earliest reported; the dropped sites are folded into the
   survivor's occurrences so no location disappears.
4. `findings` — inconsistencies between files reviewed in different chunks, exactly as
   the cross-chunk pass always reported them (same evidence gate, sensitivity policy,
   cross-chunk contradiction guard, dedupe and `max_findings` cap).

```yaml
review:
  synthesis:
    enabled: true # default — disable to get findings only, no summary
    max_findings: 5 # ceiling on the cross-file findings the pass may ADD (int >= 1)
```

How it behaves:

- It runs on every completed round that reviewed at least one chunk, single-chunk PRs
  included: a round without it has findings but no summary and no verdict reasoning.
- It runs only on the completed path. A round that already stopped on a cost cap, a
  timeout, or an interrupt (`partial`) skips the pass and spends no extra call, so a
  partial round carries no `synthesis` block at all.
- Its input is bounded by its own budget, `ai.review_synthesis_diff_tokens` (default
  24,000, clamped to the context-window remainder), not the per-chunk budget: the pass
  is one call over the whole PR, and at the chunk budget every multi-chunk PR was over
  it by construction (#2702, #2704). The budget covers the **whole prompt**: the
  changed-file list and the finding digest are rendered and charged first, and the diff
  takes only what they leave over. A digest too large for the budget sheds its finding
  lines, largest chunk first, before the per-chunk file lines are touched. If the whole
  PR does not fit, the files that more than one chunk referenced go in first and the
  rest follow in path order until the budget is spent. Anything cut or dropped anywhere
  in the prompt sets `truncated`.
- **Its cross-file findings pass every filter a chunk finding passes**: the P1 evidence
  gate, the run's sensitivity policy, the cross-chunk contradiction guard, deduplication
  against the (duplicate-merged) chunk findings by the state ledger's fingerprint, and
  only then the `max_findings` cap. A guarded synthesized finding keeps its
  `"origin": "synthesis"`. On a resumed run they also go through the validation tail's
  context-finding rejection, and `findings_added` is recomputed from what survived.
- **A synthesis failure is never fatal.** A provider error, a timeout, a budget stop, an
  interrupt that lands while the call is in flight, or an unreadable answer leaves the
  chunk findings intact, applies no duplicate merges, renders the surfaces without a
  summary or verdict reasoning (the TL;DR-only fallback), and marks the run's coverage
  degraded with `synthesis_failed`. A budget stop _during_ this call does not make the
  run `partial`: every chunk was already reviewed.
- On the CLI transport the envelope is constrained by a native JSON schema
  (`lintro_synthesis`), as the chunk call is by `lintro_review`.

What it adds to the surfaces:

- The `Summary` and verdict-reasoning sections of the terminal output, the GitHub review
  body and the sticky comment, and the `summary`, `pr_summary` and `verdict_reasoning`
  keys of `--output json` (null when the pass did not run or failed).
- A `synthesis` phase span in the timings block (see
  [Review phase timings](#review-phase-timings)).
- One shared note on the terminal, the GitHub review body's run-stats block, and the
  sticky's `This run` table, rendered only when the pass ran:
  `Cross-chunk synthesis added 1 cross-file finding.` (plural, empty and failed forms as
  before). When the input was cut the note adds a sentence naming how many changed files
  the pass saw of how many (whole-PR token budget) and that cross-chunk duplicate
  merging may be incomplete: that, and a cross-file finding across the unseen files, is
  what a cut input can miss (#2269); the per-file findings are complete.
- A `synthesis` block at the root of `--output json`, present only when the pass ran.
  Besides `findings_added`, `truncated`, `failed`, `duplicates_merged` and
  `narrative_missing` it records the call's `input_tokens` and `output_tokens`, the
  `output_limit_tokens` it ran under (`ai.max_tokens` on the API transport, `null` on
  the CLI transport), the `input_budget_tokens` the prompt was fitted to, the
  `prompt_tokens_estimated` it came out at, and `diff_files_included` of
  `diff_files_total` (#2702):

  ```json
  {
    "synthesis": {
      "enabled": true,
      "findings_added": 1,
      "truncated": false,
      "failed": false,
      "duplicates_merged": 2,
      "narrative_missing": false
    }
  }
  ```

  `findings_added` is what survived the cap and the dedupe, not what the model returned.
  `narrative_missing` is `true` when the pass answered but wrote no usable `summary` or
  no usable `verdict_reasoning`: the findings half still counts, the round renders the
  TL;DR-only fallback for whichever half is missing, and the flag keeps a narrative-less
  answer from reading as a fully successful pass. `duplicates_merged` is the number of
  chunk findings collapsed into another finding with the same root cause. `truncated`
  means the pass saw less than its whole prompt input. `failed` distinguishes a pass
  that could not answer from one that found nothing. The same block is on the MCP
  `lintro_review` payload root.

- `"origin": "synthesis"` on each cross-file finding the pass contributed.
- A `synthesis_truncated` or `synthesis_failed` entry in `coverage_degradations` (see
  [Review coverage completeness](#review-coverage-completeness)) when the input was cut
  or the pass did not complete.

### The verification pass (refute before you block)

A round with selected findings makes **one more provider call after synthesis and before
the severity gates** (#2728, lintro-ops milestone 0 step 0.11) that asks the model to
_refute_ the findings that decide the verdict. The reviewer prompt asks "what is
wrong?"; this pass asks "is this finding real?", with each finding's cited hunk and the
post-change code around it in front of the model, and only counts a refutation that
cites `file:line` evidence from that material. It runs on the run's own model — the
escalation-model knob belongs to the cascade issue, not this step.

```yaml
review:
  verify: p1+inline-p2 # default; also `p1` or `off`
```

- `p1+inline-p2` (default) spends the slots on the findings that move the verdict
  (#3698): every P1 first, then every P2 the
  [confidence gate](#confidence-gate-on-inline-posting) will post inline — the findings
  that request changes — medium confidence before high, then, only while slots remain,
  the findings the reviewer marked `confidence: low` (P2s before P3s), which the gate
  keeps in the notes block at its default floor
  (`review_inline_min_confidence: medium`). Low-confidence findings rank last even when
  that floor is lowered to `low` and they post inline, so they never take a slot from a
  medium or high P2. A P2 counts as inline only after the severity gates that run after
  verification: an unevidenced `code-smell`, `test-gap` or `contract-drift` P2 that the
  P2 evidence gate turns into a P3 note takes no inline slot. At most 12 per round. `p1`
  re-checks the P1s only. `off` skips the call. Questions are never re-checked: they
  carry no severity and never move the verdict.
- `p1+low-confidence`, the old default, is **deprecated**: it is accepted as an alias of
  `p1+inline-p2` and logs a warning. Its selection verified low-confidence findings that
  never post inline and never verified the P2s that do, so it is aliased rather than
  kept, and a config that restated the old default gets the fix too.
- **The cap is visible.** When more findings are eligible than the 12 slots, the ones
  left out stay unverified, are logged, and are named as `"<severity> <file>:<line>"` in
  the JSON `verification.cut` list and the run record's `verification_cut`, so a cut is
  never read as a pass.
- Three outcomes per finding. **Confirmed** (`unrefuted`): kept, marked `verified`.
  **Refuted**: dropped from the round; the finding's location, title, severity and the
  verifier's evidence are recorded so a dropped finding is never silent. **Weakened**:
  the defect is real but the failure scenario did not hold at P1, so a P1 is moved to P2
  with the downgrade reason `refutation_weakened`; a weakened P2 or P3 keeps its
  severity and counts as confirmed. A refutation or weakening must cite a line or an
  entire range in the post-change code shown for that finding. The reviewer keeps the
  finding as confirmed if no citation qualifies. This includes missing source (for
  example, when `ai.review_context_tokens` is zero), lines outside the supplied window
  and lines changed by redaction. If line breaks cannot be mapped reliably, the whole
  block is excluded as evidence. A citation is a whitespace-delimited `path:line` (or
  `path:start-end`) token, or a `path:line` wrapped whole in double quotes when the path
  contains a space; a path that contains both a space and a double quote cannot be cited
  (a known limitation, frozen for milestone 0).
- **Order matters.** The built-in chunk and synthesis passes no longer gate severities
  at parse time; the round's findings are gated once, after this pass, so the P1 and P2
  evidence gates read the verified severities. Custom-agent findings carry an
  author-declared severity policy and are never sent to the verifier or gated.
- **A failure is never fatal.** A provider error, a budget stop, an interrupt, a turn
  limit or an off-schema answer keeps the selected findings unverified and records a
  `verification_failed` degradation — narrative, like the synthesis reasons, so
  `findings_coverage_complete` is unaffected. Unread files still limit coverage. The
  JSON `verification.failure_reason` and the degradation's `detail` in the saved round
  identify the cause. A typed timeout records `timeout`, a cost stop records
  `budget_exhausted`, and a malformed reply records `invalid_response`. A valid list
  with no usable answers records `no_usable_verdicts`. After a fallback, the last error
  and its explicit causes determine the reason. An unrecognized error records
  `call_failed` even if an earlier attempt timed out.
- **Partial replies and selection.** If the verifier answers only some findings, the
  others count as `unanswered` and stay unverified. Built-in findings on the paths
  reviewed this round that fall outside the enabled policy count as `unselected`. This
  excludes questions, custom agents, carried findings and findings cut by the cap.
  Neither count marks the pass as failed. With nothing selected there is no call.

What you see:

- `Verification re-checked 3 findings: 2 confirmed, 1 refuted and dropped.` under the
  run stats on every surface (terminal, review body, sticky fine print); a failed pass
  names the cause and how many findings stayed unverified. Rounds with nothing selected
  stay quiet.
- A `verification` block at the root of `--output json`, with `selected`, `confirmed`,
  `refuted`, `downgraded`, `unanswered` (selected findings the answer skipped; kept
  unverified), `failed`, optional `failure_reason` and `unselected` fields, the
  `refutations` (each with `file`, `line`, `severity`, `title`, `evidence`) and the
  call's tokens and cost, and `"verified": true` on each finding the pass accepted
  (confirmed at its severity, or a P1 moved to P2). The run record stores
  `verification_selected` when enabled, plus `verification_unanswered`,
  `verification_unselected`, `refuted` and `verified` when non-zero. The timings block
  includes a `verification` phase span.
- With `ai.transcript_logging` on, the pass's prompt and answer are logged like every
  other call, so a refutation can be read back in full.

### Verify before resolve (moved findings)

A finding from an earlier round resolves on silence only when it sits **in place**: its
file was not renamed, moved, copied or deleted, git placed its line exactly, and it was
never carried across a move before (#3466). Five attempts to decide from git's rename
and copy output, or from path metadata, that a moved finding was gone could each be bent
into a false resolve or a thread handed to a different finding: a recreated path, a
similarity look-alike, a rebase, a shallow range. Git signals still decide where the
round looks; they never decide that a finding is fixed.

Every other prior open finding that no report matched this round needs the provider's
word. After the verification pass the round makes **one more provider call**, batching
all of them (at most 20; any beyond that are held). Each carries the original finding
(title, description, rule and fingerprint, the path and line it was reported at and the
code there), and the call also carries the pull request's diff and the current content
of every file it added, modified or renamed, all redacted and fenced like the other
passes. The provider answers `still_present: true | false | unknown` per finding, and
can name a location when the answer is true.

- `false`: the finding resolves, and its thread closes, as **verified fixed**.
- `true` with a location inside the pull request's diff: the finding moves there and
  keeps its key and thread. A location outside the diff, past the file's end, or already
  claimed by a finding reported this round is ignored.
- `true` without a usable location: the finding stays open as **still present**.
- `unknown`, a provider error or timeout, an exhausted budget, an interrupt, an
  off-schema answer, or the check turned off: the finding is held open and marked **⏸
  not re-verified**. Nothing on this path ever resolves a finding. A round stopped by a
  cost cap or a timeout never reaches the call, so its moved findings are held too, as
  are the mid-run checkpoints.
- The material has to fit. The check gets the larger of
  `ai.review_synthesis_diff_tokens` and half the model's context window. When the diff
  is cut, or a changed file is left out or cannot be read at the head, a `false` answer
  only means the issue was not in what the provider saw, so it is held as **⏸ not
  re-verified** instead of resolving. With no budget at all no call is made.

An ordinary fix is in place. Editing or deleting the finding's own line, in a file that
was not rewritten, resolves it as before with no call: the round re-reads that hunk, so
its silence is the evidence. The evidence is missing only when git reads the finding's
own file as rewritten (`git diff -B` dissimilarity of 50 or more, or no answer from
git), since the head that reported it or within a delta round, as when the original code
moved out and the path was refilled; or when the finding has no recorded head. Such a
finding is not in place (`"unplaced"` in `relocated_findings`) and also waits for a
`false` answer.

**Silence alone never resolves a finding in place.** A reviewer that does not report a
finding again has not shown it is fixed: re-reads are stochastic, and the same model on
the same code can omit a real defect it reported before. On a pull request, a finding in
place resolves on absence only when git shows its anchor changed: its line was edited or
removed between the head the previous round reviewed and this round's head (for a
file-level finding, any change to the file). An edit an earlier round already saw is no
fresh evidence: if a round carried the finding without placing it (a round with no
repository, say) and its line was edited before that round, the finding stays open until
it is re-reported or judged fixed. Git diffs pin `--inter-hunk-context=0`, so a
`diff.interHunkContext` setting cannot join edits on both sides of an unchanged line
into one hunk. The keys with that evidence are listed as `changed_anchors` on the JSON
result metadata. Every other unreported finding stays open as **⏸ not re-verified**: on
a re-run at the same head, on a round with no repository to compare against, when git
cannot reach the finding's head, when only lines above it moved, and when the only new
commits touch other files.

**Findings on deleted files are held until verified.** Before this check, a finding on a
file the pull request deleted resolved with no call. Now it closes only on a `false`
answer. While the check is off, out of budget, or answering off-schema, such a finding
stays open as not re-verified on every round. The note counts them separately
(`… held as not re-verified (2 on deleted files)`), and you can resolve the thread by
hand once you have checked the deletion removed the issue.

```yaml
review:
  verify_moved_findings: true # default; false skips the call and holds them all
```

The call counts against the review budget. The sticky, the review body and the terminal
show
`Re-verified 2 moved findings: 1 verified fixed, 1 still present, 0 held as not re-verified.`
when the round had any, and `--output json` carries a `moved_verification` block
(`candidates`, `verified_fixed`, `verified_present`, `moved`, `held`, `held_deleted`,
`failed`, `incomplete`, tokens and cost) plus `moved_verdicts` on the result metadata.
Findings in place behave exactly as before and cost no call.

### Diff-bounded findings

Every chunk's findings are bounded to that chunk's diff before the P1 evidence gate
(#2711, lintro-ops milestone 0 step 0.7). The path gate already drops findings on files
outside the review scope; this gate checks the **line**: a finding whose `file:line`
lies inside a hunk of the chunk that produced it (context lines included, which is what
inline comments accept) is kept; one within `ai.review_diff_gate_lines` lines of a hunk
(default 3) is re-anchored to the nearest changed line of that hunk; one further away is
dropped. A finding with no line (a whole-file or deleted-file finding) is kept and
counted as unanchored, and a finding on a file the chunk's diff does not cover is left
to the path gate. Secondary occurrences are checked one by one (dropped or re-anchored
individually); only the primary location decides whether the finding survives.

Nothing is silent: the JSON output carries `findings_dropped_by_reason.outside_diff`,
`findings_reanchored` and `findings_unanchored`, and the run record carries
`dropped_outside_diff` when non-zero, so a regression in the model's anchoring shows in
the numbers before it shows as a thread on an untouched line or an inline-post failure.
Set `ai.review_diff_gate_lines: 0` to re-anchor nothing (near findings are then dropped
too).

### Repository context in the prompt

Every chunk prompt carries, besides the diff, a **read-only repository context section**
(#2714, lintro-ops milestone 0 step 0.8): the post-change content of each changed text
file in the chunk — source, config, workflow or doc; binaries, media and snapshot
fixtures stay out (#2731 widened this from source code only) — read from the head side
(never the working tree, which in the dogfood workflow is the base commit), plus the
chunk's one-hop importers and sibling test files among the PR's other changed files. A
file that fits its share of the budget is shown whole; a larger one is cut to the
enclosing function and class definitions around each hunk (`ast` for Python, a line
window for other languages). The section is fenced by the prompt's boundary markers,
redacted through the same choke point as the diff, and preceded by the instruction that
it is for understanding only and that findings are reported only on lines changed in the
chunk's diff. That instruction, the fence and the path gate (a finding on a context file
becomes a re-read flag, never a posted finding) are one security bound and are tested
verbatim.

`ai.review_context_tokens` (int >= 0, default 6,000) is the per-chunk budget; `0`
disables the section. The tokens spent on it are reported as `token_usage.context` in
the JSON output and as `context` on the run record (when non-zero), so the before/after
measurement can see what the section cost. Both transports get the same section; on the
CLI transport it pre-loads what the agent would otherwise spend read turns on.

### Review rubric and per-PR questions

Every chunk prompt reviews against a short **rubric** rather than a standing checklist
(#2720, lintro-ops milestone 0 step 0.9): severity defined by behaviour (P1 with a
concrete failure scenario, P2 for verified incorrect behaviour or a false documented
contract, P3 when only wording or a nit remains), ten bug classes to look in, and one
rule — a finding needs `file:line` evidence in the chunk's diff, and a concern without a
shown defect is not a finding. The rubric wording is stable across rounds so run-to-run
comparisons measure the change, not the prompt.

Beside the rubric the prompt carries **questions written for this change**: one extra
provider call per run (not per chunk) reads the PR title, the description, the
changed-file list and the redacted whole-PR diff, fitted whole-file-by-file to
`ai.review_synthesis_diff_tokens`, and returns up to ten `G1.`… questions that every
chunk then sees under "Questions for this change (consider each; do not answer them)".
They are guidance, never a list to answer: the output rules forbid restating a question
or a rubric item as a finding, and a confirmation that arrives as a finding is dropped
at parse time (#2430). When the diff had to be trimmed to fit, the generator is told
which files it saw and the run record carries `questions_diff_trimmed`. A failed call
(provider error, unparseable answer) degrades the run to the rubric alone and is
recorded once as `GENERATED_QUESTIONS_FAILED`; a cost-cap stop on that call ends the run
as a partial like any other.

`ai.review_generated_questions` (bool, default `true`) turns the pass off; the prompt
then says so in the questions section. `--show-checklist all` prints the run's questions
under a "Questions for this change" panel, and the JSON output lists them as
`generated_questions`. The built-in checklist corpus is reduced to the evidence-backed
core items (logic bugs, silent failures, security, integration); the items that survive
selection render as "Additional checks" after the questions, and the corpus schema
tooling that used to accompany it is gone — the loader's validation against the Python
enums is the only authority.

### Delta rounds (what round two reads)

From round two on, a `--pr` review reads the **delta since the last recorded round**
(#2627). File-level resume already keeps the provider off every file whose whole-PR
patch hash is unchanged; a delta round narrows what the remaining chunk calls _embed_:
for a queued file the prompt carries `git diff <prior head>..<head>` for that file,
computed in the PR head worktree, rather than the whole pull-request change to it. The
rule, in one sentence: **a delta round narrows what the model reads and what it may
resolve; it never narrows what it may report.**

- **What is read.** Each chunk keeps its whole-PR hunk in `diff` — that is what the
  diff-location gate, the cross-chunk contradiction guard and the budgets see — and gets
  a `read_diff` the prompt embeds. The range is restricted to files the PR's whole diff
  names, so a file that only a merge from `main` brought into `prior..head` is never
  embedded; when the base branch was merged into the PR since the prior round (the
  recorded merge-base moved), the round reads the whole diff instead, because for a file
  both sides touched the delta would carry base-authored lines as the PR's. A delta hunk
  that is not smaller than the whole hunk (a large change followed by a large revert) is
  not used. A delta round never delegates `git diff` to the agent.
- **What may be resolved.** A prior open finding on a file the round read is resolved
  only if its line lies inside a hunk the round actually read — measured on the hunks'
  old side, the prior head's coordinates a prior finding's line is in, so an insertion
  or deletion above the finding cannot shift it in or out of range; outside those lines
  it is carried, not resolved (`FindingMatchResult.range_carries`). The mid-run
  checkpoints match on the same ranges as the final round. Full rounds resolve as
  before. So that a fix landing elsewhere in a file cannot leave its finding unread
  round after round, a changed file holding an open finding whose line its delta hunk
  would not show is read whole instead (`DeltaApplication.reread`, #3403). That applies
  whether or not the finding was ever posted inline. A record's line is in the
  coordinates of the head that last reported it (`FindingRecord.line_sha`). A round that
  carried it unread leaves that head unchanged, so `plan_delta` maps the location
  forward through `line_sha..<prior head>` before the check (`DeltaPlan.open_lines`),
  following a rename git reports. The matcher then judges the finding at the mapped path
  and line and stores it there (`DeltaPlan.relocations`, carried on the result and in
  the JSON output as `relocated_findings`, which full rounds fill too). When a location
  cannot be mapped (no recorded head, git cannot diff the range, the range edited the
  line itself, or a rename is ambiguous) the file is read whole. A finding moved to a
  renamed file keeps its key, finding id and inline thread, and from then on pairs under
  its new path's identity (`FindingRecord.match_fingerprint`), so reporting it again
  carries it rather than resolving the old record and opening a new one. A full round
  (`--full`, a rewritten branch, a moved base) applies the same relocation (#3413): it
  maps each prior open finding forward to its own head through `line_sha..<head>`,
  chained renames included, so a delta round and a full round over the same history
  carry, open and resolve the same findings. When git cannot reach a finding's recorded
  head (a rewritten branch in a shallow checkout), or reads a rename as a delete plus an
  add (a file renamed and heavily edited since that head), the pull request's own
  changed-file metadata moves it: a file reported as renamed takes the finding to its
  new path, at its stored line. That metadata names only the pull request's overall
  rename, from the file's path at the base, so it applies only while the finding still
  sits on that path.

  **A file renamed again with heavy edits is not followed.** Once a round has carried a
  finding to a renamed file (`a.py -> b.py`), a later rename that git reads as a delete
  plus an add (`b.py` gone, `c.py` new, the pull request now naming `a.py -> c.py`)
  leaves the finding where it is: its old thread on `b.py` stays open, and the same
  finding reported on `c.py` may get a new thread. The review cannot follow it reliably,
  because nothing proves which file a delete plus an add continues. Rename metadata is a
  similarity guess over the whole pull request, and the paths and adds and deletes git
  shows can be produced by unrelated files (one rewritten into the destination, a live
  file moved onto another existing path). Following that guess moved live findings onto
  clean files and resolved their threads (#3432). The record still keeps the path it was
  first tracked at (`FindingRecord.origin_path`), so a later content-based approach can
  use it; nothing reads it today.

  Wherever a finding was moved to, an absence there never resolves it on its own: it
  resolves only when the moved-finding check says it is fixed (see
  [Verify before resolve (moved findings)](#verify-before-resolve-moved-findings),
  #3466).

  Holding can leave a duplicate thread; it never resolves a live one. When no rename
  names the finding's own path, it is held where it was stored (`line_sha` `"unmapped"`
  in `relocated_findings`) and its path leaving the diff never counts as a fix: it stays
  open and is marked not re-verified. A round maps at most 200 findings through git
  (`MAX_MAPPED_FINDINGS`, one `git diff -U0` per distinct recorded head and path); any
  beyond that are held (`"unchecked"`), carried unverified and never resolved that
  round.

  **A moved base never resolves a finding it pushed out of the diff (#3467).** Findings
  outside the pull request's hunks are dropped before matching, so after a rebase onto a
  base that already contains a finding's line (or a SIGTERM checkpoint resumed against a
  newer base), the provider cannot report it again, even though the code is unchanged.
  Each finding stores the merge-base of the round that last reported it
  (`placement_merge_base` in the stored state). Carries, holds, persistence and the
  run-history cap all leave it unchanged, and only a new report replaces it. When it
  differs from this round's merge-base, the finding is held where it was stored
  (`"base-moved"` in `relocated_findings`) if the round cannot re-judge it. It stays
  carried and unverified, and is never resolved. A merge-base git cannot name (a shallow
  checkout, or state written before the field existed) counts as moved. The round can
  re-judge the finding in three cases:

  - The diff has no section for its file (a pure rename), so a report there survives.
  - Its line, placed at this head, lies inside one of the pull request's hunks of the
    file. A binary or mode-only change has no hunks, so it never counts.
  - Git cannot place the line because it was rewritten or deleted since the finding's
    head, and one of the pull request's own hunks covers the line's own position in that
    rewrite. This is the pull request rewriting or deleting the reported line, and the
    finding then resolves as usual. If the base rewrote the line and the pull request
    did not touch it, the finding is held, even when a wider base rewrite reaches into a
    pull-request hunk further down.

  A held finding stays open, marked **⏸ not re-verified**, until the pull request
  changes the lines around it again or the provider reports it again. Some fixes never
  touch those lines and leave the thread held indefinitely: a fix in another file, a
  dependency or configuration, or a pull request that reverts the code around the
  finding to the base's text when the base cannot be confirmed unchanged. Once you have
  checked the fix, resolve the thread by hand on the pull request. The review never
  reopens it, but the sticky keeps listing the finding as not re-verified until a later
  round can re-judge it.

  Every diff behind this pins its format against user configuration: literal pathspecs
  (`odd[1].py` is never a glob), `--no-textconv`, `--no-ext-diff`, `--no-color`,
  `--no-relative` and fixed `a/`/`b/` prefixes. Only the section whose headers name the
  intended file is read. A record still carried without being read (its file was not
  read this round) is stored with `unverified: true`. The sticky, including a board
  rebuilt from stored state, marks it **⏸ not re-verified**. Its severity and its weight
  in the verdict do not change. The prompt says what range the embedded text is ("the
  change since the previous review round … unchanged context lines may still be earlier
  changes of this pull request"), and the depth-3 adversarial sweep and an
  output-exhaustion split read the same delta text.

  **A shallow checkout fetches what mapping needs (#3471).** CI checks the base out at
  depth 1 and fetches only the pull request's head, so after a rebase the head an
  earlier round reviewed is missing and its findings would all be held as `"unmapped"`;
  the base tip is a shallow boundary, so `merge-base(base, head)` is unknown too. Before
  a `--pr` round plans its scope it fetches, by SHA and only when missing, the PR's base
  and up to 8 recorded heads (`MAX_PRIOR_HEADS`: the last finished round's head, then
  the heads open findings were placed at, most findings first). It then deepens a
  shallow base in steps of 32, 128 and 512 commits until the merge-base resolves.
  Nothing is fetched with `--depth`, which could cut the head's own history. The head
  fetch already brought the PR's ancestry, so on py-lintro a head or base fetched by SHA
  took under 0.7 s and 0.5 MB, and one `--deepen=32` 2.1 s and 0.5 MB. A head the remote
  no longer serves (a force-push followed by garbage collection) is logged as a warning,
  and its findings stay held as before. A complete checkout fetches nothing. An unmapped
  finding whose file the PR's diff does not touch is already carried, since its file is
  not reviewed. One whose file the PR does touch is judged as any other, so a finding
  the PR fixed still resolves.

  All of these network calls share one 60-second budget (`PRIOR_FETCH_BUDGET_SECONDS`).
  Each call gets what is left of it, no call starts once it is spent, and a call that
  times out ends the preparation, deepening included. Set
  `LINTRO_REVIEW_NO_PRIOR_FETCH=1` to skip the network calls; the merge-base is then
  read from what the checkout already holds. In a developer's shallow clone the fetch
  writes `FETCH_HEAD` and the deepening moves `.git/shallow`; a full clone is left
  untouched. A finding the fetch makes placeable can land on a line the base absorbed,
  outside the PR's diff: the base-move hold (#3467) keeps such a finding open, and this
  fetch relies on it.

- **What is reported and counted.** Findings are never filtered by delta location, and
  coverage identity stays the whole-PR patch hash, so a changed file the round did not
  read still forces `INCOMPLETE` (ADR-0007). The question pass and the synthesis call
  keep the whole-PR changed-file list (ADR-0010, layer 2).

Files that carry an **open finding** from a prior round are queued every delta round
(`FileReviewNeed.OPEN_THREAD`, behind changed files) so a finding is re-judged against
its own code, with or without an inline thread; a file re-queued that way but unchanged
since the prior head keeps its whole-PR hunk. Round one, a run that is not `--pr`, a
prior round without a recorded head, the same head again, a rewritten branch (the prior
head is no longer an ancestor — a force-push), a merged-in base, a range git could not
compute, a run without a tree, and `--full` all read the whole diff; the sticky comment
says which under the Findings heading ("Round N read the delta since `abc1234`" / "Round
N read the whole diff: the branch was rewritten since the prior round"); when a base
merge leaves every eligible file already carried from earlier rounds so zero files are
sent to the provider, it records `carried_only` ("Round N re-read no files: every
eligible file carried coverage from earlier rounds (use `--full` to re-read)"). If such
a round still sends the diff and changed files to re-check moved findings, it records
`carried_verified` instead ("Round N re-reviewed no files: … sent to the provider only
to re-check moved findings"). The run record carries `delta_since`, `delta_reason` and
the `merge_base` the next round compares against.

Every finding on the JSON surface carries a stable **`finding_id`** — the same
`<fingerprint>#<ordinal>` key the review state, the sticky's Δ-table rows (a hidden
`<!-- lintro-finding:… -->` marker) and the inline-thread marker use. The CLI sets it
from the match against prior state after the posting policy ran, never by recomputing
ordinals from line order (two same-fingerprint findings that swapped lines keep their
keys); a run without prior state gets the key a first round would assign. The
fingerprint is a sha256 prefix over path, category and normalized title, deliberately
line-free, so a finding on head N and the same finding on head N+1 match by id.

### Review convergence (deterministic re-review stop)

File-level resume already spares a long-lived PR from re-reading files it has covered at
HEAD, but every round still re-reports the findings that are already open and already on
the board — so a PR that has stopped moving keeps paying for rounds that say the same
thing. Convergence scoring ends that remaining treadmill in code — never by asking the
model.

Each round scores the findings still open after it:

```text
score = floor + (ceiling - floor) × confidence × likelihood
```

| Input                         | Value                                                   |
| ----------------------------- | ------------------------------------------------------- |
| Severity band (floor–ceiling) | P1 `6.0`–`10.0` · P2 `3.0`–`6.0` · P3 `0.5`–`3.0`       |
| Confidence multiplier         | `high` 1.0 · `medium` 0.6 · `low` 0.3 (absent ⇒ medium) |
| Likelihood (`evidence_style`) | `diff_local` 1.0 · `cross_file` 0.8 · `speculative` 0.4 |
| Systemic categories           | `contract-drift`, `breaking-change` ⇒ likelihood 1.0    |

The round score is the **sum over the open findings**. Questions are excluded, exactly
as they are excluded from the readiness verdict. Resolved findings contribute nothing,
so a round that fixed everything scores `0.00`. For calibration: one high-confidence P1
read straight off the diff scores `10.00`; one low-confidence P3 scores `1.25`.

Every input is a field lintro already parses, so the score is a pure function of the
tracked findings — no wall clock, no randomness, no extra provider call. The score and
its trajectory are persisted per round in the review state (schema v3) and rendered
under the sticky comment's `Findings` heading:

```text
Convergence score 1.25 · trajectory 12.40 → 4.50 → 1.25
```

**The short-circuit contract.** With `review.convergence.threshold` set, the next round
is skipped when the last `review.convergence.stable_rounds` recorded scores are all
_strictly_ below the threshold. The decision is made from persisted state before the
provider is constructed, so a converged round costs nothing:

- No provider call, no findings, no state write — the round counter, the tracked
  findings, and the carried coverage stay exactly as the last real round left them, and
  the next round that does run resumes from there.
- The sticky comment is re-rendered from the last good board with a
  `🔁 Converged — converged at round N (score X < threshold Y)` banner.
- `--output json` emits a distinct envelope
  (`{"outcome": "converged", "converged": {...}}`) that carries no `readiness_verdict`,
  no `findings`, and no `partial` key. `scripts/ci/classify_review_outcome.py` reports
  it as its own **converged** outcome — never as "reviewed, found nothing". Exit 0
  unless `converged.open_p1` is greater than zero, in which case the skip exits 1 and
  the check goes red; see the readiness-gate bullet below for the single exit contract.
- A `partial` or coverage-limited round can never count toward the streak: a low score
  from a round that never looked properly is not evidence of stability. Rounds persisted
  before scoring existed carry no score and are likewise not evidence.
- Pending resume work blocks the skip too. If the last round left a model-flagged file
  to re-read, or a group/import invalidation it never served, the next round runs even
  when the score says quiet: a quiet score means the findings stopped moving, not that
  every file has been looked at. Skipping would drop that queued work rather than defer
  it.
- The stop rule is a `lintro review` (CLI) feature. The MCP `lintro_review` tool does
  not read `review.convergence.threshold` and always reviews — it is a single-shot tool
  call with no persisted round history of its own to converge over.
- A converged skip is a short-circuit of the whole command, not just the review round:
  it returns before the advisory tools (`idiom-review` and friends) run, so
  `--fail-on-findings` is inert on that invocation and never contributes to its exit
  code. Nothing is inherited from the last round — a later invocation does not carry the
  earlier one's advisory exit; the advisory tools simply do not run again until a round
  does. Run `lintro review --full` to force the round and its advisory tail. This is
  deliberate: the skip exists to spend nothing.
- A converged skip reports the open P1 findings the last real round left in force, and
  treats them exactly as a reviewed round does. The CLI exits 1 locally — the same exit
  a round that found them produces — while the CI check stays **green** on both paths:
  `scripts/ci/classify_review_outcome.py` reports P1 findings without reddening (see the
  exit-code contract in `scripts/ci/run-ai-review.sh`), and a skipped round is never
  stricter about the same findings than the round that found them. The readiness gate is
  informational at check level, so the count is surfaced rather than hidden behind an
  exit code: `converged.open_p1` in the JSON envelope,
  `skipped: N open P1 findings remain` in the check headline, and the same sentence on
  the sticky's converged banner.
- `review.convergence.threshold` must be greater than zero; scores are non-negative, so
  a zero threshold could never be met and is rejected by config validation.
- `lintro review --full` is the _only_ thing that breaks the skip. The rule is evaluated
  from persisted state, not from what triggered the run, so a `synchronize` push, a
  manual `workflow_dispatch`, and a ChatOps re-review are all skipped just the same
  unless the invocation passes `--full`. A dispatch that must review has to pass it
  explicitly — this repo's own dogfood wrapper does not.
- **A skip persists across later pushes.** Because a skipped round writes no state, the
  next push re-reads the same quiet trajectory and reaches the same decision: new
  commits do not restart scoring, and the PR stays skipped until a `--full` run records
  a fresh score. That is the intended behavior for a PR that has stopped moving, but it
  does mean enabling a threshold is not a per-push setting — plan on `--full` being the
  way back to reviewing.

**Disabled by default.** With `threshold` unset — the default — behavior is identical to
a build without the feature: every round reviews.

```yaml
# .lintro-config.yaml
review:
  convergence:
    threshold: null # float > 0; null (default) disables the stop rule
    stable_rounds: 2 # consecutive sub-threshold rounds required (int ≥ 1)
```

### Review readiness verdict

The merge-readiness verdict is derived in code from open-finding severities (never asked
of the model): any P1 → blocked; else any P2 → changes requested; else any P3 → nits
only; else ready. The review prompt calibrates the P2 vs P3 boundary that would
otherwise flip that verdict run-to-run: borderline findings must be P3, and every
finding `description` must name the rubric boundary it used.

Only findings that open a tracked record count (see "Confidence gate on inline
posting"): a `low` confidence P2 or P3 routed to notes, or an open question, never moves
the verdict. A P3 opens a record even though the posting tier renders it in the sticky
instead of inline, so it still moves the verdict to `nits only`. A P1 finding always
opens a record, and every open record counts, including one carried from an earlier
round that this round did not report again: the verdict is never `ready` while a P1 is
open.

Two mechanical evidence gates run at parse time so the verdict reads gated severities,
never the model's unaided claim, and both record their rewrite on the finding
(`severity_downgraded` plus a `severity_downgrade_reason`) so no surface presents a
gate-lowered severity as the model's own:

- **P1 gate** (#1925): a P1 without a concrete `failure_scenario` is moved to P2
  (`p1_no_failure_scenario`). Counted as `downgraded` on the run record.
- **P2 gate** (#2723, lintro-ops milestone 0 step 0.10): P2 means verified incorrect
  behaviour on a reachable input, or a documented contract the change makes false. A
  `test-gap`, `contract-drift` or `code-smell` P2 that does not claim
  `evidence_style: diff_local` — a coverage or wording concern the model traced
  elsewhere, inferred, or left unlabelled (the gate fails closed: an absent or
  unreadable label is not evidence, even though display and the convergence score
  normalize it to `diff_local`) — is moved to P3 (`p2_unevidenced`), so a single
  unevidenced test-gap claim no longer flips "nits only" to "changes requested".
  Categories that name incorrect behaviour (logic bugs, silent failures, security,
  integration, breaking changes) are never gated this way: a cross-file trace is a
  legitimate way to show them. The two gates chain, so an inflated P1 in those
  categories ends at P3 like the honest P2 would, and a gate-lowered finding is never
  dropped by a sensitivity preset. Counted as `downgraded_p2` on the run record (written
  only when non-zero). The prompt's "a test gap is P3 unless the PR claims to fix a bug
  it does not test" is guidance for the model's own P2/P3 call; the gate has no
  claimed-fix signal and applies the evidence rule alone, so that exception holds
  exactly when the model labels the missing test `diff_local`.

The terminal, the per-review body and the sticky all carry one line naming each gate
that fired and how many findings it moved; verdict derivation itself is unchanged and
there is no knob.

Category labels are canonicalized at parse time so the gate and the sensitivity presets
compare on one spelling, and finding fingerprints are computed over that canonical
label. That is a review-state schema change (v4): a finding record persisted by a v2/v3
state may carry a hash the current parser cannot reproduce, so rather than migrate those
hashes every open record read from a pre-v4 blob is archived as `rebaselined` — kept for
history, never matched, never counted as open or fixed. The first round after the
upgrade reports the still-present findings as new once (their old inline threads are not
re-linked) and the findings heading names how many records were re-baselined.

A P2 "changes requested" review still exits 0. An open P1 fails the process (`exit 1`).
`--fail-on-findings` is an additional exit-1 gate when advisory tools report findings.
Exit 2 means no review was produced at all (credential, quota, or lintro-side failure).

### Review phase timings

Every `lintro review` run is instrumented with per-phase wall-clock spans (monotonic
clock, always on, no extra provider calls). They answer which phase dominates a slow
review — provider latency, chunking, context collection, or parse/merge — so perf work
is driven by measurement rather than guesswork.

The terminal output carries a one-line summary under the header, ordered by descending
duration so the dominant phase reads first:

```text
total 4m52s — provider 4m10s (7 chunks, max parallel 5, questions 30.2s), context 22.0s, merge 8.0s, resume 1.2s, chunking 0.4s, validation 0.1s
```

The same line is posted to GitHub as a `Timings:` note under the review body's run-stats
block and the sticky comment's `This run` table (and in the run-mechanics footer of
error stickies). `--output-format json` carries the full breakdown in a top-level
`timings` block:

```json
{
  "timings": {
    "total_seconds": 292.0,
    "max_parallel": 5,
    "phases": [
      { "name": "context_collection", "seconds": 22.0, "occurrences": 1 },
      { "name": "chunking", "seconds": 0.4, "occurrences": 1 },
      { "name": "resume_planning", "seconds": 1.2, "occurrences": 1 },
      { "name": "generated_questions", "seconds": 30.2, "occurrences": 1 },
      { "name": "provider", "seconds": 250.0, "occurrences": 1 },
      { "name": "parse_merge", "seconds": 8.0, "occurrences": 1 },
      { "name": "synthesis", "seconds": 12.4, "occurrences": 1 },
      { "name": "validation", "seconds": 0.1, "occurrences": 1 }
    ],
    "chunks": [
      {
        "chunk_index": 0,
        "files": 3,
        "queued_seconds": 0.0,
        "in_flight_seconds": 61.2,
        "total_seconds": 61.2,
        "failed": false,
        "provider_seconds": 58.9,
        "turns": 4
      }
    ]
  }
}
```

Reading the block:

- `phases` is in first-occurrence order, so it reads chronologically. `provider` is an
  envelope covering the whole chunk fan-out plus any custom-agent passes, matching the
  `phase_timings.provider` key; the once-per-run question pass (`generated_questions`,
  #2720) is one nested span, and a phase that runs once per chunk inside it
  (`adversarial` at depth ≥ 3) folds every occurrence into one span, with `occurrences`
  saying how many. Those nested spans are already counted inside `provider`, and chunks
  run concurrently, so phase sums can exceed `total_seconds` — the sum answers "how much
  provider work happened", `total_seconds` answers "how long did the user wait". The
  summary line lists nested phases inside the provider parenthetical for the same
  reason, e.g. `provider 4m10s (7 chunks, max parallel 5, questions 30.2s)`.
- `synthesis` is the round's synthesis pass (see
  [the synthesis pass](#the-synthesis-pass-summary-verdict-reasoning-duplicates-cross-file-findings)).
  It is on by default and runs after every completed round with at least one chunk, so
  the phase is present on a normal run; it is absent only when
  `review.synthesis.enabled` is `false` or no chunk completed, and then the round made
  no extra call.
- `validation` is the post-merge tail of the run: provider session teardown and progress
  callbacks, then the pass that decides what survives (context-finding rejection,
  coverage and resume bookkeeping, flag reconciliation). A slow session close therefore
  shows up here rather than only in the total.
- `metadata.duration_seconds` now equals `total_seconds`: it includes the caller's
  context collection and the validation pass, where it previously started just before
  the provider calls. Consumers comparing durations across versions should expect the
  larger figure for the same provider work.
- Each chunk splits its wall clock into `queued_seconds` (waiting on the concurrency
  semaphore) and `in_flight_seconds` (reviewing). A run where queued time dominates is
  capped by the effective concurrency ceiling, not by provider latency. That ceiling is
  `min(chunk count, ai.max_parallel_calls)`, or 1 when a cost cap serializes chunk calls
  (#2154); on the CLI transport it is `min(chunk count, 3)` unless
  `ai.max_parallel_calls` is set explicitly, because each CLI call is a whole agent
  process. It is reported as `max_parallel`.
- Each chunk also carries `provider_seconds`, the main review call's own wall time
  inside the in-flight span (the difference is prompt building, parsing and any depth-3
  pass), and `turns`, the agent turn count the transport reported for that call. The
  Claude CLI envelope reports `num_turns`; other transports report none, and the key is
  then `null` rather than absent.
- GitHub posting happens after the result is rendered, so it is outside the measured
  window and has no phase. `metadata.phase_timings` keeps its flat three-key mapping for
  existing consumers.

### Review design record

What the review mechanism promises — its shape (parallel file-group chunks,
findings-only chunk output, one synthesis call, one verification call, transport
neutrality, posting tiers), its six protocol layers, and the interim merge policy for a
partial-review red check — is recorded in
[ADR-0010](adr/0010-review-shape-and-protocol.md). The invariants the architecture holds
are in [ADR-0008](adr/0008-ai-review-architecture-invariants.md), resume and artifact
state in [ADR-0007](adr/0007-review-resume-and-artifact-state.md).

## Configuration

### Basic Setup

Add the `ai` section to `.lintro-config.yaml`:

```yaml
ai:
  enabled: true # master switch (AND-ed with the toggles below)
  lint: true # AI lint summaries during chk/fmt
  review: true # the `lintro review` AI diff review
  provider: anthropic # "anthropic" | "cursor" | "openai"; no default
  transport: api # "api" or "cli"; omitted transport falls back by provider
  # Omit `model` and `api_key_env` to take the chosen provider's defaults
  # (`lintro doctor` prints the API-key variable in effect, `lintro status` the
  # model); set them only to override.
```

### Feature Toggles

AI features are gated by a master switch plus two per-feature toggles, all off by
default:

- `ai.enabled` — master switch for all AI features.
- `ai.lint` — AI lint summarization injected after `chk`/`fmt` runs.
- `ai.review` — the `lintro review` AI diff-review command.

A feature is active only when the master switch **and** its own toggle are true
(`enabled AND lint`, `enabled AND review`). This lets you, for example, enable AI diff
review without adding AI summaries to every lint run:

```yaml
ai:
  enabled: true
  lint: false
  review: true
```

**Backward compatibility:** a legacy config that sets `ai.enabled: true` without either
sub-toggle keeps the old behaviour — both `lint` and `review` are switched on — and
emits a deprecation warning. Set `ai.lint` and/or `ai.review` explicitly to silence it.

### Full Configuration Reference

The complete example covers every field on `AIConfig` in `lintro/ai/config.py`,
including its nested transport profiles and registered provider settings. These frozen
models are the source of truth. All fields are optional; annotations explain defaults
and accepted ranges. Unknown top-level keys under `ai:` are dropped with a warning
rather than rejected, so a stale key never breaks a run — but a typo never takes effect
either. Unknown settings inside a transport profile or provider block are rejected by
that nested model.

The visual groups below are for readability. Shared scalar settings sit directly under
`ai:`, while `transports.api`, `transports.cli` and `providers.<name>` are nested
mappings; preserve the indentation shown.

```yaml
ai:
  # ── Provider & transport ──────────────────────────────────────
  # Master switch — all AI features are disabled when false. AND-ed with the
  # per-feature toggles below. (bool, default: false)
  enabled: true

  # Per-feature toggles (both default to false). Effective only when
  # enabled is also true.
  lint: true # AI lint summaries during chk/fmt
  review: true # the `lintro review` AI diff review

  # Provider: "anthropic", "cursor" or "openai".
  # No default — set it explicitly whenever ai.lint or ai.review is enabled.
  provider: anthropic

  # How to invoke the provider: "api" (SDK) or "cli" (local agent binary).
  # Set explicitly. Omitted transport falls back to api for Anthropic/OpenAI,
  # or cli for Cursor; doctor flags the omitted setting.
  # "cursor" defaults to "cli"; its "api" needs lintro[cursor]. See "Transports".
  transport: api

  # Model override; omit to take the chosen provider's default. (str, default: none)
  # model: claude-sonnet-4-6  # example: an anthropic model id

  # Custom env var for API key (uses provider default if omitted).
  # (str, default: none)
  # api_key_env: MY_CUSTOM_KEY

  # Custom API base URL — enables Ollama, vLLM, Azure OpenAI, or any other
  # OpenAI-compatible endpoint. (str, default: none)
  # api_base_url: http://localhost:11434/v1

  # Provider region hint for data residency; used together with api_base_url
  # for region-specific endpoints. (str, default: none)
  # api_region: eu

  # Ordered fallback model chain — each entry is tried in turn if the primary
  # model fails. (list[str], default: [])
  fallback_models: []

  # Max tokens per API request. (int 1–128000, default: 4096)
  max_tokens: 4096

  # Max retries for transient API errors. (int 0–10, default: 2)
  max_retries: 2

  # Retries for HTTP 429 (rate limit) only; other transient failures keep
  # max_retries. When the provider sends Retry-After, lintro waits that long
  # instead of its backoff, capped at a fixed, non-configurable 300 seconds:
  # a longer advertised wait is clamped to 300 seconds and still honored.
  # Only a malformed or already-elapsed Retry-After falls back to the
  # exponential backoff. Exhausting this budget fails with a message naming
  # the rate limit and asking for a rerun.
  # (int 0–20, default: 6)
  rate_limit_max_retries: 6

  # API request timeout in seconds. (float >= 1.0, default: 60.0)
  api_timeout: 60.0

  # Retry backoff parameters.
  retry_base_delay: 1.0 # initial delay, seconds (float >= 0.1)
  retry_max_delay: 30.0 # max delay, seconds (float >= 1.0, must be >= base)
  retry_backoff_factor: 2.0 # multiplier per retry (float >= 1.0)

  # ── Transport profiles ────────────────────────────────────────
  # An omitted or null profile value falls back to the shared scalar, then
  # the built-in default; CLI timeout instead uses its own 1800-second default.
  transports:
    api:
      # Seconds per call. (float >= 1 | null, default: null; resolves to 60)
      timeout: 60.0
      # USD review cap; null falls back to ai.max_cost_usd.
      # Config caps enforce on billed/estimated/unknown cost bases, but are
      # display-only on subscription shadow/unpriceable bases.
      # (float >= 0 | null, default: null)
      max_cost_usd: null
    cli:
      # Seconds per chunk. (float >= 1 | null, default: null; resolves to 1800)
      timeout: 1800.0
      # Review cap follows the same cost-basis rules as the API profile;
      # its advisory name does not exempt metered CLI credentials.
      # (float >= 0 | null, default: null)
      max_cost_usd_advisory: null
      # Unset: 12 turns for review calls, 1 for summaries/fixes. A value here
      # overrides every call kind; binaries without a turn flag ignore it.
      # (int >= 1 | null, default: null)
      max_turns: null

  # ── Budget & cost caps ────────────────────────────────────────
  # Maximum fix attempts per run. Summaries, retries and other provider requests
  # can add calls beyond this count. (int >= 1, default: 20)
  max_fix_attempts: 20

  # Concurrent AI provider calls for fixes and eligible review fan-out.
  # An enforced diff-review cost cap serializes chunk reviews.
  # (int 1–20, default: 5)
  max_parallel_calls: 5 # CLI transport: effective 3 unless set explicitly

  # USD budget. Review config caps enforce only on billed/estimated/unknown
  # bases; subscription shadow bases are display-only. Invocation flag/env
  # caps enforce on every basis. AI lint sessions use this scalar directly.
  # Null clears this scalar; a transport-profile cap can still apply.
  # An enforced cost cap serializes chunk reviews (one provider call at a time,
  # #2154) so the resume queue cannot invert; the call already in flight
  # when the ceiling is hit still finishes, so the final total may
  # overshoot by up to one call's cost.
  # (float >= 0 | null, default: null)
  max_cost_usd: null

  # Total review spend in USD across every AI review round of one pull
  # request (#2796). Unset disables the check and the sticky line.
  # Enforced like max_cost_usd: always from LINTRO_AI_REVIEW_PR_BUDGET_USD,
  # from config on billed, estimated or unknown bases.
  # (float > 0 | null, default: null)
  review_pr_budget_usd: null

  # Token budget for a fix prompt before context is trimmed — a soft budget,
  # see "Data & Privacy". (int >= 1000, default: 12000)
  max_prompt_tokens: 12000

  # ── Review chunking (lintro-ops milestone 0) ──────────────────
  # Diff token target per request on every transport. Above this target,
  # adjacent groups can share a request on a first review or a full restart
  # (--full) if their context fits.
  # An unusable answer or a turn or output limit sends the original groups
  # through normal review separately, within the remaining budget. A timeout
  # stops the round. Resume with saved state to review unfinished groups.
  # Groups stay separate at depth 3, with --semantic-chunks, and when
  # resuming saved work. This lets a timed-out group make progress alone.
  # (int >= 1000, default: 7000)
  review_chunk_diff_tokens: 7000

  # Input budget of the cross-chunk synthesis pass (changed-file list, finding
  # digest and as much of the whole-PR diff as fits), clamped to what the
  # context window leaves after the prompt overhead. Separate from the chunk
  # budget: the pass is one call over the whole PR. (int >= 1000, default: 24000)
  review_synthesis_diff_tokens: 24000

  # Generate per-PR review questions once per run (#2720): one provider call
  # over the redacted whole-PR diff (fitted to review_synthesis_diff_tokens),
  # the PR title and description; every chunk shares the questions beside the
  # rubric. Set to false to skip the pass and review with the rubric
  # alone. (bool, default: true)
  review_generated_questions: true

  # Diff-bounded finding gate (#2711): a finding whose line lies outside every
  # hunk of the chunk that produced it is dropped and counted; within this many
  # lines of a hunk it is re-anchored to the nearest changed line instead.
  # (int >= 0, default: 3; 0 re-anchors nothing)
  review_diff_gate_lines: 3

  # Per-chunk token budget for the read-only repository context the review
  # prompt carries besides the diff (post-change content of the chunk's files,
  # their one-hop importers and sibling tests among the PR's changed files).
  # 0 disables the section. (int >= 0, default: 6000)
  review_context_tokens: 6000

  # Deprecated alias for review_chunk_diff_tokens: still read (and warned
  # about) when the new key is absent; removed not before 2026-10-15.
  # cli_max_diff_tokens: 7000

  # ── CLI-transport review limits (#1967) ───────────────────────
  # Ceiling on the reviewed unified-diff byte size under --transport cli,
  # measured after generated files and lockfiles are left out. A larger
  # diff is reviewed in part: the highest-priority files that fit are
  # reviewed, the rest are deferred and reported (#3785).
  # (int >= 10000, default: 1500000)
  cli_max_diff_bytes: 1500000

  # Fail closed: refuse a CLI-transport review whose diff is over
  # cli_max_diff_bytes instead of reviewing in part.
  # (bool, default: false)
  cli_strict_diff_ceiling: false

  # Review generated files and lockfiles too. By default lintro review
  # leaves out lockfiles, paths the base branch's .gitattributes marks
  # linguist-generated and files with a generated-file header. Same as
  # --include-generated. (bool, default: false)
  review_include_generated: false

  # Deprecated and ignored: the per-call findings cap was retired, so every
  # chunk now reports all of its findings. Still warned about when present;
  # removed not before 2026-10-15.
  # cli_max_findings_per_call: 20

  # Re-prompt to refine a fix that failed verification. (int 0–3, default: 1)
  max_refinement_attempts: 1

  # ── Safety & filtering ────────────────────────────────────────
  # How to handle prompt-injection patterns detected in source files or
  # diagnostics: "warn" logs and continues, "block" skips the affected file,
  # "off" disables detection. (one of: off | warn | block, default: warn)
  sanitize_mode: warn

  # Minimum confidence for AI fix suggestions; anything below the threshold is
  # discarded. (one of: low | medium | high, default: low)
  min_confidence: low

  # ── Review inline posting (#2572) ─────────────────────────────
  # Lowest model-reported confidence a review finding needs to open an inline
  # PR thread. Findings below it stay in JSON/MCP output but are routed to the
  # sticky comment's collapsed "Notes and questions" block, where they never
  # affect the verdict. Unlike `min_confidence` above, which discards
  # low-confidence AI fix suggestions, this one reroutes review findings
  # instead of dropping them. (one of: low | medium | high, default: medium)
  review_inline_min_confidence: medium

  # Post question-kind review entries as inline threads. Off by default:
  # questions go to the "Notes and questions" block so an open question never
  # blocks a merge under a zero-unresolved-threads rule. (bool, default: false)
  review_post_questions_inline: false

  # Categories whose P3 findings become notes, whatever their confidence.
  # P1/P2 findings still open threads. [] routes by confidence alone.
  # Category names are validated; spaces/underscores normalize to hyphens.
  # (list[str], default: [code-smell])
  review_note_categories: [code-smell]

  # Restrict AI processing to matching paths / rules (glob patterns).
  # Empty means "no filter". (list[str], default: [])
  include_paths: []
  exclude_paths: []
  include_rules: []
  exclude_rules: []

  # ── Output & apply behaviour ──────────────────────────────────
  # Set true to always run --fix in chk without the CLI flag.
  # (bool, default: false)
  default_fix: false

  # Auto-apply fixes without interactive review (use with caution).
  # (bool, default: false)
  auto_apply: false

  # Auto-apply deterministic style fixes (e.g. E501) in non-interactive/json
  # runs. (bool, default: true)
  auto_apply_safe_fixes: true

  # Preview mode: show AI fix suggestions without applying them.
  # (bool, default: false)
  dry_run: false

  # Interactive mode: validate immediately after each accepted group.
  # (bool, default: false)
  validate_after_group: false

  # Show token count and cost estimate in output. (bool, default: true)
  show_cost_estimate: true

  # Extra diagnostic logging for AI operations. (bool, default: false)
  verbose: false

  # Stream AI responses token-by-token in interactive mode.
  # (bool, default: false)
  stream: false

  # Post AI summaries and inline fix suggestions as PR review comments when
  # running in GitHub Actions. (bool, default: false)
  github_pr_comments: false

  # CI exit-code control: when true, an AI error (fail_on_ai_error) or an
  # unfixed/failed AI fix (fail_on_unfixed) contributes to a non-zero exit
  # code. (bool, default: false)
  fail_on_ai_error: false
  fail_on_unfixed: false

  # Lines of surrounding context sent to AI for fix generation.
  # (int 1–100, default: 15)
  context_lines: 15

  # Max lines above/below target for line-targeted fix search.
  # (int 1–50, default: 5)
  fix_search_radius: 5

  # ── Transcript logging ────────────────────────────────────────
  # Write secret-redacted raw provider requests/responses as NDJSON under
  # .lintro-cache/ai/transcripts/. Auth headers/API keys are never logged.
  # Also enabled by LINTRO_AI_TRANSCRIPT=1. (bool, default: false)
  transcript_logging: false

  # Maximum transcript files retained; older files are pruned when a new
  # transcript writer starts. (int >= 1, default: 10)
  transcript_retention: 10

  # ── Git checkpoints ───────────────────────────────────────────
  # Refs kept under refs/lintro/checkpoints/, this run included.
  # 0 keeps only the current run. (int >= 0, default: 10)
  checkpoint_retention: 10

  # Also checkpoint before `lintro format` mutates files.
  # (bool, default: false)
  checkpoint_fmt: false

  # ── Suggestion cache ──────────────────────────────────────────
  # Deduplicate identical fix requests across runs. (bool, default: false)
  enable_cache: false

  # Cache entry time-to-live, seconds. (int >= 60, default: 3600)
  cache_ttl: 3600

  # Max cached entries before eviction. (int >= 1, default: 1000)
  cache_max_entries: 1000

  # ── Provider-specific settings ────────────────────────────────
  # Knobs only one provider reads live under the provider that reads them,
  # never in the shared namespace above. See "Provider-specific settings".
  providers:
    anthropic:
      # Whether to pass "--bare" to the "claude" binary. "--bare" drops the
      # CLI's agentic tool surface but also disables OAuth session login, so
      # it only authenticates against an API key. "auto" sends it only when a
      # key is reachable (ANTHROPIC_API_KEY or an apiKeyHelper), so a
      # subscription login keeps working. Override per run with
      # LINTRO_CLI_BARE. (auto | always | never, default: auto)
      cli_bare: auto
    cursor:
      # Choosing provider: cursor grants workspace trust (passes "--trust" to
      # the agent CLI). Set false to restore the agent's interactive trust
      # prompt. (bool, default: true)
      trust_workspace: true
    # OpenAI reads no vendor-only setting today; the block is recognized so
    # a future one has a home.
    openai: {}

  # ── Advanced / trust (leave off unless you understand the risk) ──
  # Let the git-native (CLI transport) review path delegate diff retrieval to
  # the provider instead of embedding a redacted diff. Security risk: a
  # delegated diff bypasses lintro's secret-redaction choke point — see the
  # warning under "Data & Privacy". (bool, default: false)
  review_allow_unredacted_git_native: false
```

### Provider-specific settings

Settings every provider honours — `provider`, `transport`, `model`, `max_cost_usd`, the
budget and output knobs — stay at the top of the `ai:` block. A setting **only one
vendor understands** lives under that vendor instead:

```yaml
ai:
  provider: cursor
  transport: cli
  providers:
    cursor:
      trust_workspace: false
    anthropic:
      cli_bare: never
```

Each block is declared and validated by the provider's own plugin
(`lintro/ai/providers/<name>/config.py`), so switching providers never means re-reading
which top-level keys still apply. Two kinds of key you might get wrong are treated
differently, and the split is by **what** is unrecognized, not by which layer you wrote
it on:

- **An unknown field inside a block lintro knows** fails the config load on every layer,
  including `.lintro-config.yaml`. The message names the full path you wrote —
  `ai.providers.cursor.workspace_trust: Extra inputs are not permitted`. A vendor's own
  block is a closed set of settings, so a typo there means the setting you wanted is not
  applied, and failing loudly beats a silent default.
- **A block for a provider lintro does not know** is dropped from a config file with a
  warning naming it, matching how an unrecognized top-level `ai:` key is treated: a
  stale `providers.<vendor>` block must not break every run. On an **override**
  (`LINTRO_AI_PROVIDERS__…` or `--provider-option`) an unknown provider is a hard error
  instead, because an override typed for one invocation that silently does nothing is
  worse than one that stops the run.

An empty block means "this provider, all defaults": `cursor:` with nothing under it and
an empty `providers:` section are both accepted. Blocks for providers you are not using
are kept but not applied; `lintro config` shows only the selected provider's block and a
one-line count of the rest.

Nested settings resolve on exactly the same layers as the shared ones — **flag > env >
project config > user config > default** — and carry the same per-field provenance,
which `lintro config` prints in parentheses.

| Layer   | Spelling                                                                                                                                         |
| ------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| Flag    | `lintro review --provider-option trust_workspace=false` (repeatable; applies to the provider the run resolves to)                                |
| Env     | `LINTRO_AI_PROVIDERS__CURSOR__TRUST_WORKSPACE=false` — the prefix, the provider, and the field, upper-cased and joined by **double** underscores |
| Project | `ai.providers.cursor.trust_workspace` in `.lintro-config.yaml`                                                                                   |
| User    | the same key in the user-level `~/.lintro-config.yaml`, overridden per project                                                                   |

> **One exception — `LINTRO_CLI_BARE`.** The Anthropic CLI transport reads
> `LINTRO_CLI_BARE` itself, _after_ resolution, so it outranks every layer above for
> `ai.providers.anthropic.cli_bare` — config, `LINTRO_AI_PROVIDERS__ANTHROPIC__CLI_BARE`
> and `--provider-option cli_bare=…` alike. `lintro config` reports the resolved value
> and its provenance, which is therefore not the value the run uses when that variable
> is set. It predates the nested block
> ([#1838](https://github.com/lgtm-hq/py-lintro/issues/1838)); no other provider setting
> has a second path.

The available settings today:

| Setting           | Provider    | Values                      | Default |
| ----------------- | ----------- | --------------------------- | ------- |
| `trust_workspace` | `cursor`    | `true` / `false`            | `true`  |
| `cli_bare`        | `anthropic` | `auto` / `always` / `never` | `auto`  |

#### Migrating from the top-level spellings

Before this layout both settings sat on the flat `ai:` block. The old spellings are
still accepted **for one release** — they are mapped into the nested block and warned
about once per run, naming the new path — and are then removed
([#2464](https://github.com/lgtm-hq/py-lintro/issues/2464)). When both are present, the
nested value wins.

| Old                         | New                                   |
| --------------------------- | ------------------------------------- |
| `ai.cursor_trust_workspace` | `ai.providers.cursor.trust_workspace` |
| `ai.cli_bare`               | `ai.providers.anthropic.cli_bare`     |

### Cursor workspace trust

> **Note — `ai.providers.cursor.trust_workspace` grants workspace trust by default.**
>
> Choosing `provider: cursor` is the consent, so lintro passes `--trust` to the `agent`
> CLI by default rather than stalling on its interactive trust prompt. The residual risk
> is that review content is untrusted and prompt-injectable: a `lintro review --pr N`
> run embeds the diff of an arbitrary fork PR, and an injected instruction in that diff
> is then read by an agent operating with full workspace trust. Lintro redacts secrets
> and scans prompts for injection patterns, but neither is a guarantee. Set
> `trust_workspace: false` to restore the agent's interactive trust prompt if you want
> that posture; reviewing untrusted fork PRs with the Cursor provider is the case that
> most warrants it.

`ai.providers.cursor.trust_workspace` is the **only** default site for this flag:
`CursorProvider` takes it as a required argument, and the Cursor plugin always forwards
the resolved block value.

### Config Defaults for CLI Flags

If you always want `--fix` without typing it, set the default in config:

```yaml
ai:
  enabled: true
  transport: api
  default_fix: true # equivalent to always passing --fix
```

CLI flags always override config: passing `--fix` on the CLI turns it on even if
`default_fix: false`, and omitting it falls back to the config value.

### Providers

Choose `anthropic`, `cursor` or `openai` explicitly; then choose API or CLI transport.
For API calls, use the key variable in the table. CLI transport can use a supported
logged-in session or key: [check transport authentication](#transport-authentication)
and [the Anthropic --bare exception](#provider-specific-settings) before relying on a
session. The provider sections show credentials and configuration; prices, retired model
rules and source provenance follow them.

<!-- BEGIN SNAPSHOT: provider-table -->

| Provider  | Default model       | API key env         | Transports             | CLI binary |
| --------- | ------------------- | ------------------- | ---------------------- | ---------- |
| Anthropic | `claude-sonnet-4-6` | `ANTHROPIC_API_KEY` | `api` (default), `cli` | `claude`   |
| Cursor    | `auto`              | `CURSOR_API_KEY`    | `api`, `cli` (default) | `agent`    |
| OpenAI    | `gpt-4o`            | `OPENAI_API_KEY`    | `api` (default), `cli` | `codex`    |

<!-- END SNAPSHOT: provider-table -->

`(default)` marks the transport lintro documents and `lintro doctor` steers you to. It
is also the fallback for an omitted `ai.transport`: `api` for `anthropic` and `openai`,
`cli` for `cursor` (#2449). Cursor's `api` transport is opt-in: set `transport: api` and
install `lintro[cursor]` (#3253). Set `ai.transport` explicitly when enabling AI
features; `lintro doctor` rejects enabled features without it.

The three are peers: lintro picks none of them for you, and `ai.provider` has no
default. Sections are alphabetical.

#### [Anthropic](https://docs.anthropic.com/)

```bash
export ANTHROPIC_API_KEY=sk-ant-...
```

```yaml
ai:
  provider: anthropic
  transport: api # or cli
  # model: claude-sonnet-4-6  # provider default
```

See the [Anthropic API docs](https://docs.anthropic.com/en/api/) for model options and
pricing.

#### [Cursor](https://docs.cursor.com/en/cli/overview)

```bash
export CURSOR_API_KEY=...
```

```yaml
ai:
  provider: cursor
  transport: cli # default; or api with lintro[cursor]
  # model: auto  # provider default
```

`transport: cli` runs the `agent` binary. `transport: api` (#3253) runs the prompt
through Cursor's first-party [Python SDK](https://cursor.com/docs/sdk/python),
`cursor-sdk`, which authenticates with `CURSOR_API_KEY` alone and needs no `agent`
binary. It ships in its own opt-in extra, not in `ai`:

```bash
uv pip install 'lintro[cursor]'
```

The `cursor` extra is separate because `cursor-sdk` is a public beta published as wheels
only (macOS arm64/x64, manylinux2014 x64/aarch64, Windows x64; the sdist is a stub), and
each wheel bundles a ~55 MB native bridge. The package is proprietary (Cursor's
[Terms of Service](https://cursor.com/terms-of-service) apply; the wheel carries no
licence file) and the bundled bridge runtime includes a Statsig analytics bundle, so
Socket reports a licence-policy and a telemetry alert for it; both are accepted as
inherent to the vendor package by an org-level alert triage rule in the Socket dashboard
(scoped to the exact pinned `cursor-sdk` version and those two alert types, so every
version bump re-raises them for a fresh look at the licence; see #3253). The
`py-lintro-ai` image includes it. The API path is **inference-only**, like every `api`
transport: the diff is embedded in the prompt, the agent gets no tools (`tools=[]` plus
a deny list naming every documented tool), no cloud agent is used, and its working
directory is an empty temporary directory lintro creates — never the repository under
review — so a checkout's `.cursor/hooks.json`, rules and MCP config are not loaded.
Cursor hooks cannot be switched off by any SDK option, so hooks in your own `~/.cursor/`
still run. Each call waits at least 180 s (a floor over `ai.transports.api.timeout`,
which defaults to 60 s). The SDK has no output-token limit, so `max_tokens` is stated to
the model in the prompt, as on the CLI path, and `ai.api_base_url` is rejected: Cursor
has no endpoint override.

Cursor model prices are zero in the metadata; the provider describes subscription
billing. The recorded cost basis is resolved separately: this release resolves a
first-party SDK profile as `billed`, while a subscription CLI profile starts as
`unpriceable` and may finish as `list_price_shadow`. These labels are run provenance,
not a guarantee about your invoice. Review caps depend on the cap source and resolved
basis (`lintro/ai/review/cost_cap.py`, #2154):

- `--max-cost-usd` or `LINTRO_AI_MAX_COST_USD` — **enforced**. Operator intent for this
  run enforces on every cost basis, and `estimate_cost_with_floor` is what gives the
  budget a non-zero number to count against.
- `ai.max_cost_usd` in committed YAML — **display-only for review on `unpriceable` or
  `list_price_shadow` bases**; enforced on `billed`, `estimated` or `unknown` bases. A
  first-party Cursor SDK profile therefore takes the enforced branch in this frozen
  release. On the display-only branch, the review budget is uncapped and the figure is a
  shadow estimate, not a ceiling. This is the review path only: the AI lint sessions
  behind `lintro chk` / `fmt` build `CostBudget(max_cost_usd=ai_config.max_cost_usd)`
  unconditionally (`lintro/ai/orchestrator.py`), so a YAML cap does stop those, priced
  off the same fallback estimate.

#### [OpenAI](https://platform.openai.com/docs/)

```bash
export OPENAI_API_KEY=sk-...
```

```yaml
ai:
  provider: openai
  transport: api # or cli
  # model: gpt-4o  # provider default
```

See the [OpenAI API docs](https://platform.openai.com/docs/api-reference/) for model
options and pricing.

Prices are USD per million tokens, as lintro uses them for `ai.max_cost_usd` and the
reported `$` figures. A model priced at zero is billed elsewhere (the Cursor
subscription); `estimate_cost_with_floor` gives those calls a non-zero estimate so a
_flag or env_ cap can still stop the run. It does not make a committed YAML cap
enforceable on an `unpriceable` transport — see the [Cursor cost-basis policy](#cursor).

<!-- BEGIN SNAPSHOT: model-pricing-table -->

| Provider  | Model                       | Input  | Output |
| --------- | --------------------------- | ------ | ------ |
| Anthropic | `claude-sonnet-4-6`         | $3.00  | $15.00 |
| Anthropic | `claude-sonnet-5-5`         | $2.00  | $10.00 |
| Anthropic | `claude-haiku-4-5-20251001` | $0.80  | $4.00  |
| Anthropic | `claude-opus-4-8`           | $5.00  | $25.00 |
| Cursor    | `auto`                      | $0.00  | $0.00  |
| Cursor    | `gpt-5.3-codex-fast`        | $0.00  | $0.00  |
| OpenAI    | `gpt-4o`                    | $2.50  | $10.00 |
| OpenAI    | `gpt-4o-mini`               | $0.15  | $0.60  |
| OpenAI    | `gpt-4-turbo`               | $10.00 | $30.00 |
| OpenAI    | `o1`                        | $15.00 | $60.00 |
| OpenAI    | `o1-mini`                   | $1.10  | $4.40  |

<!-- END SNAPSHOT: model-pricing-table -->

A model its vendor has retired is refused rather than priced. Each provider's metadata
keeps the ids it once registered and the vendor has since retired, with the retirement
date and the replacement the vendor's deprecations page lists. The refusal applies only
when that provider is the one selected: the same string sent through `openai` to an
OpenAI-compatible endpoint is not refused.

Naming a retired id in `ai.model` or `ai.fallback_models`, `LINTRO_AI_MODEL`, or
`--model` fails validation before any request. `lintro check` and `lintro review` stop
with the error. `lintro config` prints it in place of the AI section, and
`lintro doctor` reports it as a failed `ai.config` check, prints the rest of its report,
and exits non-zero:

```text
invalid AI configuration: ai.model: 'claude-opus-4-20250514' was retired by Anthropic on 2026-06-15 and requests to it fail; use 'claude-opus-4-8' instead
```

A custom review agent whose `model:` is retired stops `lintro review` while it prepares,
before any review call. Code that calls lintro's Python API with a model or fallback
chain that skipped validation is refused at the provider factory and before the first
attempt of the fallback chain, with the same replacement named.

<!-- BEGIN SNAPSHOT: retired-models-table -->

| Provider  | Retired model              | Retired on | Replacement         |
| --------- | -------------------------- | ---------- | ------------------- |
| Anthropic | `claude-sonnet-4-20250514` | 2026-06-15 | `claude-sonnet-5-5` |
| Anthropic | `claude-opus-4-20250514`   | 2026-06-15 | `claude-opus-4-8`   |

<!-- END SNAPSHOT: retired-models-table -->

Every provider fact on this page — defaults, transports, the API-key variable, the CLI
binary and the per-model prices — is declared once, in that provider's plugin metadata
(`lintro/ai/providers/<name>/metadata.py`), and read everywhere else through
`lintro.ai.registry`. The default and pricing tables are snapshots of that metadata,
asserted cell by cell by `tests/unit/ai/providers/test_docs_provider_table.py`, so they
cannot drift from the code. There is no code generator, so updating them is two steps:
change the metadata, then run that test and paste the SNAPSHOT block it prints between
the markers. CI runs the same test, so a metadata change without the paste-back fails
the build. The same test also asserts the retired-model table against the metadata.

#### Measuring a provider choice

Provider and model choice changes what a review finds. The offline eval in
[`evals/review-efficacy/`](https://github.com/lgtm-hq/py-lintro/tree/main/evals/review-efficacy)
runs the same corpus through every `(provider, model, transport)` config N times and
reports each config's run-to-run noise floor, the cross-config finding and verdict
agreement, and precision/recall against labeled findings. It is not part of the test
suite and it spends real inference money behind a confirmation flag. The directory is
pruned from the published distributions, so running it needs a repository checkout.

## Transports

Lintro reaches a provider one of two ways, selected by `ai.transport`:

- **`api`** — the provider's Python SDK over HTTPS. Requires the `ai` extra (the
  `cursor` extra for Cursor).
- **`cli`** — a subprocess call to a locally installed agent binary (`claude`, `codex`,
  Cursor's `agent`).

Timeouts, cost caps, failure vocabulary, and the meaning of reported `$` figures are
**transport-scoped** — see [AI review transports](ai-review-transports.md) for the
decision table and `ai.transports.*` profiles (#1923).

`ai.transport` is unset by default in configuration. Set it explicitly whenever
`ai.lint` or `ai.review` is enabled. Omitting it is always a `lintro doctor`
incompatibility, but the run still works: each provider plugin falls back to the
transport it documents — `api` for `anthropic` and `openai`, `cli` for `cursor` (#2449).
That fallback exists for backward compatibility — legacy configs that set only
`ai.enabled: true` (which implicitly switches `lint` and `review` on) rely on it — and
is not something to depend on in new config.

All three providers support both transports. Cursor's `api` transport needs the
`lintro[cursor]` extra rather than `lintro[ai]`.

```yaml
ai:
  enabled: true
  review: true
  provider: anthropic
  transport: api # or "cli"
```

### Bounded CLI calls

On the `cli` transport every provider call is a whole agentic session, so lintro bounds
each one (#2685): the agent gets a read-only tool surface and a turn limit, declared per
provider in its metadata.

| Provider    | Read-only tools                     | Turn limit                       |
| ----------- | ----------------------------------- | -------------------------------- |
| `anthropic` | `--tools Read,Grep,Glob` (required) | `--max-turns N` (sent; backstop) |
| `openai`    | `--sandbox read-only` (always)      | none: `codex exec` has no flag   |
| `cursor`    | `--mode ask` (always)               | none: `agent` has no flag        |

The `api` transport has no agentic session to bound, with one exception: Cursor's SDK
runs an agent even for a single prompt, so lintro bounds it the same way.

| Provider (`api`) | Read-only tools                                            | Turn limit                      |
| ---------------- | ---------------------------------------------------------- | ------------------------------- |
| `cursor`         | tools disabled (`tools=[]` + deny list), empty tempdir cwd | none: the SDK has no turn limit |

The limit comes from the call's kind: 12 turns for review-type calls (each chunk's main
call and its schema-recovery retry, the per-PR question pass, the depth-3 pass, the
synthesis pass and custom review agents), 1 for the summary and fix calls.
`ai.transports.cli.max_turns` (int >= 1, default unset) overrides every kind. The two
Claude flags differ in kind. `--tools` is a security bound and fails closed: it is a
required contract flag sent on every call, and a binary whose `--help` does not
advertise it is refused before any review session starts, with the upgrade hint, because
prompt-injected repository content must never reach a writable tool; an unreadable
`--help` is refused the same way, and the liveness probe (`lintro doctor`) reports such
a binary as incompatible rather than live. `--max-turns` is a time bound: accepted by
Claude Code 2.x in print mode but not listed by its `--help`, so it is sent without the
help gate; a binary that rejects it triggers the usual unknown-option backstop (the call
is retried once without the flag and the loss is logged), and the Tier 1 contract check
reports it as unadvertised while the Tier 2 live probe proves acceptance. The turn limit
is set by lintro's call layer for every call kind; a caller that drives a provider
directly without it gets a read-only but turn-unlimited call.

A Claude call that spends its whole turn budget without answering (envelope subtype
`error_max_turns`, or an error envelope whose `num_turns` reached the limit sent) raises
a turn-limit error that the retry loop never repeats. The chunk pass retries it once
**single-shot** (#2731): the same turn limit, but the generated questions are left out
of the prompt and the agent gets no tools, so it answers from the diff, the context
section and the rubric in one turn instead of re-reading the files the questions name. A
second limit records a `turn_limit_reached` coverage degradation, the chunk's files are
left unreviewed for a later round, and the run is reported as a partial finding set with
the reason in run details. A run whose **every** chunk ends that way reviewed nothing:
it skips the synthesis narrative (there is no diff anyone read to summarise), is
reported as a stopped run with the reason
`no file reviewed: every chunk hit its per-call turn limit`, and exits 1 like a P1 does.
The review prompt also states what the working tree the agent can read holds, from the
context's `checkout`: the change itself for a branch or uncommitted review (disk is
post-change), the base ref when that is honestly what a checkout holds (disk is
pre-change), or a request to check when it is not known; the diff is always
authoritative.

**A `--pr` review reads the pull request's head, never the tree the command runs in**
(#2733). Before the first provider call lintro fetches `refs/pull/<n>/head` into a
private ref, verifies it is the head `gh` reported, and checks it out in a temporary
worktree in your private cache (`<user cache>/lintro/pr-heads/<repo key>/`, see below);
that worktree is the working directory of every CLI call of the run (the question pass,
each chunk, the synthesis and verification passes) and is removed when the run ends —
completed, stopped by a cost cap or a `SIGTERM`, or failed. A worktree a killed process
left behind is pruned by the next run. So a corpus replay of a merged PR from a moved-on
`main` no longer lets the agent read today's code and cite lines the PR never had
(#2732), and the "working tree side not determined" instruction is gone for `--pr`. When
the command does not run inside a clone of the repository (or the head cannot be fetched
and the checkout is neither end of the range), the run has **no tree**: every CLI call
runs in an empty temporary repository and without tools (the diff is always embedded,
never delegated to `git diff`), the prompt says so, and the run records a
`no_tree_for_agent` narrative degradation. The ambient checkout is never the fallback,
whatever commit it is at: a matching commit says nothing about uncommitted edits. The
worktree cache lives outside every working tree of the repository (#3759):
`$LINTRO_PR_HEAD_CACHE_DIR` when set, else `~/Library/Caches` on macOS, `%LOCALAPPDATA%`
on Windows, or `$XDG_CACHE_HOME` / `~/.cache`, under
`lintro/pr-heads/<hash of the git directory>/`. The Cursor CLI reads rules and
instruction files from its working directory and every ancestor, so a tree nested in a
clone that is checked out on the pull request would hand it the files the mask keeps
out. The directories lintro creates there are private (`0700`), owned by you and never
symlinks. An existing one that someone else owns or that group or others can write to is
refused, never tightened, since files could already be planted in it; lintro moves on to
the next base. So is a base with an unsafe ancestor: one inside any git checkout, or one
that someone other than you or root owns or that group or others can write to, such as
`/tmp`, where anyone could plant an `AGENTS.md` the Cursor CLI would read. A base inside
a working tree of the repository, such as an override that points into the clone or a
clone that sits where lintro's directory would go, is skipped for the platform cache
before anything is created or changed there. The empty no-tree repository goes through
the same check and lives in the same private cache. When no base is outside the clone,
the head has no tree, and a run that needs the empty workspace is refused
(`pr-workspace-unsafe`, exit 2) rather than placed in the clone or a shared temporary
directory. The prune only removes the `<pr>-<oid>-<pid>` entries lintro wrote whose
owning process no longer holds its lock, so concurrent reviews on one clone keep their
trees.

#### Agent CLI isolation on `--pr` reviews

The head worktree is pull-request content, read as data: lintro runs nothing from it. It
is also the agent CLI's working directory, and each CLI would otherwise load project
configuration from there, so anyone who can open the pull request could steer the
reviewer through a `CLAUDE.md` or `AGENTS.md`, or plant hooks and MCP servers that run
commands where the review's credentials live (#2925). Two layers keep that configuration
from the agent, and every `--pr` run prints which one it had before any model runs.

**The masked head (#3759).** The head is checked out with its agent configuration left
off disk. Any path with a component that names `.cursor/`, `.cursorrules`,
`.cursorignore`, `.cursorindexingignore`, `.agents/`, `.codex/`, `.claude/`, `.grok/`,
`.mcp.json`, `AGENTS.md`, `AGENTS.override.md`, `CLAUDE.md` or `CLAUDE.local.md` is
masked, at any depth. Names are compared the way a case-insensitive or normalising
filesystem would compare them: case, Unicode compatibility forms, the code points HFS+
ignores, trailing dots and spaces, and NTFS stream suffixes all fold. Lintro creates the
worktree with `--no-checkout`, `core.hooksPath=/dev/null` and `core.fsmonitor=false`, so
no repository hook or filesystem monitor runs, and marks the masked paths skip-worktree.
Everything else is written from raw git objects (`git cat-file --batch`), never
`checkout-index`, so no smudge, clean or process filter that your git config names for a
`.gitattributes` entry runs either, and lintro runs no `git status` in the tree. Regular
files are written first, exclusively, then symlinks. Symlinks whose target is absolute,
leaves the tree, or lands on a masked path are left off disk the same way, and so is a
link that only reaches such a link. The last step is a walk of the tree that refuses the
mask if any masked name or escaping link is still there, or if a directory cannot be
read. `git status` stays clean, every other file reads as usual, and masked files still
read as git objects (`git show HEAD:AGENTS.md`). The review prompt's diff comes from
GitHub or git objects, never this tree, so a change to a masked file is still reviewed
as text.

**The CLI's own switches (#2925).** When a `--pr` run checked out the PR head
(`ReviewCheckout.HEAD` with a head worktree), every provider call is marked as running
in an untrusted directory:

| CLI              | On a `--pr` head worktree                                                   | Isolation status   |
| ---------------- | --------------------------------------------------------------------------- | ------------------ |
| `claude`         | `--setting-sources user --strict-mcp-config`, on the masked head            | `cli-enforced`     |
| `codex exec`     | `-c project_doc_max_bytes=0` on the masked head; your `config.toml` applies | `workspace-masked` |
| `agent` (Cursor) | unchanged argv (no switch exists) on the masked head                        | `workspace-masked` |
| Cursor API       | inference only, in an empty directory: not an agent CLI                     | none               |
| any              | the head could not be masked and `--allow-unisolated-cli` was passed        | `unisolated`       |

Branch and `--uncommitted` reviews run in your own checkout and are unchanged: your
project configuration loads as before. That includes a branch review whose checkout is
the head of its range: only a `--pr` head worktree is masked and isolated.

**What the run shows.** Before any provider is built, the terminal prints
`Agent CLI isolation: <status>` with what it means and how many paths were masked; the
line is printed, not logged, so it shows at the default log level. When the pull request
adds or changes agent configuration (a hook, rule, skill, instruction or MCP file) the
run also warns and names the files. That check reads the pull request's full file list,
deterministically, before path filters narrow it: the warning says whether the files are
off the agent's workspace or, on a head checked out in full, on it, and names any that a
path filter or `ai.exclude_paths` kept out of the review. It changes nothing about
review depth. `--output json` carries the same facts as `metadata.cli_isolation` and
`metadata.agent_config_changes`.

**When the run is refused.** `--allow-unisolated-cli` exists only on the command line.
No config key or environment variable sets it, because a pull request can change the
config. Without it, two cases end the review with exit code 2 before any model runs:

- The head could not be masked (`pr-head-unmasked`): a git step failed, or the final
  walk found a masked name on disk. With the flag, the head is checked out in full and
  the status is `unisolated` (for Claude, still `cli-enforced`). Codex then also gets
  `--ignore-user-config`, as before #3759.
- The Cursor CLI on a head not positively known to be the base repository's own
  (`pr-head-unisolated`): a fork, or a head of unknown origin, where GitHub's
  `headRepository` is missing, null or incomplete. Cursor cannot switch project hooks
  off, so the mask is its only layer, and the mask is a list of the paths Cursor is
  known to read. A fork's author needs no write access to the repository, so that is not
  enough by default. The check runs on the empty worktree, before any file of the head
  is written. With the flag the run proceeds and says what protects it. A
  same-repository pull request (a complete head repository equal, ignoring case, to the
  `--repo` / `GITHUB_REPOSITORY` you named) needs no flag, and neither does Cursor's API
  transport.

- **Claude.** Both flags are required on these calls. A `claude` binary whose `--help`
  does not list them is refused before any session starts, as for `--tools`, rather than
  having a flag dropped. So is a binary older than 2.1.211 or whose version cannot be
  read: before 2.1.211, path-scoped and nested `.claude/rules/` files still loaded on
  demand with project settings excluded. The floor applies to these calls only. `--bare`
  is still decided by `ai.providers.anthropic.cli_bare`, and an `apiKeyHelper` that only
  the head's project settings declare no longer counts as an API key, so a pull request
  cannot switch `--bare` on. An OAuth session (`LINTRO_CLI_BARE=never`, #1838) keeps
  working because user settings still load. Verified against claude 2.1.318 and 2.1.347
  with a planted head tree.
- **Codex.** `project_doc_max_bytes=0` stops the `AGENTS.md` read. codex loads a project
  `.codex/config.toml` (instructions, MCP servers, hooks) for a trusted project, and
  resolves a linked worktree's trust to the clone it belongs to. It also discovers
  repository skills under `.agents/skills/` whatever the config says, and has no switch
  that turns them off. On the masked head neither directory exists, so lintro no longer
  sends `--ignore-user-config`, and your own `$CODEX_HOME/config.toml` (a custom
  `model_provider`, proxy settings, profiles) applies to `--pr` reviews again. Verified
  against codex 0.159.2 and 0.177.4 in a worktree of a trusted clone with a planted
  head. On the full head without the flag, the head's `developer_instructions` and both
  planted skills (one spelled `.Agents/`) reached the model, and its MCP server started.
  With `--ignore-user-config` the skills still did. On the masked head without the flag,
  none of them did, and the file under review still read normally.
- **Cursor.** The `agent` CLI loads the workspace's rules, `AGENTS.md` / `CLAUDE.md` and
  project hooks files (`.cursor/hooks.json`, `.claude/settings.json`), and skills and
  agents under `.grok/`, and offers no option to skip them. All of those are masked. It
  also looks for rules and instruction files in every ancestor of the workspace, which
  is why the head lives in your private cache rather than inside the clone. Withholding
  `--trust` would not help: under `--print` an untrusted workspace refuses to run.
  Lintro never sends `--approve-mcps`. The residual risk is a configuration path Cursor
  starts reading that the mask does not yet list, which is why fork and unknown-origin
  pull requests need the opt-in. A live run of the Cursor CLI on a planted head has not
  been recorded yet.

```yaml
ai:
  transports:
    cli:
      max_turns: 12 # optional; default is per call kind (12 review, 1 summary/fix)
```

Both `lintro check` and `lintro review` accept `--transport api|cli` to override the
config for a single invocation. `lintro review` also accepts `--provider`, `--model`,
`--review/--no-review`, `--max-cost-usd`, and the repeatable
`--provider-option NAME=VALUE` for one `ai.providers.<provider>.<field>` setting.
Environment variables (`LINTRO_AI_PROVIDER`, `LINTRO_AI_MODEL`, `LINTRO_AI_TRANSPORT`,
`LINTRO_AI_ENABLED`, `LINTRO_AI_REVIEW`, `LINTRO_AI_MAX_COST_USD`,
`LINTRO_AI_REVIEW_PR_BUDGET_USD`, and `LINTRO_AI_PROVIDERS__<PROVIDER>__<FIELD>`) apply
to every AI surface and lose to CLI flags. There is no `--enabled` flag.

### Invocation overrides

Resolution order for `provider`, `model`, `transport`, `enabled`, `review`,
`max_cost_usd`, and every `ai.providers.<provider>.<field>` setting is:

```text
CLI flag > environment variable > .lintro-config.yaml > user ~/.lintro-config.yaml > built-in default
```

One resolver produces all of it, so nested provider settings carry the same per-field
provenance the shared ones do — see "Provider-specific settings".

Overlays replace the active transport profile's cost cap
(`ai.transports.api.max_cost_usd` / `ai.transports.cli.max_cost_usd_advisory`) as well
as the legacy `ai.max_cost_usd` scalar.

| Variable / flag                                           | Overrides                 | Notes                                                                                                             |
| --------------------------------------------------------- | ------------------------- | ----------------------------------------------------------------------------------------------------------------- |
| `LINTRO_AI_PROVIDER` / `lintro review --provider`         | `ai.provider`             | `anthropic`, `openai`, or `cursor`                                                                                |
| `LINTRO_AI_MODEL` / `lintro review --model`               | `ai.model`                | any model id; empty env falls through                                                                             |
| `LINTRO_AI_TRANSPORT` / `--transport`                     | `ai.transport`            | `api` or `cli`                                                                                                    |
| `LINTRO_AI_ENABLED`                                       | `ai.enabled`              | `1`/`0`/`true`/`false`. `=1` does not turn on `ai.review` or `ai.lint`. No `--enabled` flag.                      |
| `LINTRO_AI_REVIEW` / `lintro review --review/--no-review` | `ai.review`               | `1`/`0`/`true`/`false`. The master `ai.enabled` switch must also be on.                                           |
| `LINTRO_AI_MAX_COST_USD` / `lintro review --max-cost-usd` | `ai.max_cost_usd`         | USD cap. Overlay `uncapped` lifts. Overlay `0` is rejected (YAML `0` is $0).                                      |
| `LINTRO_AI_REVIEW_PR_BUDGET_USD` (env only)               | `ai.review_pr_budget_usd` | Per-PR review budget (#2796). Same grammar as `LINTRO_AI_MAX_COST_USD`: positive USD or `uncapped`; `0` rejected. |

> **Do not copy a cost cap between the two surfaces.** `0` means different things in
> YAML and in an overlay: `ai.max_cost_usd: 0` is a real $0 cap that stops the run on
> the first budgeted call, while `LINTRO_AI_MAX_COST_USD=0` / `--max-cost-usd 0` is
> rejected as ambiguous. Overlay `uncapped` lifts the ceiling outright; YAML `null` (or
> omitting the key) only clears the legacy scalar; a transport-profile cap
> (`ai.transports.api.max_cost_usd` or `ai.transports.cli.max_cost_usd_advisory`) still
> applies.

Unset variables are absent (fall through). Invalid values fail at resolution with a
message naming the variable and the accepted values — they never silently use the config
default. Review output annotates each resolved field with its source
(`provider: cursor (env)`, `Max cost: uncapped (env)`).

```bash
# Try Cursor locally without dirtying .lintro-config.yaml
LINTRO_AI_PROVIDER=cursor LINTRO_AI_TRANSPORT=cli lintro review --uncommitted

# Same thing with flags (flags win if both are set)
lintro review --uncommitted --provider cursor --model cursor-grok-4.6-high --transport cli

# Run without a cost cap (`uncapped`; overlay `0` is an error)
LINTRO_AI_MAX_COST_USD=uncapped lintro review --uncommitted
lintro review --uncommitted --max-cost-usd uncapped

# Kill switch for this environment
LINTRO_AI_ENABLED=0 lintro check .

# Enable diff review without changing the committed config
LINTRO_AI_ENABLED=1 LINTRO_AI_REVIEW=1 lintro review --uncommitted
```

### Transport authentication

**Every transport needs a credential of its own — CLI transport is not
credential-free.**

| Provider    | Transport | Credential                                                        |
| ----------- | --------- | ----------------------------------------------------------------- |
| `anthropic` | `api`     | `ANTHROPIC_API_KEY`                                               |
| `anthropic` | `cli`     | `claude` login session, `ANTHROPIC_API_KEY`, or an `apiKeyHelper` |
| `openai`    | `api`     | `OPENAI_API_KEY`                                                  |
| `openai`    | `cli`     | `codex login` session (`~/.codex/auth.json`) or `CODEX_API_KEY`   |
| `cursor`    | `api`     | `CURSOR_API_KEY` (needs `lintro[cursor]`)                         |
| `cursor`    | `cli`     | `agent login` session or `CURSOR_API_KEY`                         |

`ai.api_key_env` overrides the API-transport variable name if you keep the key somewhere
else.

> **Anthropic `--transport cli` and the `--bare` flag.**
>
> `claude --bare` runs the CLI without its agentic tool surface, but it also disables
> OAuth session login — in bare mode the binary authenticates only against an API key.
> Lintro therefore chooses the flag per invocation (`ai.providers.anthropic.cli_bare`,
> default `auto`):
>
> - An API key is reachable (`ANTHROPIC_API_KEY` is set, or a Claude Code settings file
>   declares an `apiKeyHelper`) → lintro sends `--bare`, and the call bills that key
>   exactly like `--transport api`.
> - No API key is reachable → lintro omits `--bare`, and the call uses your `claude`
>   login session, billed to that subscription.
>
> Force either mode explicitly with `ai.providers.anthropic.cli_bare: always|never` in
> config, or with the `LINTRO_CLI_BARE=always|never` environment variable (the
> environment wins). Codex and Cursor are unaffected — both accept a CLI login session.
> See [#1838](https://github.com/lgtm-hq/py-lintro/issues/1838).

### Failures are visible, never a green no-op

A missing, rejected, or depleted credential is reported, not swallowed. Lintro walks a
`presence → liveness → invoke` chain, and each step's failure short-circuits to a
**visible** skip or failure:

- **Presence** — is the SDK importable, the binary on `PATH`, the key variable set?
- **Liveness** — under `api`, a minimal one-token real call, because a valid key with a
  depleted balance authenticates and lists models but cannot serve a review. Under
  `cli`, presence plus the free `--version` / `--help` capability gate (no quota spent,
  so the result is reported as unverified quota).
- **Invoke** — an auth or quota error at call time is classified through the same
  taxonomy: `auth_failed`, `no_quota`, `rate_limited`, `unreachable`,
  `incompatible_cli`, `missing_credential`.

Probe it directly:

```bash
lintro doctor              # presence checks (free)
lintro doctor --ai-liveness # adds the liveness probe (one minimal API call on `api`)
```

`lintro review` distinguishes the two red states by exit code, so a wrapper can never
mistake one for the other:

| Exit | Meaning                                                                                                                                            |
| ---- | -------------------------------------------------------------------------------------------------------------------------------------------------- |
| `0`  | A review was produced (clean, or findings below P1), or an explicit no-changes skip                                                                |
| `1`  | A review was produced and contains P1 findings, reviewed no file, or left files unread over `ai.cli_max_diff_bytes`                                |
| `2`  | **No review was produced** — missing/dead credential, depleted balance, unreachable provider, context collection failure, or a lintro-side failure |

Context collection failures use `error.kind: context_unavailable` and an additive
`error.code` carrying the stable `ReviewContextErrorCode` (for example
`gh-command-failed` or `diff-desync`). The message retains the command and cause. This
kind is neither provider-unavailable nor eligible for provider fallback. Other error
kinds are `auth_failed`, `insufficient_credits`, `quota_exceeded`, `rate_limited`,
`context_length`, `server_error`, `timeout`, `invalid_response`, `provider_unavailable`,
and `unknown`.

An empty diff or an intentionally excluded selection exits 0 with
`{"outcome":"no_changes","review_ran":false,"detail":"No reviewable changes, no review ran.","skipped_files":[]}`.
Excluded files are listed with reasons. The one exception to exit 0: when only generated
files were left out and an earlier round left an open P1, the envelope adds `open_p1`
and the command exits 1. This is no claim of clean coverage: no review state is written,
round advanced, or prior finding resolved. With `--post`, recoverable stored findings
are re-rendered with the skip note. With no sticky comment at all, a short notice lists
the files left out and why; an empty diff has nothing to list and posts nothing. A board
whose state cannot be recovered is left untouched. After a successful board write, or a
skip without recoverable state, separate latest-failure notices are removed (cleanup is
best-effort). A missing or unparseable raw PR diff when GitHub reports changed files is
an error (exit 2), even if filters would exclude everything.

Under `--post`, failures re-render a recoverable board with a banner. If finished state
cannot be recovered, an existing findings board stays unchanged and a separate
latest-attempt failure notice is upserted, including the cause and head commit when
known. A confirmed missing sticky gets an error-only page; a recognized error-only page
is updated in place. Failed comment listing writes nothing to the PR. Successful board
writes remove all listed notices even if inline posting fails. Recoverable error and
skip re-renders clear notices only after the board write succeeds; a skip without
recoverable state also attempts cleanup. Refused notice edits leave the existing notice
in place without creating a replacement; duplicate notices are removed best-effort. See
[GitHub integration](github-integration.md) for the older banner limitation when state
becomes unavailable.

### CLI compatibility floors

Each CLI transport declares a **minimum supported version** of the agent binary. These
are _known-incompatible-below_ floors, not known-good pins: a binary below the floor
predates the flag surface lintro drives, so lintro fails with an actionable upgrade hint
instead of a confusing runtime error.

| Provider    | Binary   | Minimum version | Upgrade                                           |
| ----------- | -------- | --------------- | ------------------------------------------------- |
| `anthropic` | `claude` | `2.0.0`         | `npm install -g @anthropic-ai/claude-code@latest` |
| `openai`    | `codex`  | `0.20.0`        | `npm install -g @openai/codex@latest`             |
| `cursor`    | `agent`  | `2025.1.1`      | `curl https://cursor.com/install -fsS \| bash`    |

Source of truth: `lintro/ai/providers/cli_contracts.py`.

Above the floor, lintro tolerates flag-surface drift with a three-part guard:

1. **Version floor** — refuse binaries known to be too old.
2. **Proactive gate** — optional flags (`--json-schema-name`, `--resume`,
   `--output-schema`, `--trust`) are checked against the binary's `--help` before being
   sent, and simply dropped when unsupported. Only their extra capability is lost.
3. **Reactive backstop** — a call that still fails with `unknown option` drops the
   offending optional flag and retries.

Required flags are not gated — dropping them would degrade a review silently. Instead,
CI's contract tests assert the installed binaries still advertise them, so drift breaks
CI rather than a user's review.

### Transports in CI

Both transports need their credential injected explicitly; nothing is inherited from a
developer's login.

- **Fork PRs cannot read secrets.** GitHub withholds repository secrets from
  `pull_request` runs originating in a fork, so any AI job must either skip on forks or
  degrade to a visible skip. Lintro's own `ai-review.yml` requires
  `head.repo.full_name == github.repository`, so the keyed job never runs for a fork.
- **Never default an unset secret.** Forwarding `${{ secrets.X }}` unset lets the run
  report a visible skip naming the missing credential; substituting a placeholder turns
  it into a false pass.
- **Trusted install.** Lintro installs itself from the commit that supplied the workflow
  (`github.workflow_sha`: the tip of the PR's base branch, or the default branch on a
  comment-triggered run) before the step that holds the provider credential, so
  PR-controlled code never executes with the secret in scope. The PR is reviewed as data
  (the diff is fetched through the GitHub API).
- **A subscription works in CI, on the `cli` transport.** Lintro's own `ai-review.yml`
  runs `ai.transport: cli` against a version-pinned `claude` CLI
  (`npm install -g @anthropic-ai/claude-code@<pin>`) authenticated by a
  `CLAUDE_CODE_OAUTH_TOKEN` secret — no API key involved. Two things make that work:
  keep `ANTHROPIC_API_KEY` **out** of the step env, and set `LINTRO_CLI_BARE: never`,
  because `--bare` disables OAuth session login (see
  [authentication and `--bare` guidance](#transport-authentication)). Set
  `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` and `DISABLE_AUTOUPDATER=1` to keep the
  binary's egress and version predictable under an egress allowlist.
- **Lanes, selected by one variable (ADR-0011).** Where the review goes is a named row
  in the committed manifest `scripts/ci/ai_review_lanes.json`. The repository variable
  `LINTRO_AI_PROVIDER` picks the row by id and `LINTRO_AI_MODEL` overrides its default
  model; no variable supplies an endpoint, a credential binding or an egress host. The
  declared rows are `anthropic` (the Claude subscription, the default), `openai` (the
  Codex ChatGPT-plan session, decoded from the `CODEX_AUTH_JSON` secret into
  `~/.codex/auth.json` for the attempt; `CODEX_API_KEY` is metered API billing, not the
  subscription), `cursor`, `zai` and `kimi` (two declared gateways). A secret-free job
  resolves the chain, the review job's egress and credentials follow from it, and the
  wrapper refuses a competing credential or an override that names another host. See
  `docs/ai-review-transports.md` for the binding rules.
- **Diff-review caps depend on source and cost basis.** Flag and environment caps
  enforce on every recorded basis. Committed configuration caps enforce on `billed`,
  `estimated` and `unknown`; they are advisory/display-only on `unpriceable` and
  `list_price_shadow`. Transport-profile caps resolve through the same source/basis
  policy; CLI transport alone does not make a cap advisory. Effective credentials and
  provider metadata determine accounting provenance; neither a subscription estimate nor
  the `billed` label proves an invoice. A cap serializes chunk reviews, but an in-flight
  call can overshoot it. Local orchestration does not impose a provider-side billing
  ceiling. MCP requests can only lower the server's resolved cap. AI lint sessions use
  their own budget construction; do not apply this diff-review policy universally.
- **Two tiers of contract testing.** The flag-surface tier runs `--version` / `--help`
  only — no credential, no quota — on every PR, alongside the recorded-output replay
  fixtures that catch CLI parser drift for free. The real-invocation tier spends quota
  and is **manual only** (`workflow_dispatch`), gated behind the free tier; the weekly
  live provider signal is the API smoke instead (#2600, see
  `docs/ai-review-transports.md`).

Security notes: provider API keys are secrets — store them in the repository/org secret
store (or a local shell profile), never in `.lintro-config.yaml`, which only names the
_variable_ through `ai.api_key_env`. A key with billing attached should be scoped and
rotatable; `lintro doctor --ai-liveness` is the cheap way to confirm a rotation took
effect.

## Environment Support

AI output adapts to the environment:

| Environment    | Rendering                                |
| -------------- | ---------------------------------------- |
| Terminal       | Rich Panels with color and structure     |
| GitHub Actions | `::group::` / `::endgroup::` collapsible |
| Markdown       | `<details>` / `</details>` collapsible   |
| JSON           | `ai_summary` and `metadata` fields       |

### JSON Output

When using `--output-format json`, AI data is included in the output.

> **Note:** the per-tool key is `metadata`. It is deliberately not named `ai_metadata`
> because it is not AI-specific: osv-scanner writes its suppression classifications
> there with AI fully disabled. The old `ai_metadata` key was removed after its
> deprecation cycle — consumers must read `metadata`.

```json
{
  "results": [
    {
      "tool": "ruff",
      "issues": [...],
      "metadata": {
        "summary": {
          "overview": "Code quality assessment...",
          "key_patterns": ["Pattern 1", "Pattern 2"],
          "priority_actions": ["Action 1", "Action 2"],
          "estimated_effort": "20-30 minutes"
        },
        "fix_suggestions": [...]
      }
    }
  ],
  "summary": {...},
  "ai_summary": {
    "overview": "Code quality assessment...",
    "key_patterns": ["Pattern 1", "Pattern 2"],
    "priority_actions": ["Action 1", "Action 2"],
    "estimated_effort": "20-30 minutes"
  }
}
```

### GitHub Actions

In CI, AI summary appears as a collapsible group in the workflow log. No special
configuration needed — Lintro auto-detects `GITHUB_ACTIONS=true`.

## Cost Control

### Estimated Costs

No fixed call count or price is guaranteed. Provider, model, input size, retries,
caching and optional fix requests affect usage. Local estimates are not provider
invoices; inspect the recorded cost basis and your provider account.

### Reducing Costs

1. **Limits** — `max_fix_attempts` bounds fix attempts, not every provider request.
2. **Opt-in flags** — `--fix` is opt-in; a configured AI lint session requests a
   summary; retries can add calls
3. **Cost display** — `show_cost_estimate: true` shows token usage and estimated cost.
   Fix displays and interactive review label these as **Suggestion estimates**: they sum
   only the suggestions shown, rather than complete session spend. Charges from
   discarded responses, batch fallback, filtered suggestions, or refinement may be
   absent from these totals. Cache hits and unreported usage keep their existing zero
   values and omit the estimate line; an absent line does not establish that the session
   was free.

### Disabling AI

```yaml
ai:
  enabled: false # disables all AI features
```

Use `ai.enabled: false` to disable all AI features. The `ai.lint` and `ai.review`
switches control individual features when AI is enabled.

Installing the base package does not disable AI or remove dependencies already
installed. Extras supply SDK dependencies; CLI transports can use installed,
authenticated agent binaries without those SDK extras.

## Retry and Error Handling

AI API calls use exponential backoff retry:

- **Max retries:** 2 (3 total attempts)
- **Backoff:** 1s, 2s (capped at 30s)
- **Retried errors:** rate limits, transient provider errors
- **Not retried:** authentication errors (fail immediately)

By default (`ai.fail_on_ai_error: false`) AI failures never break the main linting flow.
If the provider is unavailable, you get your normal linting results with a one-line
notice naming the exception class and the first line of the provider's message (secrets
redacted); the full traceback stays at debug level. With `ai.fail_on_ai_error: true` the
provider error is re-raised instead, so the run exits non-zero:

```text
AI: enhancement unavailable (AIProviderError: claude exited with status 1)
```

### Non-JSON review responses

`lintro review` asks the model for a JSON object. When an answer comes back as prose
instead, the findings it contains are recovered rather than discarded:

1. The response is parsed, including JSON embedded in surrounding prose.
2. If that fails, lintro makes **exactly one** retry asking the model to re-emit its
   answer in the required schema. The retry is charged against the same per-call
   `ai.api_timeout` budget as the original call (capped at half of it), and is skipped
   entirely when too little of that budget remains.
3. If the retry also fails, the prose is reported as a single low-severity "unstructured
   review output" finding carrying the complete answer, and the chunk completes instead
   of aborting.

Every response that fails to parse — at the CLI-envelope layer or the review layer — is
written in full to `.lintro-cache/ai/raw-responses/`, so nothing the model produced is
lost to truncation.

## Pre-Execution Summary

When AI is enabled, the pre-execution summary table includes AI configuration:

```text
┌───────────────┬──────────────────────────────────┐
│ Setting       │ Value                            │
├───────────────┼──────────────────────────────────┤
│ AI            │ enabled                          │
│               │   provider: anthropic            │
│               │   model: claude-sonnet-4-...     │
│               │   parallel: 5 workers            │
│               │   safe-auto-apply: on            │
│               │   verify-fixes: off               │
└───────────────┴──────────────────────────────────┘
```

This shows provider status, SDK availability, API key presence, and operational settings
at a glance.

## Docker with AI

Two images are published. Which one you need depends on the transport.

| Image                          | Contains                                                                                                        | Use when                                               |
| ------------------------------ | --------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------ |
| `ghcr.io/lgtm-hq/py-lintro`    | The lint toolchain. Lean; **no** provider SDKs, **no** agent CLIs.                                              | Linting only, or AI off.                               |
| `ghcr.io/lgtm-hq/py-lintro-ai` | Everything above **plus** the `ai` and `cursor` extras and the baked `claude`, `codex` and Cursor `agent` CLIs. | `--transport api` or `--transport cli` in a container. |

Both carry the same tag scheme (`latest`, `0.94`, `0.94.2`, `sha-<commit>`) and are
cosign-signed. The `ai` variant is a strict superset built `FROM` the base image's
`full` stage, so nothing is lost by using it — it is simply larger, which is why the
lint image stays free of it.

To use AI features, pass your API key as an environment variable. The **provider**
defaults to `ai.provider` in the mounted `.lintro-config.yaml`, and can be overridden
per run with `LINTRO_AI_PROVIDER` or `lintro review --provider` without editing that
file. `--transport` (and `LINTRO_AI_TRANSPORT`) override the invocation path. The
examples pass the key by **name** (`-e VAR`, no `=value`), so the secret is inherited
from the shell's environment instead of appearing in the container's argument list.

```bash
# API transport, with `ai: {provider: anthropic}` in the mounted config
docker run --rm \
  -e ANTHROPIC_API_KEY \
  -v $(pwd):/code \
  ghcr.io/lgtm-hq/py-lintro-ai:latest check . --transport api

# API transport, with `ai: {provider: openai}` in the mounted config
docker run --rm \
  -e OPENAI_API_KEY \
  -v $(pwd):/code \
  ghcr.io/lgtm-hq/py-lintro-ai:latest check . --transport api

# CLI transport — the agent binaries are already on PATH in this image.
# The credential is still required; consult the Transport authentication reference.
docker run --rm \
  -e ANTHROPIC_API_KEY \
  -v $(pwd):/code \
  ghcr.io/lgtm-hq/py-lintro-ai:latest check . --transport cli
```

The agent CLIs live in `/opt/ai-tools`, installed from the digest-pinned
`ghcr.io/lgtm-hq/lintro-ai-tools` base image and refreshed weekly. Only
`/opt/ai-tools/bin` goes on `PATH`. The npm-installed CLIs share the lint toolchain's
Node.js, and the image does not ship `npm` or `npx`. Because the bundled CLIs are
rebuilt on a weekly cadence while the vendors release far more often, the
[CLI compatibility guard](#cli-compatibility-floors) is what absorbs the lag.

Building locally, the base image adds the AI _extras_ (SDKs, not CLIs) with
`WITH_AI=true`, and the full `ai` variant is its own build target:

```bash
docker build --build-arg WITH_AI=true -t lintro-ai .   # API transport only
docker build --target ai -t lintro-ai-full .           # + baked agent CLIs
```

Outside Docker, the agent CLIs are bring-your-own: install them yourself (pip, Homebrew,
npm, the vendor installer) and keep them at or above the
[compatibility floors](#cli-compatibility-floors).

## Troubleshooting

### AI: enhancement unavailable

**SDK not installed:**

```bash
uv pip install 'lintro[ai]'
```

**API key missing:**

```bash
# Anthropic
export ANTHROPIC_API_KEY=sk-ant-...

# OpenAI
export OPENAI_API_KEY=sk-...

# Or use a custom env var
# .lintro-config.yaml
# ai:
#   api_key_env: MY_CUSTOM_API_KEY
```

**Unknown provider:**

Only `anthropic`, `openai` and `cursor` are supported. Check your `ai.provider` value.

### Rate Limits

If you hit rate limits, the retry logic handles transient 429 errors automatically. For
persistent rate limiting:

- Reduce `max_parallel_calls` (e.g., from 5 to 2)
- Reduce `max_fix_attempts`

### High Costs

- Check `show_cost_estimate: true` is set to monitor usage
- Lower `max_fix_attempts` (default 20) if fix generation is too expensive
- Avoid `default_fix: true` in config unless you want fixes every run
- Use `--fix` only when needed

## Data & Privacy

AI summaries use issue metadata. Fixes and reviews can send source code, including whole
files when their respective context rules allow it.

### What is sent to the AI provider

- **Summary mode** (`lintro check`): An issue digest containing error codes, counts,
  issue messages, and workspace-relative file paths. Lintro does not add source-file
  contents to this digest; native issue messages can themselves quote source text.
- **Fix mode** (`--fix` or `lintro format`): The source of the file carrying the issue,
  plus the issue message and error code. **How much of that file is sent depends on its
  size — often all of it.** See below.
- **Review mode** (`lintro review`): The unified diff under review — changed lines with
  their surrounding hunk context — the workspace-relative paths of the changed files,
  and, when lint results are available, a digest of them. By default, the prompt also
  includes post-change repository context from eligible changed text files: source,
  configuration, workflows and documentation. A file is included whole when it fits its
  share of the context budget; larger files use hunk-related definition or line windows.
  Importer and sibling-test neighbours are limited to the PR's changed-file set. Files
  identified as dotenv (such as `.env`), CSV, image, audio or binary, and files under a
  `__snapshots__` directory, are not eligible for this assembled context. That rule
  covers the context section only; it says nothing about what the diff contains. The
  diff and assembled context pass through secret redaction.

`ai.review_context_tokens` is the per-chunk repository-context budget, default 6000. Set
it to `0` to disable this assembled context section. This does not disable the review
diff or a CLI provider's separately permitted read tools. See
[Repository context in the prompt](#repository-context-in-the-prompt) and
[Bounded CLI calls](#bounded-cli-calls) for those distinct controls.

> **Warning — `ai.review_allow_unredacted_git_native` sends unredacted diffs.**
>
> With this option enabled, the CLI transport asks the provider to run `git diff` itself
> instead of embedding lintro's redacted diff. The result never crosses lintro's
> redaction choke point, so **any secret, token or other sensitive content present in
> the diff reaches the provider's backend verbatim**. It defaults to `false`. Enable it
> only in a controlled, trusted environment, on diffs you have confirmed carry no
> secrets, and only when delegated retrieval is needed for a very large diff.
>
> The delegated path also needs an agent that can run a command. Under the bounded
> read-only tool surface (see [Bounded CLI calls](#bounded-cli-calls)) Claude's
> `--tools Read,Grep,Glob` has no shell, so for the `anthropic` provider the opt-in is
> ignored: an oversized chunk takes the embedded (redacted) path with its usual split
> and truncation handling, a warning is logged, and the run record carries
> `delegated_diff_embedded: true`. Codex and Cursor can still run `git diff` in their
> read-only modes.

### How much source code fix mode sends

Fix mode's source context is size-dependent, governed by `FULL_FILE_THRESHOLD` (500
lines) in `lintro/ai/fix_context.py`:

- **Files at or under 500 lines** — the **entire file** is attempted first, so the model
  can reason about the whole file when generating a fix. It is sent in full only if the
  resulting prompt fits within `max_prompt_tokens`; otherwise lintro falls back to the
  window below.
- **Files over 500 lines** — only a window around the issue line is sent
  (`context_lines`, default 15 lines either side). The same windowing catches a small
  file whose full contents would blow the prompt token budget.
- **Batch path** — when several fixable issues share one file, the batch prompt embeds
  the sanitized **full file regardless of line count**, falling back to per-issue
  prompts only when the estimated batch prompt exceeds `max_prompt_tokens`.
- **Token budget** — `max_prompt_tokens` (default 12000) is a _soft_ budget. The
  single-issue path halves the window down to a 3-line floor and then sends the prompt
  anyway if it is still over; refinement prompts build a fixed window with no budget
  check at all. Very wide lines or refinement retries can therefore exceed the cap.

Secret redaction and prompt-injection scanning are applied to every prompt lintro
assembles, regardless of context size. The one documented exception is
`ai.review_allow_unredacted_git_native`, which delegates diff retrieval to the provider
and so bypasses redaction entirely (see the warning above). If sending whole files is
unacceptable, keep fix mode off and disable assembled review context with
`ai.review_context_tokens: 0`. Review diffs still contain source, and permitted CLI read
tools or delegated diff retrieval have their own controls. Neither the fix prompt budget
nor the review context setting is a blanket limit on provider input.

### What is NOT sent

- **Absolute paths** — all paths are made relative to the workspace root before sending
- **Unrelated files in Lintro-assembled context** — summary prompts use issue metadata;
  fix prompts use the issue's file; assembled review context is bounded to eligible
  changed files and their changed importer/test neighbours. Provider CLI read-tool
  access is a separate surface, as described under Bounded CLI calls.
- **Detected secrets** — recognized secret patterns are redacted from the file content,
  the issue message, and any context window before the prompt leaves lintro

### Workspace boundary enforcement

AI fix suggestions are validated against the workspace root. Fixes targeting files
outside the workspace are rejected and never applied.

### Local transcript logging (opt-in)

Raw provider request/response traffic can be written as NDJSON under
`.lintro-cache/ai/transcripts/` for debugging. This is **off by default**. Enable with
`ai.transcript_logging: true` or `LINTRO_AI_TRANSCRIPT=1`.

- Transcripts stay on the local machine only (not uploaded by lintro)
- Payloads are secret-redacted before write; API keys and auth headers are never logged
- Older transcript files are pruned (default: keep last 10 runs via
  `ai.transcript_retention`)
- Files are named `<UTC timestamp>-<label>.ndjson`. The label is `review` for a review
  (CLI or MCP) and `ai` for everything else — lintro states it from the call site rather
  than guessing it from the command line, so the label never drifts behind the CLI
  surface. Every event payload already carries the provider, transport and direction, so
  the label is cosmetic.

### Important notes

- AI suggestions can hallucinate incorrect fixes — always review before accepting
- See your provider's privacy policy for data retention:
  [Anthropic](https://www.anthropic.com/privacy),
  [OpenAI](https://openai.com/policies/privacy-policy)

## Pull request diff size fallback

When GitHub refuses a pull request diff for size (its line or file limit), review builds
the diff locally from the compare API's merge-base commit and the verified pull request
head. `gh pr diff` remains the primary source. JSON metadata records `diff_source`
(`github` or `local-git`); the sticky comment displays the source. Exclusions
(`ai.exclude_paths`) and path filters apply to either source, retaining excluded-file
skip records and either-path rename matching.

The fallback needs a git checkout whose `origin` can fetch `refs/pull/<n>/head` and the
merge-base commit, using the checkout's existing git credentials. In GitHub Actions, use
`actions/checkout` with `persist-credentials: true`; a `gh` token alone does not
authenticate git fetch. No credential helper is installed. A moved head, failed compare
lookup, missing commit, fetch failure or timeout exits 2 with both the GitHub size
refusal and the local failure plus a remedy. Authentication failures, missing `gh`, and
ordinary timeouts do not trigger the fallback. The CLI diff byte ceiling applies after
exclusions and after generated files and lockfiles are left out; a diff still over it is
reviewed in part (see [Review coverage completeness](#review-coverage-completeness)).
Raise `ai.cli_max_diff_bytes`, narrow with `ai.exclude_paths`, or use `--transport api`
to review all of it.

The reported base is the compare merge base for `local-git` and the base branch tip for
`github`. Full clones remain full. In shallow checkouts, including depth-1 checkouts at
the PR head, review progressively deepens the head until ancestry is proven or its
history is complete. It stops after at most eight fetches and 4,096 additional
generations, with a 120-second timeout per git command. If ancestry remains unverified,
check out with full history (`actions/checkout` with `fetch-depth: 0`) and retry. A
proven non-ancestor compare result is rejected separately and requires a fresh compare
lookup. Git timeouts retain their retry remedy.

MCP reports reconstruction failures as `execution_error` with
`context_error: pr-local-diff-failed` and the combined failure message.

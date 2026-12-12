# Commitlint Tool Analysis

## Overview

[commitlint](https://commitlint.js.org/) validates git commit messages against the
[Conventional Commits](https://www.conventionalcommits.org/) specification, enabling
automated changelog generation and semantic versioning. This analysis documents how
Lintro wraps the upstream `@commitlint/cli` binary.

## Core Tool Capabilities

- Validates commit-message format (`type(scope): subject`, body, footer)
- Ships with a shareable ruleset via `@commitlint/config-conventional`
- Highly configurable rules with two severity levels (`warning` = 1, `error` = 2)
- Reads input from a commit range (`--from`/`--to`), the last commit (`--last`), a
  message file (`--edit`), or stdin
- Requires a config file discovered via cosmiconfig (`commitlint.config.js`,
  `.commitlintrc.*`, or a `commitlint` key in `package.json`)

## Installation

```bash
bun add -g @commitlint/cli @commitlint/config-conventional
# or
npm install -g @commitlint/cli @commitlint/config-conventional
# or
brew install commitlint
```

A config is required. The minimal conventional setup:

```js
// commitlint.config.js
module.exports = { extends: ['@commitlint/config-conventional'] };
```

## Commit-Message Scope (Design Decision)

Unlike every other Lintro tool, commitlint does not inspect files — it inspects git
commit messages. To fit Lintro's file-oriented plugin model the plugin mirrors the
git-history-oriented `gitleaks` plugin:

- `file_patterns=["*"]` keeps shared execution preparation from short-circuiting when no
  tool-specific files are discovered. The discovered file list is then intentionally
  ignored.
- `check()` runs `commitlint --last`, validating the repository's most recent commit
  message in the working directory.

`--last` was chosen as the least-surprising default because it is deterministic (no
`HEAD~1` edge case on a single-commit repo, no reliance on remote refs such as
`origin/main`) and works in any git repository. commitlint cannot rewrite commit
messages, so the plugin is check-only (`can_fix=False`); `fix()` raises
`NotImplementedError`.

When no commitlint config is present, the plugin skips the tool as a non-error rather
than failing the run (it detects commitlint's exit code `9` and the "Please add rules"
message).

### Stdin Mode

`commitlint:message_from=stdin` lints one message instead of `--last`. `lintro check`
reads its own stdin once and the plugin pipes those bytes to `commitlint`; commitlint
reads stdin whenever `--edit`, `--env`, `--from` and `--to` are omitted. Piping is used
rather than writing a temporary file for `--edit`, whose git comment stripping could
drop lines starting with `#`.

The verdict does not parse the human report. commitlint's `--format <module>` option
loads a formatter by path and hands it the lint report object (`results[]` with
`errors`/`warnings`, each carrying `level`, `name` and `message`), the interface
`@commitlint/format` implements. For each run Lintro writes a small formatter to a
private temporary directory and passes it with `--format`; it prints one line on stdout
holding a fixed marker, a random token Lintro passes in the environment, and the report
as JSON. commitlint calls the formatter only after the config has loaded and every rule
has run, and a crash before that leaves through an uncaught exception on stderr. So:

- a report line carrying this run's token is a verdict, and its exit status must agree
  with it (`0` with no error-level finding, `1` with one, `9` for `empty-rules`);
- no such line, or an exit status that disagrees, is no verdict.

Rule names are read from JSON, so plugin rules such as `team/subject` or `@scope/rule`
need no pattern, and a crash whose error text looks like a violation line cannot pass
for one: it cannot know the token, and stderr is never read for findings. This relies
only on `--format` and the report object, not on the report's wording or layout, so a
patch release that rewords or restyles either does not change the verdict.

Behaviour of the pinned `@commitlint/cli` 21.3.0 the plugin relies on, verified against
the binary under Node.js 26 and under Bun 1.4 (the runtime in Lintro's image), which
agree on every row; only the wording of the crash on stderr differs:

| Input                                          | commitlint exit, streams  | Lintro result                            |
| ---------------------------------------------- | ------------------------- | ---------------------------------------- |
| Conventional message                           | `0`, report on stdout     | pass                                     |
| Warning-level findings only                    | `0`, report on stdout     | pass, warnings listed                    |
| Error-level violation (any rule name)          | `1`, report on stdout     | findings                                 |
| No config (or a config with no rules)          | `9`, report on stdout     | execution failure: config missing        |
| Config syntax error, missing `extends` entry   | `1`, crash on stderr only | execution failure: config failed to load |
| A rule that throws                             | `1`, crash on stderr only | execution failure                        |
| Config error text shaped like a violation line | `1`, crash on stderr only | execution failure                        |
| Empty stdin                                    | `1`, the help             | refused by Lintro before commitlint runs |

The failure reason quotes the crash's error line: Node.js prints it as `Error: ...` (or
`SyntaxError: ...`) after the source location, Bun as `error: ...` (or
`AggregateError: ...`) after a numbered source excerpt.

In this mode only a project-local or `PATH` commitlint runs, never a registry runner,
and a missing config fails the run instead of skipping it.

## Output Format and Parsing

commitlint does **not** emit SARIF, and it has **no** built-in JSON formatter — its
`--format` flag loads an external formatter module that is not bundled. Lintro therefore
parses commitlint's default human-readable report:

```text
⧗   --- input ---
bad commit message
✖   subject may not be empty [subject-empty]
✖   type may not be empty [type-empty]

✖   found 2 problems, 0 warnings
```

The parser (`lintro/parsers/commitlint/commitlint_parser.py`):

- Splits the report into per-commit `--- input ---` blocks and captures each commit's
  subject line (surfaced in the `file` display column for context).
- Extracts each `✖`/`⚠` violation line into a `CommitlintIssue` with the rule name
  (`code`), severity `level` (`error`/`warning`), and message.
- Strips ANSI colour codes and ignores the trailing summary line.

## SARIF Fidelity Note

Per the checklist in `docs/design/sarif-ingestion-evaluation.md`, the shared SARIF
ingestion path is only appropriate for tools that emit SARIF natively and losslessly.
commitlint emits no SARIF at all, so the shared parser is inapplicable and a native
parser is required. There is nothing SARIF would "drop" because there is no SARIF source
to ingest.

## Common Rules

| Rule                   | Level   | Description                                   |
| ---------------------- | ------- | --------------------------------------------- |
| `type-empty`           | error   | Commit type must not be empty                 |
| `subject-empty`        | error   | Commit subject must not be empty              |
| `type-enum`            | error   | Type must be one of the allowed values        |
| `header-max-length`    | error   | Header must not exceed the configured length  |
| `body-leading-blank`   | warning | Body must be preceded by a blank line         |
| `body-max-line-length` | warning | Body lines must not exceed the configured max |

## Integration with Git Hooks

commitlint is commonly wired into a `commit-msg` hook (e.g. via husky) to validate
messages as they are written:

```bash
commitlint --edit "$1"
```

Lintro's plugin instead validates the already-committed `--last` message, which suits CI
and ad-hoc `lintro check` runs.

## References

- <https://commitlint.js.org/>
- <https://www.conventionalcommits.org/>
- <https://github.com/conventional-changelog/commitlint>

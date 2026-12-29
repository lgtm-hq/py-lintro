<!-- markdownlint-disable MD033 MD041 -->
<!--
Keep these headings, also for a small change. Everything above Details is for a person
who arrives cold: short and plain. Everything technical goes in Details, which may be
left out when there is nothing technical to add.

The title decides the version bump (squash merge): feat = minor, fix or perf = patch,
an exclamation mark after the type = major. A breaking change footer also gives a major
bump. The Breaking line below only informs readers and does not change the version.
Examples:
feat(cli): add --group-by, fix(parser): handle empty config
-->

## What's Changing

<!--
One or two plain sentences on what changed and why, then at most four short bullets.
Aim for 30 to 90 words, without file, class or test names.
-->

<!--
Keep the next line only when there is a failure, risk, limit, unverified step, departure
from the issue, or something a maintainer must decide. Never move these into Details.
-->

**Worth knowing:**

**Type:** feat / fix / perf / docs / refactor / test / chore · **Breaking:** no

## Checklist

<!-- When an item is not ticked, say why in a few words in brackets. -->

- [ ] Title follows Conventional Commits
- [ ] Tests added/updated
- [ ] If AI review logic or prompts changed, include
      [paired results](https://github.com/lgtm-hq/py-lintro/blob/main/docs/contributing.md#compare-ai-reviewer-changes)
      in Details (aggregates only) or explain why no comparison was needed. If results
      are unavailable, explain why and leave this unchecked.
- [ ] Docs updated if user-facing
- [ ] Local CI passed (`./scripts/local/run-tests.sh`)

## Closes

<!-- "Closes" for issues this fully resolves, "Part of" or "Relates to" for the rest. -->

- Closes #

## Details

<details>
<summary>Implementation and test evidence</summary>

<!-- Files, reasoning, acceptance criteria, test evidence, migration notes, reviews. -->

</details>

<!-- ============================================================ -->
<!-- NEW TOOL? Delete this section if this PR does not add a tool -->
<!-- ============================================================ -->

## New Tool Checklist

_Complete this section when the PR adds a new linting or formatting tool. Delete it for
all other PR types._

See the full guide:
[`docs/contributing/adding-a-new-tool.md`](../docs/contributing/adding-a-new-tool.md)

### Core implementation

- [ ] `lintro/tools/<tool>/` — `definition.py` with `@register_tool`, `BaseToolPlugin`,
      `ToolDefinition`; `__init__.py` re-export surface
- [ ] `lintro/parsers/<tool>/` — `__init__.py`, issue class, parser function
- [ ] `lintro/enums/tool_name.py` — `ToolName.<TOOL>` added
- [ ] Version registered in correct source (`_tool_versions.py` / `_tool_packages.py` +
      `package.json` / `pyproject.toml`) and the tool entry added to `manifest.src.json`
      (no `version` key — the generator renders it)
- [ ] `just generate` runs cleanly (regenerates the derived artifacts)

### Dogfooding (required — gate [#1510](https://github.com/lgtm-hq/py-lintro/issues/1510))

- [ ] Repo config added so the tool runs against this repo's own files, **or**
- [ ] Dogfood skip allowlist entry added with written rationale

### Infrastructure

- [ ] `scripts/utils/install-tools.sh` — 4 sync points updated
- [ ] `docker/tools.Dockerfile` and root `Dockerfile` verify blocks updated
- [ ] `renovate.json` custom managers added (binary tools only)

### Tests and docs

- [ ] Unit tests (parser + plugin) and integration test added
- [ ] Test samples added (`violations.<ext>` and `clean.<ext>`)
- [ ] README.md Supported Tools table updated
- [ ] `docs/configuration.md`, `docs/getting-started.md`, and
      `docs/tool-analysis/<tool>-analysis.md` updated
- [ ] `uv run lintro fmt && uv run lintro chk` green
- [ ] `uv run pytest --maxfail=0` green

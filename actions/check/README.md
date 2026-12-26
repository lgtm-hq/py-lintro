# Check a project with Lintro

Runs `lintro chk`, or `lintro fmt --dry-run` to verify formatting, and turns the
detailed exit code into a verdict. Only `pass` succeeds, and no input changes that. The
action never commits, pushes or writes a patch.

A second job can post the result as one sticky pull request comment. Replace `<sha>`
with the full action release SHA.

```yaml
on: pull_request
permissions: {}
jobs:
  lint:
    runs-on: ubuntu-latest
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@<sha>
        with:
          persist-credentials: false
      - uses: lgtm-hq/py-lintro/actions/check@<sha>
        id: check
      - uses: actions/upload-artifact@<sha>
        if: ${{ !cancelled() }}
        with:
          name: lintro-comment
          path: ${{ steps.check.outputs.comment-body-path }}

  comment:
    needs: lint
    if: ${{ !cancelled() }}
    runs-on: ubuntu-latest
    permissions:
      pull-requests: write
    concurrency: lintro-comment-${{ github.event.pull_request.number }}
    steps:
      - uses: actions/download-artifact@<sha>
        with:
          name: lintro-comment
      - uses: lgtm-hq/py-lintro/actions/check@<sha>
        with:
          mode: comment
          comment-mode: check
          comment-body-path: comment.md
          token: ${{ github.token }}
```

## Inputs

| Input               | Default   | Meaning                                                                                            |
| ------------------- | --------- | -------------------------------------------------------------------------------------------------- |
| `mode`              | `check`   | `check`, `format` (verify only) or `comment` (post an earlier job's body).                         |
| `working-directory` | `.`       | Existing directory inside the workspace.                                                           |
| `paths`             | `.`       | Existing paths inside the working directory, one per line.                                         |
| `tools`             | Empty     | Comma-separated tool names. Empty uses the project's own selection.                                |
| `tool-options`      | Empty     | Comma-separated `tool:option=value` entries. A malformed entry is an error.                        |
| `config`            | Empty     | Lintro config file inside the working directory. The project's own config overrides it.            |
| `runtime`           | `image`   | `image` or `bare`. See [Runtime](#runtime).                                                        |
| `comment`           | `false`   | In `check` and `format`, test whether this job could comment, and run Lintro only if it could not. |
| `comment-key`       | `default` | Keeps comments of several checks on one pull request apart. Use the same key in both jobs.         |
| `comment-body-path` | Empty     | For `mode: comment`, the body file from the check job.                                             |
| `comment-mode`      | Empty     | Required for `mode: comment`: `check` or `format`, matching the `mode` of the check job.           |
| `comment-author`    | Empty     | For `mode: comment` with a GitHub App token, the login that posts, such as `my-app[bot]`.          |
| `token`             | Empty     | Used only to comment. Lintro never receives it.                                                    |

## Outputs

| Output              | Meaning                                                                |
| ------------------- | ---------------------------------------------------------------------- |
| `verdict`           | See below. Empty in `mode: comment`.                                   |
| `exit-code`         | See below.                                                             |
| `report-path`       | Lintro's JSON report, or empty when there is none.                     |
| `comment-body-path` | Bounded Markdown for the posting job. Also written to the job summary. |
| `comment-status`    | See [Comment](#comment).                                               |
| `comment-url`       | The comment, when known.                                               |
| `lintro-version`    | The Lintro that ran. Empty when unknown, and in `mode: comment`.       |
| `lintro-source`     | See [runtime provenance](../README.md#runtime-provenance).             |
| `lintro-digest`     | The pinned image digest, `sha256:…`. Empty unless an image was pulled. |

| `verdict`     | `exit-code` | Meaning                                                                                                                                  |
| ------------- | ----------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| `pass`        | 0           | No findings, or nothing to format.                                                                                                       |
| `findings`    | 1           | Findings, or files that would change.                                                                                                    |
| `usage-error` | 2           | An input, option or Lintro config was rejected.                                                                                          |
| `no-verdict`  | 3           | Lintro or a tool could not finish, a selected tool is missing, there is no usable report, or the token test ended `refused` or `failed`. |

Missing tools always count as `no-verdict`. Tools that were skipped, did not run or did
not finish are listed with the reason in the summary and the comment. Their `Issues`
cell shows `-` when the tool did not run, `ERROR` when it gave no usable count and
`unknown` when what remains could not be measured.

The summary and the comment also show, apart from the findings:

| Section                     | Content                                                                                                                                                         |
| --------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `Notes`                     | Each tool's notes, such as Semgrep's taint analysis timeouts, and its diagnostics: the parts it could not analyze, with path, line and rule when it names them. |
| `Warnings`                  | Lintro config problems, and tools that came close to their timeout budget. A tool that did time out is listed as incomplete.                                    |
| `Baseline and suppressions` | How many findings a baseline hid, and how many suppressions are expired or stale.                                                                               |

None of these change the verdict or the exit code. Long lists are cut and say how many
entries were left out; the report at `report-path` has all of them. The step log words
notes, diagnostics and warnings at much greater length, within limits of its own. Counts
above 1,000,000,000 show as `1000000000+`.

## Runtime

- `image` pulls the app image by the digest in [runtime.json](../runtime.json). It needs
  Linux on x86-64 or arm64 with Docker. Without them, or when the pull fails, the
  verdict is `no-verdict`. It never switches to another image or to `bare`, and there is
  no input for a different image.
- `bare` runs the `lintro` and tools already on `PATH`. The action installs nothing. The
  environment that Lintro sees has no `GITHUB_*` or `LINTRO_*` variables and no variable
  whose name looks like a credential.

Both need Python 3.10 or later as `/usr/bin/python3`. The one that macOS ships is older,
so `bare` does not run there.

`check` runs in the workspace, where tools may leave caches and installed Node.js
packages. `format` runs on a temporary copy, so your tree stays byte-identical. The copy
needs as much free disk space as the workspace. A symbolic link in the workspace that is
absolute or leads out of it could carry a write back into your tree, so `format` then
reports `no-verdict` and names the link in the job log. A virtual environment has such
links: create it outside the workspace.

With `image`, `check` installs missing Node.js packages when the workspace root has a
`package.json` and no `node_modules`, without running their scripts. `format` does not.
If a formatter needs a plugin, install the packages in an earlier step.

The action itself connects to `ghcr.io` and `pkg-containers.githubusercontent.com` to
pull the image, and to the GitHub API to comment. Installing Node.js packages connects
to `registry.npmjs.org`, or to the registry your project configures. Some tools use the
network themselves, such as Semgrep and osv-scanner.

## Comment

Linters can run code from the project they check. A job that lints a pull request must
therefore not be the job that can write to it.

- **The check job** never posts. With `comment: true` it tests its token first. If the
  token could write, the status is `refused`. If GitHub does not say, as after a rate
  limit or a server error, it is `failed`. In both cases Lintro does not run and the job
  fails with `no-verdict`; rerun a `failed` one. `forbidden`, as on fork pull requests,
  neither stops Lintro nor changes the verdict. Without `comment: true` nothing is
  tested, so keep the job read-only yourself.
- **The posting job** uses `mode: comment`. It needs no checkout and no Lintro. It
  refuses to post if this action already ran Lintro in the same job. Do not check out or
  run pull request code there. Set `comment-mode` in this job's own workflow, so the
  body cannot choose which comment it replaces.

The poster treats the body as untrusted. It checks the size and that the marker matches
`comment-mode` and `comment-key`, and makes links, images, mentions, issue references,
HTML, code fences and other markers inert, so a forged diagram or fenced math block
shows as text. GitHub's own autolinks within your repository can still render, such as a
bare commit ID, a `sha...sha` compare or a `GHSA-` or `CVE-` advisory ID. The text
itself can be forged by the pull request, so do not base decisions on it.

A comment is found by its marker, `<!-- lintro-check:<key> -->` or
`<!-- lintro-format:<key> -->`, together with the account that wrote it. It is updated
in place, and an older run never replaces a newer one. Set a `concurrency` group on the
posting job, as above, because GitHub cannot update a comment atomically.

GitHub does not name the account behind a GitHub App installation token. With such a
token the action posts a new comment, learns the account from GitHub's reply and then
deletes that account's older ones, so a successful post is always `created`. Set
`comment-author` to skip the post when a newer run has already reported. It is never
enough to edit or delete a comment.

| `comment-status`     | Meaning                                                                                                                                            | Posting job |
| -------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------- | ----------- |
| `created`, `updated` | The comment shows this run.                                                                                                                        | Passes      |
| `superseded`         | A newer run already reported.                                                                                                                      | Passes      |
| `forbidden`          | No token, or one without write access, as on fork pull requests.                                                                                   | Passes      |
| `no-pull-request`    | The workflow was not started by a pull request.                                                                                                    | Passes      |
| `disabled`           | `comment` is `false` in a check job.                                                                                                               |             |
| `refused`            | Lintro already ran in this job. In a check job, which then fails too, its token could write.                                                       | Fails       |
| `failed`             | An input, the body file or GitHub caused an error, such as a rate limit. The log says which. A check job whose token test ends this way fails too. | Fails       |

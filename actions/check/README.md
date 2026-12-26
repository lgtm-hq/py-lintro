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
          comment-body-path: comment.md
          token: ${{ github.token }}
```

## Inputs

| Input               | Default   | Meaning                                                                                                  |
| ------------------- | --------- | -------------------------------------------------------------------------------------------------------- |
| `mode`              | `check`   | `check`, `format` (verify only) or `comment` (post an earlier job's body).                               |
| `working-directory` | `.`       | Existing directory inside the workspace.                                                                 |
| `paths`             | `.`       | Existing paths inside the working directory, one per line.                                               |
| `tools`             | Empty     | Comma-separated tool names. Empty uses the project's own selection.                                      |
| `tool-options`      | Empty     | Comma-separated `tool:option=value` entries. A malformed entry is an error.                              |
| `config`            | Empty     | Lintro config file inside the working directory. The project's own config overrides it.                  |
| `runtime`           | `image`   | `image` or `bare`. See [Runtime](#runtime).                                                              |
| `comment`           | `false`   | In `check` and `format`, report in `comment-status` whether this job could comment. It never posts here. |
| `comment-key`       | `default` | Keeps comments of several checks on one pull request apart. Use the same key in both jobs.               |
| `comment-body-path` | Empty     | For `mode: comment`, the body file from the check job.                                                   |
| `token`             | Empty     | Used only to comment. Lintro never receives it.                                                          |

## Outputs

| Output              | Meaning                                                                |
| ------------------- | ---------------------------------------------------------------------- |
| `verdict`           | See below. Empty in `mode: comment`.                                   |
| `exit-code`         | See below.                                                             |
| `report-path`       | Lintro's JSON report, or empty when there is none.                     |
| `comment-body-path` | Bounded Markdown for the posting job. Also written to the job summary. |
| `comment-status`    | See [Comment](#comment).                                               |
| `comment-url`       | The comment, when known.                                               |

| `verdict`     | `exit-code` | Meaning                                                                                      |
| ------------- | ----------- | -------------------------------------------------------------------------------------------- |
| `pass`        | 0           | No findings, or nothing to format.                                                           |
| `findings`    | 1           | Findings, or files that would change.                                                        |
| `usage-error` | 2           | An input, option or Lintro config was rejected.                                              |
| `no-verdict`  | 3           | Lintro or a tool could not finish, a selected tool is missing, or there is no usable report. |

Missing tools always count as `no-verdict`. Skipped and incomplete tools are listed with
the reason in the summary and the comment.

## Runtime

- `image` pulls the app image by the digest in [runtime.json](../runtime.json). It needs
  Linux on x86-64 or arm64 with Docker. Without them, or when the pull fails, the
  verdict is `no-verdict`. It never switches to another image or to `bare`, and there is
  no input for a different image.
- `bare` runs the `lintro` and tools already on `PATH`. The action installs nothing. The
  environment that Lintro sees has no `GITHUB_*` or `LINTRO_*` variables and no variable
  whose name looks like a credential.

Both need Python 3.10 or later, as `python3` and as `/usr/bin/python3`.

`check` runs in the workspace, where tools may leave caches and installed Node.js
packages. `format` runs on a temporary copy, so your tree stays byte-identical. The copy
needs as much free disk space as the workspace.

The action itself connects to `ghcr.io` and `pkg-containers.githubusercontent.com` to
pull the image, and to the GitHub API to comment. Some tools use the network themselves,
such as Semgrep and osv-scanner.

## Comment

Linters can run code from the project they check. A job that lints a pull request must
therefore not be the job that can write to it.

- **The check job** never posts. With `comment: true` it reports `refused` if its token
  could write and `forbidden` if it could not. Neither changes the verdict.
- **The posting job** uses `mode: comment`. It needs no checkout and no Lintro. It
  refuses to post if this action already ran Lintro in the same job. Do not check out or
  run pull request code there.

The poster treats the body as untrusted. It checks the marker and size, and makes links,
images, mentions, HTML and other markers inert. The text itself can still be forged by
the pull request, so do not base decisions on it.

A comment is found by its marker, `<!-- lintro-check:<key> -->` or
`<!-- lintro-format:<key> -->`, together with the account that wrote it. It is updated
in place, and an older run never replaces a newer one. Set a `concurrency` group on the
posting job, as above, because GitHub cannot update a comment atomically.

| `comment-status`     | Meaning                                                          | Posting job |
| -------------------- | ---------------------------------------------------------------- | ----------- |
| `created`, `updated` | The comment shows this run.                                      | Passes      |
| `superseded`         | A newer run already reported.                                    | Passes      |
| `forbidden`          | No token, or one without write access, as on fork pull requests. | Passes      |
| `no-pull-request`    | The workflow was not started by a pull request.                  | Passes      |
| `disabled`           | `comment` is `false` in a check job.                             |             |
| `refused`            | The job ran Lintro and its token could write.                    | Fails       |
| `failed`             | GitHub or the body file caused an error. The log says which.     | Fails       |

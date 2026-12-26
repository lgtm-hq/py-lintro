# Check one commit message

Use this action to check a pull request title or a complete commit message. It writes a
job summary and four outputs. It posts nothing and needs at most `contents: read`. Only
a passing verdict succeeds.

For a title on `pull_request_target`, use an empty workspace. No checkout, Docker, Git
history or token is needed. Replace `<sha>` with the full action release SHA.

```yaml
permissions:
  contents: read
steps:
  - uses: lgtm-hq/py-lintro/actions/commit-message@<sha>
    id: title
    with:
      message: ${{ github.event.pull_request.title }}
```

## Inputs

| Input               | Default  | Meaning                                                                            |
| ------------------- | -------- | ---------------------------------------------------------------------------------- |
| `message`           | Required | One title or message, sent from the environment to stdin without adding a newline. |
| `working-directory` | `.`      | Existing directory relative to the workspace for repository config discovery.      |
| `config`            | Empty    | Existing commitlint file relative to the working directory. Requires opt-in.       |
| `allow-repo-config` | `false`  | Set to `true` only for trusted configuration in a credential-free job.             |

## Outputs

| `verdict`     | `exit-code` | Meaning                                                                             |
| ------------- | ----------- | ----------------------------------------------------------------------------------- |
| `pass`        | 0           | No error-level findings.                                                            |
| `findings`    | 1           | At least one error-level finding.                                                   |
| `usage-error` | 2           | Empty or whitespace-only message, invalid path or refused config.                   |
| `no-verdict`  | 3           | Unsupported runner, failed installation, missing or broken config, or tool failure. |

Exit code 1 without a finding in a readable report, such as a crash before Lintro wrote
one, is `no-verdict`.

`lintro-version` and `lintro-source` name the installed Lintro; see
[runtime provenance](../README.md#runtime-provenance).

The step writes its outputs and the summary before exiting with the detailed code.
Publishing failures also fail the step. Set `continue-on-error: true` on the action step
for a non-blocking check. In that case inspect `steps.title.outcome`, `verdict` and
`exit-code`. Treat missing outputs as a failed check.

The log names the rules and their messages or explains why the check could not run. If
Lintro leaves no readable report, the log also shows its captured output. Workflow
command processing is suspended while printing diagnostics. The summary includes rule
names only for the built-in configuration. It never includes the message or repository
diagnostics.

## Trust boundary

By default the action installs its own conventional commits preset and runs Lintro
outside the workspace. It ignores repository tools and configuration. Paths must stay
inside their respective roots, including through symlinks, and commitlint receives the
resolved paths.

The built-in preset turns off commitlint's default ignores, so `fixup!`, `squash!`,
`amend!`, revert, merge and bare version messages are checked like any other. Repository
configuration decides this for itself: commitlint skips those messages unless that
configuration sets `defaultIgnores: false`.

Opting in lets commitlint execute repository code. **Using opt-in under
`pull_request_target` with a checkout of the pull request head is remote code
execution.** Use only trusted checkouts with `persist-credentials: false`.

The credential check is a heuristic. Code running on the runner can reach the job's
`GITHUB_TOKEN` whether or not it appears in the environment. Opt in only with
`permissions: {}` or read-only permissions and no secrets, provider logins or SSH
agents.

The action checks Git settings in the working directory and at the selected config file,
including its resolved location. It rejects extra HTTP headers, credentials in remote
URLs and URL rewrite rules, custom SSH and askpass commands, and credential settings
except plain system or global helper names and paths. It also checks nonempty
environment variable names for tokens (including read-only tokens), PATs, secrets,
passwords, credentials, private or access keys, API keys, authorization headers, SSH
agents and Git askpass helpers. It cannot determine token scopes, recognize arbitrary
secret names or inspect every credential file.

## Runner and network

Use Linux x86-64 with glibc, Bash, CPython 3.14, Node.js 22.12+, Git, curl, tar, unzip
and coreutils. Arm64 is not supported yet. Other platforms with Bash and Python return
`no-verdict`. Without these prerequisites the step itself can fail.

Pinning the action SHA pins the [runtime manifest](../runtime.json) and both locks.

- The action checks the Linux x86-64 uv and Bun archives against the manifest's SHA-256
  digests before extraction. Release automation verifies the archives against the
  vendors' published checksum files.
- [requirements.txt](requirements.txt) locks Lintro and its complete Python dependency
  set for CPython 3.14 on Linux x86-64. uv accepts only wheels matching a listed SHA-256
  hash.
- [bun.lock](bun.lock) pins the two direct commitlint packages and their transitive
  dependencies with SHA-512 integrity hashes. Bun installs the frozen lock with
  lifecycle scripts disabled.
- The runner image, installed interpreters (including Node.js), system tools and
  optional repository code are supplied by the caller and are outside these hashes. The
  action uses a temporary home and private uv and Bun caches.

A cold default run uses HTTPS on port 443 to these hosts, excluding the runner's own
action download and checkout traffic.

- `github.com` and `release-assets.githubusercontent.com` serve uv and Bun.
- `pypi.org` and `files.pythonhosted.org` serve Lintro and its dependencies.
- `registry.npmjs.org` serves commitlint, its preset and their dependencies.

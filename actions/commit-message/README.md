# Check one commit message

Use this action to check a pull request title or a complete commit message. It writes a
job summary and two outputs. It posts nothing and needs at most `contents: read`. The
caller decides which verdicts fail the job.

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

The step succeeds when it publishes a result, including a failure verdict. Require
`steps.title.outputs.verdict == 'pass'` before proceeding. Treat missing outputs as a
failed check.

## Trust boundary

By default the action installs its own conventional commits preset and runs Lintro
outside the workspace. It ignores repository tools and configuration. Paths must stay
inside their respective roots, including through symlinks.

Opting in lets commitlint load **executable code** from the working directory or the
selected file. Only use trusted checkouts with `persist-credentials: false`. Never check
out a pull request head in a privileged title job. Keep secrets, provider logins, SSH
agents and write permissions out of the job.

The action refuses opt-in when Git reports an extra HTTP header or credential setting,
or when a nonempty environment variable name suggests a token (including read-only
tokens), PAT, secret, password, credential, private or access key, API key,
authorization header, SSH agent or Git askpass helper. It cannot determine token scopes,
recognize arbitrary secret names or inspect every credential file. The caller owns job
permissions and credential isolation.

## Runner and network

Use Linux x86-64 with Bash, Python 3.11+, Node.js 22.12+, Git, curl, tar, unzip and
coreutils. Other platforms with Bash and Python return `no-verdict`. Without those
prerequisites the step itself can fail.

The [runtime manifest](../runtime.json) pins uv, Bun, Lintro, the commitlint CLI and its
conventional preset. A cold default run uses HTTPS on port 443 to these hosts, excluding
the runner's own action download and checkout traffic.

- `github.com` and `release-assets.githubusercontent.com` serve uv and Bun.
- `pypi.org` and `files.pythonhosted.org` serve Lintro and its dependencies.
- `registry.npmjs.org` serves commitlint, its preset and their dependencies.

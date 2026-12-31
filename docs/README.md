# Lintro Documentation Hub

Every Lintro guide, grouped by what you want to do. New to Lintro? Start with the
[main README](../README.md#quick-start), then [Getting Started](getting-started.md).

## Use Lintro

| Task                               | Guide                                                   |
| ---------------------------------- | ------------------------------------------------------- |
| Install and run a first check      | [Getting Started](getting-started.md#installation)      |
| Configure tools and options        | [Configuration](configuration.md)                       |
| See where each tool option belongs | [Per-Tool Options](tool-options.md)                     |
| Re-check files as they change      | [Watch Mode](watch-mode.md)                             |
| Ignore existing findings           | [Fingerprint baseline](guides/baseline.md)              |
| Run in containers                  | [Docker Usage](docker.md)                               |
| Run in CI                          | [GitHub Integration](github-integration.md#quick-setup) |
| Run as a pre-commit hook           | [Pre-commit Integration](pre-commit.md)                 |
| Read exit codes                    | [Exit codes](guides/exit-codes.md)                      |
| Compare Lintro with other tools    | [Comparison](comparison.md)                             |
| Fix a common problem               | [Troubleshooting](troubleshooting.md)                   |

The full tool list, with languages and install commands, is the
[Tool Catalog](https://lgtm-hq.github.io/py-lintro/docs/tools/). `lintro list-tools`
shows what is installed locally.

## AI review and agents

| Task                                        | Guide                                           |
| ------------------------------------------- | ----------------------------------------------- |
| Review a diff or PR with `lintro review`    | [AI Features](ai-features.md)                   |
| Choose API or CLI transport and credentials | [AI review transports](ai-review-transports.md) |
| Connect an agent with `lintro mcp`          | [MCP Server](mcp.md)                            |

AI features are optional. Anthropic, Cursor and OpenAI are peers; `ai.provider` has no
default.

## Contribute to Lintro

- [Contributing Guide](contributing.md) and [Style Guide](style-guide.md)
- [Adding a New Tool](contributing/adding-a-new-tool.md),
  [Rules for Wrapping a Tool](contributing/wrapping-tools.md) and [Plugins](plugins.md)
- [Testing Guide](testing.md) and [Release Validation Runbook](release-validation.md)
- [Self-Use Documentation](lintro-self-use.md): how Lintro lints itself

## Architecture and project

- [Architecture Overview](architecture/), [Vision](architecture/VISION.md) and
  [Roadmap](architecture/ROADMAP.md)
- [Architecture Decision Records](adr/) and [Design Documents](design/)
- [Security](security/) and [Tool reference](tool-analysis/)

Found a problem in these docs? Open an issue or send a pull request; small fixes can go
straight to a PR.

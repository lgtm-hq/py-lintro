# Site CI scripts

| Script                          | Purpose                                                                    |
| ------------------------------- | -------------------------------------------------------------------------- |
| `migrate-docs-content.py`       | Copy repo-root `docs/` into `apps/site/src/content/docs/` with frontmatter |
| `build.sh`                      | Build Astro site (`ASTRO_BASE` defaults from `defaults.env`)               |
| `build-pages.sh`                | Prepare isolated Python/uv dependencies, then run the production build     |
| `dev.sh`                        | Astro dev server (`ASTRO_BASE` defaults from `defaults.env`)               |
| `check.sh`                      | `astro check` and dependency install                                       |
| `test.sh`                       | Vitest with coverage                                                       |
| `test-python.sh`                | Pytest for `tests/scripts/ci/`                                             |
| `test-a11y.sh`                  | Build with the Pages base and run Playwright + axe WCAG AA checks          |
| `test-all.sh`                   | `test.sh` + `test-python.sh`                                               |
| `prepare-lychee-action-args.sh` | Strip duplicate lychee flags for `lychee-action`                           |
| `preview-serve.sh`              | `astro preview` with `ASTRO_BASE` from `defaults.env`                      |
| `preview-pages-local.sh`        | Build dist + optional local coverage bundles for manual Pages preview      |

## Astro base path

[`defaults.env`](defaults.env) defines `ASTRO_BASE_DEFAULT` (currently `/py-lintro/`).
[`build.sh`](build.sh) and [`dev.sh`](dev.sh) read that value — do not duplicate the
path elsewhere.

| Context                              | `ASTRO_BASE`                             |
| ------------------------------------ | ---------------------------------------- |
| Local `just site-dev` / `site-build` | `ASTRO_BASE_DEFAULT` from `defaults.env` |
| `site-quality.yml` link + Lighthouse | `/` (root-relative hrefs under `dist/`)  |
| `deploy-pages.yml` production deploy | `ASTRO_BASE_DEFAULT` via `build.sh`      |

## GitHub Pages (Model B: site + bundled reports)

Deploy uses **lgtm-ci**
[`reusable-deploy-site-with-reports`](https://github.com/lgtm-hq/lgtm-ci/blob/main/.github/workflows/reusable-deploy-site-with-reports.yml)
via [`.github/workflows/deploy-pages.yml`](../../../.github/workflows/deploy-pages.yml).

1. **CI - Tests** uploads `coverage-html` on `main` (`stage-coverage-html` job).
2. **Deploy - GitHub Pages** runs on `workflow_run` after a `push` run of **CI - Tests**
   or **Quality - Documentation Site** succeeds on `main`, or via `workflow_dispatch`.
   Pull-request and scheduled runs never deploy.
3. The reusable workflow builds `apps/site/dist`, merges artifacts per
   [`.github/pages-bundle-manifest.json`](../../../.github/pages-bundle-manifest.json),
   and publishes to GitHub Pages.

The reusable's Node-only runner calls `build-pages.sh`. It bootstraps the canonical `uv`
pin from `docker/tools.Dockerfile` in a temporary Python environment, installs locked
runtime dependencies into a separate temporary project environment, and calls the normal
`build.sh`. Both environments are removed on success or failure; an existing contributor
`.venv` is not synchronized or removed. The hosted runner must provide Python 3.11+ with
`venv` support in addition to Node/Bun.

| Published path                                  | Content                            |
| ----------------------------------------------- | ---------------------------------- |
| `https://lgtm-hq.github.io/py-lintro/`          | Astro documentation site           |
| `https://lgtm-hq.github.io/py-lintro/coverage/` | Python pytest HTML coverage report |

**Settings → Pages → Build and deployment → Source: GitHub Actions** (not “Deploy from a
branch”).

## Lighthouse gate

The `site-quality.yml` build job runs lgtm-ci's `run-lighthouse` action on the built
site with [`apps/site/lighthouserc.json`](../../../apps/site/lighthouserc.json): the
home page, getting started, the tool catalog and the config builder must score at least
95 for accessibility, best practices and SEO, and 90 for performance. Each page is
measured three times and the median counts, because the first page starts with a cold
browser. LHCI serves `dist/` itself, so the audit makes no network calls. Reproduce
locally after a `/`-base build:

```bash
ASTRO_BASE=/ ./scripts/ci/site/build.sh
cd apps/site && bun x lhci autorun --config=lighthouserc.json
```

## Product reference generation

Run `uv sync --dev --extra full` and `bun install` in `apps/site` before building. The
site generates tool, CLI and AI reference metadata from this repository. It copies the
product packages into a temporary directory, generates their built-in index, and
inspects Click help without invoking command callbacks. No external study folder or
candidate worktree is required. `LINTRO_PRODUCT_SOURCE` may select an explicit release
fixture for verification; normal development and CI leave it unset.

Generated docs, product data, theme CSS and Pagefind output remain untracked. The `dev`,
`build`, `check` and `test` scripts regenerate their prerequisites.

The standalone `uv run python scripts/ci/site/migrate-docs-content.py` command also
generates the product snapshot when it is missing. It loads the snapshot before
replacing documentation, so snapshot generation or JSON parsing failures preserve the
previously generated docs and route map. Run it from the repository root with the Python
dependencies installed as above.

## Rendered accessibility

Run `./scripts/ci/site/test-a11y.sh` to build and serve `dist/` under the GitHub Pages
base path, then check it with Chromium and axe. The suite covers 390px and 1280px
viewports, representative light/dark palettes on docs and interactive pages, and every
exported TurboThemes flavor on the homepage. It exercises keyboard navigation, search,
mobile disclosure, the config builder, reduced motion, redirects, and every built local
link, fragment and asset. CI uploads the Playwright report and failure traces.

The site derives readable syntax and heading aliases from each installed palette;
passing colors stay unchanged and failing text colors are minimally mixed toward black
or white. Exported `--turbo-*` tokens retain their original values. Sora Variable and
JetBrains Mono Variable are self-hosted with their OFL-1.1 licenses intact.

Automated scans and keyboard checks provide regression evidence. They do not replace
manual assistive-technology testing or establish a formal WCAG conformance
certification.

<!-- markdownlint-disable MD024 -- duplicate headings are standard in changelogs -->

# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/), and
this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

### Changed

### Deprecated

### Removed

### Fixed

### Security

## [0.196.0] - 2026-12-31

### Added

- **core**: show PARTIAL when a tool could not check everything (#4008) (4cf01ff)

### Changed

- **contributing**: add rules for wrapping a tool or test runner (#4009) (6c8294c)
- **deps**: update quay.io/pypa/manylinux_2_28_x86_64 docker tag to 2026.12.31-1 (patch)
  (#4021) (a17fcca)
- **deps**: update quay.io/pypa/manylinux_2_28_aarch64 docker tag to 2026.12.31-1
  (patch) (#4020) (1b3ab77)
- **execution**: wait for the worker in the Ctrl+C test (#4019) (36e9c8e)
- **deps**: update dependency glob to 15.0.17 (patch) (#3993) (bc6e146)
- **config**: let the configuration decide, not scripts and workflows (#4016) (4cc8424)
- **deps**: update lgtm-ci to v0.133.0 (#4012) (bda45b8)

### Fixed

- **pytest**: keep what the project sets for pytest (#4013) (45aee01)

## [0.195.5] - 2026-12-31

### Changed

- **deps**: update linting tools (#3927) (39b9c12)

### Fixed

- **ci**: judge page speed by the median of three measurements (#4007) (5ebaaaa)
- **pytest**: ask the pytest that runs the tests for its plugins (#4005) (860af4d)
- **pytest**: report test results in the test runner's own terms (#4000) (e47fe25)
- **pytest**: keep JSON, CSV and Markdown output of a test run clean (#4003) (1ad438c)
- **pytest**: run tests when pytest-xdist is not installed (#3999) (12ba3fa)

## [0.195.4] - 2026-12-30

### Fixed

- **core**: stop everything a tool started when it times out (#3983) (b368628)
- **ai**: confirm a fix only when the recheck covered that file (#3984) (e35ccad)
- **markdownlint**: never change files during a check (#3981) (afb4129)
- **core**: keep the remaining count unknown when a recheck was declined (#3978)
  (57b45cf)
- **pytest**: fail the pytest row when pytest itself fails (#3979) (45ad1d8)

## [0.195.3] - 2026-12-30

### Changed

- **release**: guard npm platform downloads before launcher publication (#3969)
  (73b1c82)
- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to dd12433
  (#3967) (32a0f33)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to 2576502 (#3963)
  (32cd49c)
- **deps**: catch up on Renovate updates (#3964) (5d9b456)
- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to 9ae6d09
  (#3938) (78fae5a)
- **deps**: update dependency checkov to 3.4.20 (patch) (#3874) (f3b311f)

### Fixed

- **ci**: reject stale tools candidates before building and pinning (#3973) (a61ae7b)
- **core**: keep partial findings when a verification check times out (#3972) (8ce1aee)
- **pytest**: preserve custom coverage XML paths (#3968) (9f42063)

## [0.195.2] - 2026-12-29

### Changed

- **review**: compare reviewer changes on paired examples (#3956) (d59d9ea)
- make the pull request template short on top (#3941) (1e69225)
- **release**: record the source commit and hashes for every release asset (#3962)
  (e9d178f)
- **release**: alert maintainers when CI fails after publication (#3955) (54f3a04)
- **packaging**: verify pydoclint in full Python installations (#3954) (daa42bc)
- **review**: keep serious findings open when verification falls short (#3953) (8637575)
- **deps**: catch up on Renovate updates (#3952) (ebf5ca6)
- wait for the verified release wheel before proposing action pins (#3943) (0d025a8)
- **actions**: shorten shutdown waits for the fake GitHub server (#3951) (0362660)
- **packaging**: exercise installed tools from the full source archive (#3950) (ad6944a)
- **ci**: stop retrying blocked npm requests during collection (#3949) (5536730)
- **packaging**: exercise Ruff through the installed full wheel (#3948) (7b4caa7)
- **release**: stop suggesting automatic retries for protected publishes (#3947)
  (2c23a1c)
- **cache**: shorten the live lock timeout without changing production waits (#3945)
  (a2d1ffc)
- reuse successful tool probes during integration collection (#3942) (e1d27c2)

### Fixed

- **review**: require citations to match code shown to the verifier (#3961) (1d92175)
- **release**: block uploads on incomplete CI history (#3959) (7984118)
- **review**: explain incomplete verification and preserve its counters (#3960)
  (25b7fea)
- **review**: share requests across compatible file groups (#3957) (dc93dad)
- **core**: filter named files before passing mixed targets to mypy (#3944) (283f9b4)

## [0.195.1] - 2026-12-28

### Changed

- recognize unassigned runners on PyPI upload retries (#3939) (d245618)
- **deps**: update dependency katex to 0.19.2 (patch) (#3926) (4f46da6)
- **init**: protect existing project settings during configuration merges (#3934)
  (6eea380)
- limit simulated disk failures to the snapshot cache (#3923) (85cbb53)
- require passing tests and Docker checks before the first PyPI upload (#3922) (dfd1afa)
- **deps**: catch up on all Renovate updates (#3916) (2fa2de8)
- stage the pinned mirror helper before running contract tests (#3920) (097785e)
- verify PyPI release files before retrying an upload (#3918) (4a61a46)
- preserve real lint failures when a retry times out (#3915) (916e54b)

### Fixed

- **ai**: redact masked keys in provider diagnostics (#3937) (5ec744e)
- **npm**: align the launcher with the binary glibc floor (#3936) (518ed10)
- **pytest**: preserve coverage summaries when branch coverage is enabled (#3935)
  (4b16460)
- **docker**: pin the new tools images and the lgtm-ci mirror helper (#3925) (db19f81)
- **review**: trust only artifacts for prior review state in GitHub Actions (#3917)
  (1caef1a)

## [0.195.0] - 2026-12-26

### Added

- **actions**: emit effective Lintro version and provenance in job summaries (#3894)
  (69e31be)
- **actions**: publish actions/check for check and verify-only format (#3880) (9bbc7a4)

### Changed

- **ai-review**: run the dogfood review through actions/review (#3897) (c33d4ab)
- **deps**: update dependency glob to 15.0.10 (patch) (#3876) (fbe693e)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to 12a28a6 (#3881)
  (08e33ea)
- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to d98287c
  (#3872) (4e603e3)
- **actions**: run actions/review on a real runner without secrets (#3877) (7757dfc)
- **deps**: update lgtm-ci to v0.130.1 (#3879) (ca77b61)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to a4c37cd (#3870)
  (eb1705b)
- **actions**: pin lintro v0.194.0 (#3875) (e86fe13)

### Fixed

- **actions**: surface dropped notes and warnings in the check action (#3899) (6c44f48)
- **pytest**: share one run deadline and kill the process tree on timeout (#3892)
  (c5c8fb2)
- **ai/review**: report files sent on carried-only rounds (#3896) (ad9ad99)
- **ai/review**: report carried-only zero-file rounds honestly (#3891) (82be6a2)
- **tools**: collect linked npm packages and fail on missing dependencies (#3890)
  (7981261)
- **security**: pass canonical paths to commitlint in actions/commit-message (#3887)
  (b01d1e8)

## [0.194.0] - 2026-12-26

### Added

- **docker**: run the AI image's CLIs on the shared Node.js (#3867) (bd12daf)
- **actions**: check one commit message or pull request title (#3681) (73b1773)
- **pytest**: add a per-test timeout separate from the run timeout (#3865) (5e7a5b5)
- **tools**: add trivy for comprehensive vulnerability scanning (#1159) (6f1e508)

### Changed

- **semgrep**: fail scans that semgrep could not complete and show why (#3647) (ed632fd)
- **deps**: update dependency @playwright/test to 1.66.1 (patch) (#3873) (9cf0c9b)
- **deps**: update python:3.15-slim docker digest to 0f67aa5 (#3871) (faf110f)
- **egress**: use lgtm-ci presets and append only repository hosts (#3680) (f9cf5ce)
- **deps**: update dependency semgrep to 1.190.0 (minor) (#3825) (8ced6ca)
- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to 134a10e
  (#3812) (72b4571)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.129.0 (minor) (#3707) (8d824fa)
- **actions**: pin lintro v0.193.0 (#3861) (f92df39)

### Fixed

- **tools**: distinguish incomplete scans from clean results (#3863) (8366437)
- **deps**: clear the domutils and wcmatch advisories (#3862) (0fb5897)

## [0.193.0] - 2026-12-22

### Added

- **tsc**: type-check JSDoc JavaScript when checkJs enabled (#1570) (e76228c)
- **cli**: add detailed exit codes to fmt and fmt --dry-run (#3688) (d742673)

### Changed

- **deps**: update python:3.15-slim docker digest to 614f360 (#3848) (58cd716)
- **deps**: raise the tools/ascii_resizer Pillow floor to 13.0 and temporarily suppress
  CVE-2026-137940 until 2027-01-22, pending an upstream Pillow release with the fix. Not
  a security fix: no patched Pillow exists yet, and lintro does not depend on Pillow
  (#3850) (e622b85)

## [0.192.0] - 2026-12-21

### Added

- **ai/review**: auto-exclude generated files and review oversized diffs in part (#3845)
  (2a0e5ee)
- **core**: add unified `LINTRO_CACHE_DIR` with tool-version and config-hash
  subdirectories (#3843) (05ba64e)
- **cli**: emit per-tool timing and budget warnings (#3841) (44d63cf)

### Fixed

- **docker**: pin Node 26.15.1 lintro-tools and lintro-ai-tools base digests (#3847)
  (3f53d73)
- **docker**: bump Node.js runtime to 26.15.1 (CVE-2026-143945) (#3846) (fff3727)
- **ai/review**: never read Ready above an open P1 (#3842) (437454e)
- **ci**: skip tools candidate for consumer-only digest PRs (#3839) (9765828)
- **ai/review**: stop marking unchanged findings Addressed on silence (#3837) (3bf558e)
- **ci**: guard manifest source and version generators in nightly image fallback (#3838)
  (26c51ce)

## [0.191.0] - 2026-12-18

### Added

- **actions**: publish actions/review with a guaranteed did-not-run notice (#3779)
  (2223406)

### Changed

- cut README to 146 lines with a generated tool summary and AA badges (#3783) (78e66ef)
- **ci**: drop the deprecated tooling-ref input from lgtm-ci calls (#3823) (8dcf1f4)
- **deps**: update dependency svelte to 5.61.1 (patch) (#3818) (acd367f)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to eebac52 (#3809)
  (e1c1c14)
- **cargo-audit**: run the advisory-db integration tests one at a time (#3813) (721fc57)
- **deps**: catch up on all Renovate updates (#3811) (08df626)
- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to 2971407
  (#3804) (3ed75ba)
- **deps**: update linting tools (#3806) (048e64b)
- **renovate**: use the shared TypeScript hold for Astro sites (#3807) (edff2c9)
- **deps**: catch up on all Renovate updates (#3803) (cce374c)
- **deps**: update dependency astral-sh/uv to 0.13.17 (patch) (#3797) (d7cb301)
- **deps**: update dependency @playwright/test to 1.66.0 (minor) (#3777) (4d7b58e)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to 0116caf (#3795)
  (82b3c20)
- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to d08adf6
  (#3702) (2616a03)
- **site**: clean up and polish the shipped Workbench site (#3595) (9648f4b)

### Fixed

- **ci**: wait for HEAD's image and refuse a mismatched fallback in the nightly (#3824)
  (713f7a8)
- **docker**: pin lintro-tools to the image built from main at cce374c (#3805) (a1172d1)
- **ci**: read coloured job logs in the CI Efficiency report (#3793) (7476e2f)
- **ci**: stop the main gate waiting on tag-publish approvals (#3789) (c19ceec)

## [0.190.0] - 2026-12-16

### Added

- **config**: generate native configs with provenance and report drift in doctor (#3780)
  (3ec51ac)
- **baseline**: certify pylint findings for lintro baseline snapshots (#3775) (b472d9c)
- **cli**: add lintro config explain to show each setting's source and argv (#3769)
  (12dc69b)
- **ci**: publish daily CI efficiency metrics (#3768) (c94d6bf)
- **config**: switch on the performance profile from config or env (#3715) (6e4808e)
- **output**: always emit per-tool `duration_seconds` in reports (#3710) (1de597e)
- **review**: record review outcomes and confirmed GitHub posts in a result file (#3670)
  (2c91f22)

### Changed

- **plugins**: classify every per-tool option as a run option or a rule (#3764)
  (61e8b02)
- **ai/review**: mask PR-head agent config and show CLI isolation on --pr (#3763)
  (5132b58)
- **ci/ai-review**: isolate agent CLIs from PR-head config in head worktrees (#3752)
  (77d7b59)
- **semgrep**: honour the repo's semgrep config and `SEMGREP_RULES` (#3744) (c9bc61e)
- **typos**: stop lintro fmt rewriting string literals and regexes (#3734) (4e4ceb4)
- **summary**: report a tool that checked no file as NOT RUN, not PASS (#3731) (ead929c)
- **deps**: update quay.io/pypa/manylinux_2_28_x86_64 docker tag to 2026.12.11-1 (patch)
  (#3776) (ff8fc4f)
- **deps**: update quay.io/pypa/manylinux_2_28_aarch64 docker tag to 2026.12.11-1
  (patch) (#3773) (91e7e03)
- **deps**: update dependency glob to 15.0.3 (patch) (#3771) (f5e36d4)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to f6bcbac (#3703)
  (33c69d6)
- **docker**: profile dogfood lint and publish per-tool timings (#3766) (557947b)
- **deps**: update dependency checkov to 3.4.15 (patch) (#3762) (a2e2f14)
- **deps**: update dependency astral-sh/uv to 0.13.15 (patch) (#3760) (fbac44f)
- **deps**: update python:3.15-slim docker digest to b70a7fb (#3755) (39ef8cf)
- **incremental**: pin that a tool the version gate stops records nothing (#3724)
  (9964806)
- **pydoclint**: batch files across invocations instead of one process per file (#3701)
  (1b212b1)
- **security**: extend Semgrep mcp/wcmatch advisory exceptions to 2027-02-02 (#3706)
  (b13b692)
- **actions**: pin the public action runtime after stable CLI releases (#3671) (97a5527)
- **binary**: build and verify the Linux binaries on pull requests (#3672) (878a284)

### Fixed

- **ci**: run the pylint duplicate-code gate with one worker (#3778) (e69e170)
- **ai**: redact CLI output before clipping the diagnostic window (#3774) (91fa04e)
- **tests**: guard against assertpy false passes on long strings (#3772) (0718bc2)
- **deps**: update linting tools (#3767) (50a7bdd)
- **ai/review**: resolve synthesis references against visible IDs and live survivors
  (#3765) (374fabe)
- **vue-tsc**: read installed version from vue-tsc's package.json, not --version (#3761)
  (2af6be9)
- **semgrep**: apply `max_target_bytes` to the files lintro hands semgrep (#3756)
  (adb0511)
- **tools-image**: retire the commitlint launcher non-root runs bypassed (#3753)
  (ca37d8d)
- **black**: use the line length black discovers in nested projects for its E501 check
  (#3748) (3f172bb)
- **ruff**: stop lintro fmt applying unsafe fixes by default (#3749) (aa6c887)
- **core**: stop the verify fold misreporting clippy and dotenv-linter results (#3743)
  (49a04fb)
- **ai/review**: narrow a same-start re-anchored suggestion range (#3742) (8e56fb0)
- **review**: scrub secret values instead of whole statements (#3740) (31f7eb8)
- **install**: do not plan yarn commands when packageManager makes Yarn 1 refuse to run
  (#3738) (64b8351)
- **install**: replace an installed known-bad tool version with the pinned one (#3736)
  (4b8c8db)
- **npx**: let Ctrl-C stop a parallel run whose worker waits for a lock (#3733)
  (2337b4a)
- **npx**: wait out writes a stopped npx left behind instead of refusing (#3729)
  (5e69d3b)
- **mcp**: include tool notes and did-not-run reasons in the `lintro_check` result
  (#3730) (74230e6)
- **cli**: show a failed Black file check on Black's row in strict mode (#3728)
  (0bebf37)
- **output**: show a tool's skip reason in the markdown, CSV and SARIF formats (#3727)
  (b7ee53d)
- **tools**: keep pre-release suffixes when reading tool versions (#3725) (d9322ab)
- **config**: retire `tools.<name>.config_source` and warn when it is set (#3723)
  (0ab1b38)
- **yamllint**: pass the relaxed preset as config data and read per-run options (#3722)
  (549781a)
- **install**: close the known limits of companion npm package installs (#3721)
  (7a677c0)
- **semgrep**: leave symlinked files out of the target list (#3720) (5ea2ba8)
- **semgrep**: scan file lists too long for one command line in batches (#3716)
  (cd71c0c)
- **ai/review**: delete dead sticky renderers and stop a BLOCKED heading without
  reasoning (#3714) (d2b8106)
- **ai/review**: verify the P2s that post inline, not hidden low-confidence rows (#3711)
  (5e83b84)
- **taplo**: read fmt --check findings from --diff, not dropped log lines (#3712)
  (9e7c3cb)
- **security**: pass files named like options as ./paths (#3586) (e346cd4)
- **deps**: drop invalid setup-py and uv Renovate managers (#3700) (b7a56d0)
- **config**: honor per-tool YAML run options and report ignored keys (#3686) (c0ec1c0)
- **config**: honor YAML merge precedence across PyYAML versions (#3668) (9a9fa17)
- Semgrep: `max_target_bytes` now takes effect. Semgrep ignores `--max-target-bytes` for
  files named on its command line, which is how lintro runs it, so the option did
  nothing. Lintro now leaves files larger than the limit out of the scan itself,
  accepting exactly the sizes the `semgrep` executable accepts (`2000`, `1.5MB`,
  `512KiB`; `0` or negative disables), and names them in a "skipped for size" note in
  the summary and the JSON output. If you set the option, files over the limit are now
  skipped where they were scanned before. A size Semgrep rejects, such as `1.5` without
  a unit, still fails the run (#3650).
- Black: its E501 line-length check now follows the config Black itself uses in nested
  projects. A package whose own `pyproject.toml` sets `[tool.black] line-length` is
  checked at that length instead of Ruff's default, and sibling projects with different
  lengths are each checked at their own. With `enforce.line_length` or the `line_length`
  option set, or with only the project's own `pyproject.toml`, nothing changes; a length
  copied from the root `[tool.black]` no longer overrides a nested project. A Black
  configuration that cannot be parsed now fails the run and names the file. A verify
  pass whose E501 check did not run no longer counts earlier E501 findings as fixed
  (#3079).

## [0.189.0] - 2026-12-12

### Added

- **docker**: run Node tools on real Node in the tools image (#3657) (7d9a899)

### Changed

- Black: with `enforce.line_length` set, Black's check and format now use that one value
  for formatting and for Black's E501 line-length check. Previously the E501 check used
  the native `line-length`, so lines between the native and enforced limits now stop
  failing Black's check when the enforced limit is higher, and start failing when it is
  lower. Black and Ruff each add one note naming both values when `enforce.line_length`
  overrides their own `line-length`. Without `enforce.line_length`, nothing changes
  (#3068).

### Fixed

- **black**: format and check at one resolved line length (#3659) (e4592a6)

## [0.188.2] - 2026-12-12

### Changed

- **binary**: build Linux binaries in a `manylinux_2_28` container on ubuntu-26.04
  runners (#3643) (9669db9)

### Fixed

- **astro-check**: never report a pass for a check that did not run (#3656) (66355d4)

## [0.188.1] - 2026-12-12

### Fixed

- **baseline**: require certified coverage before pruning entries (#3646) (303c316)

## [0.188.0] - 2026-12-12

### Added

- **commitlint**: lint a single message from stdin (#3649) (f91a22c)

## [0.187.0] - 2026-12-12

### Added

- **install**: install pinned companion npm packages with commitlint (#3640) (1b1810a)

## [0.186.2] - 2026-12-12

### Fixed

- **npm**: declare glibc for Linux packages and explain musl errors (#3639) (2c91876)

## [0.186.1] - 2026-12-12

### Changed

- **docker**: run a real semgrep scan as an image smoke test (#3638) (d9bbac7)

### Fixed

- **reporting**: report incomplete results from structured fields in the table and JSON
  (#3633) (cee294c)

## [0.186.0] - 2026-12-11

### Added

- **cli**: add opt-in detailed exit codes that separate no verdict from findings (#3632)
  (f0e5382)

## [0.185.0] - 2026-12-11

### Added

- **semgrep**: name the timeout options correctly and expose missing native flags
  (#3634) (94ef914)

## [0.184.3] - 2026-12-11

### Changed

- **deps**: catch up on all Renovate updates (#3608) (ae16100)
- allow Docker Hub's S3 blob host in Docker allowlists (#3605) (ae8ee4d)
- **deps**: catch up on all Renovate updates (#3606) (1d6ab8f)

### Fixed

- **svelte-check**: stop printing the registry-fallback notice on every run (#3631)
  (bb26059)

## [0.184.2] - 2026-12-09

### Changed

- **deps**: catch up on all Renovate updates (#3600) (39404aa)

### Fixed

- **docker**: run bundled commitlint with bun auto-install off (#3602) (adccc72)

## [0.184.1] - 2026-12-09

### Changed

- **deps**: catch up on all Renovate updates (#3597) (eb6dd1d)

### Fixed

- **ci**: drop the unresolvable actions.githubusercontent.com egress host (#3598)
  (872d9dd)

## [0.184.0] - 2026-12-03

### Added

- **site**: redesign the site with the Workbench theme and task-based docs (#1914)
  (a2cae70)

### Changed

- **security**: extend Semgrep-lock exceptions to 2027-01-05 (#3588) (303baf4)

### Fixed

- **ci**: prepare Python for Pages builds (#3594) (7481aef)

## [0.183.4] - 2026-11-30

### Fixed

- **incremental**: record files as checked only after the tool has run (#3583) (884a149)

## [0.183.3] - 2026-11-20

### Fixed

- **cargo_audit**: audit every project Cargo.lock, skip vendored copies by default
  (#3572) (15275fe)

## [0.183.2] - 2026-11-20

### Fixed

- **tools**: fail closed when a security scanner's version cannot be read (#3576)
  (3834d45)

## [0.183.1] - 2026-11-20

### Fixed

- **osv_scanner**: name an unexpected report key and tighten the excluded-path error
  check (#3571) (a9950d8)

## [0.183.0] - 2026-11-20

### Added

- **tools**: refuse known-bad tool versions (#3565) (e6982ab)

## [0.182.6] - 2026-11-20

### Changed

- **osv_scanner**: document the allow-list rule and a rejected Maven shape (#3561)
  (c4fbdc4)

### Fixed

- **security**: mirror the time-boxed mcp advisory in the Grype gate (#3564) (4735e07)
- **osv_scanner**: raise the minimum version to 2.6.0 (#3560) (78479fb)

## [0.182.5] - 2026-11-20

### Fixed

- **security**: time-box mcp OAuth client advisory in semgrep lock (#3558) (d1a7b18)

## [0.182.4] - 2026-11-19

### Fixed

- **tools**: name golangci-lint, osv-scanner and commitlint run failures (#3546)
  (44dac86)

## [0.182.3] - 2026-11-19

### Fixed

- **npx**: report a timed-out cold install as a timeout and remove it (#3532) (ef4d61b)

## [0.182.2] - 2026-11-19

### Fixed

- **tools**: correct tool-definition defects found during the #2311 moves (#3536)
  (d619c25)

## [0.182.1] - 2026-11-19

### Fixed

- **install**: classify declared npm specs and announce project installs (#3533)
  (47c14f1)

## [0.182.0] - 2026-11-19

### Added

- **cli**: add --strict-missing-tools to fail on missing or outdated tools (#3524)
  (8ce6821)

## [0.181.9] - 2026-11-19

### Fixed

- **install**: name the directory the executed install command used (#3523) (0f201eb)

## [0.181.8] - 2026-11-19

### Changed

- **watch**: wait for named paths so real-observer tests survive load (#3522) (bbf193a)

### Fixed

- **deps**: clean up stale package.json overrides (#3531) (4be578f)

## [0.181.7] - 2026-11-17

### Fixed

- **typos**: keep DELETEs intact and list each correction lintro fmt applies (#3515)
  (0e41816)

## [0.181.6] - 2026-11-17

### Fixed

- **execution**: stop incomplete tools reading as clean in review prompt and advisory
  (#3511) (df1f525)

## [0.181.5] - 2026-11-17

### Fixed

- **ci**: pin the GHCR sweep's refusal counter and flag all-404 runs (#3514) (c5605ca)

## [0.181.4] - 2026-11-17

### Fixed

- **tools**: serialise first-time npx installs per pin (#3507) (54e73b2)

## [0.181.3] - 2026-11-17

### Fixed

- **ai**: keep cmd.exe metacharacters off agent CLI batch shims (#3499) (c76845a)

## [0.181.2] - 2026-11-17

### Fixed

- **ci**: bound the GHCR tag sweep per run so it stops cleanly (#3504) (ebb7b38)

## [0.181.1] - 2026-11-16

### Fixed

- **ai**: reject incomplete results as fix confirmation and isolate re-run checks
  (#3505) (a8fd107)

## [0.181.0] - 2026-11-16

### Added

- **tools**: verify npx cache contents against lockfile integrity (#3490) (6bb01ed)

## [0.180.37] - 2026-11-16

### Fixed

- **execution**: mark refused commands in the lint bridge and advisory runs (#3496)
  (d1914d8)

## [0.180.36] - 2026-11-16

### Fixed

- **plugins**: refuse cmd.exe metacharacters in batch tool arguments (#3491) (c04c4dd)

## [0.180.35] - 2026-11-16

### Fixed

- **plugins**: check only the basename of an absolute argv0 (#3484) (8cb2bfb)

## [0.180.34] - 2026-11-14

### Changed

- **html-validate**: validate glob-named files in one process (#3482) (adb28c3)

### Fixed

- **ai/review**: verify moved findings before resolving them (#3483) (2d1fcbc)

## [0.180.33] - 2026-11-14

### Changed

- **security**: keep semgrep-only OSV ignores from hiding other Python lockfiles (#3478)
  (184eb47)

### Fixed

- **semgrep**: fail as incomplete when a project marker is missing and packs can't match
  (#3479) (2c69685)

## [0.180.32] - 2026-11-14

### Fixed

- **ai/review**: fetch prior reviewed heads in shallow checkouts (#3475) (4bb9e0d)

## [0.180.31] - 2026-11-14

### Fixed

- **ai/review**: hold findings a moved base pushed out of the diff (#3470) (6e154e3)

## [0.180.30] - 2026-11-14

### Changed

- **review**: keep review-state artifacts for 90 days (#3443) (faf2980)

### Fixed

- **tools**: stop Node preloads from replacing the pinned tool under npx (#3473)
  (fb6f714)

## [0.180.29] - 2026-11-14

### Fixed

- **tools**: force npm's script-shell under the npx fallback (#3459) (17cbce5)

## [0.180.28] - 2026-11-14

### Changed

- **html-validate**: run glob-named stdin calls in a bounded pool (#3457) (c9cbf4f)

### Fixed

- **ai/review**: stop following renames git cannot pair, to avoid false resolves (#3468)
  (478765b)

## [0.180.27] - 2026-11-14

### Fixed

- **ai/review**: follow chained renames git reads as delete/add (#3448) (15ecb64)

## [0.180.26] - 2026-11-14

### Fixed

- **tools**: resolve workspace bins hoisted to the repository root (#3445) (7bfd5f3)

## [0.180.25] - 2026-11-13

### Fixed

- **tools**: quote npx fallback arguments so npm's shell cannot expand them (#3440)
  (12a3381)

## [0.180.24] - 2026-11-13

### Changed

- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to 7c7b62a (#3454)
  (cd2cbba)

### Fixed

- **html-validate**: validate glob-named files through stdin (#3431) (5fcebc7)

## [0.180.23] - 2026-11-13

### Fixed

- **security**: bump astro to 7.4.7 and ignore semgrep's opentelemetry advisory (#3450)
  (83cd354)
- **semgrep**: close the gaps in the scripts/no-direct-formatter pack (#3436) (cce21e4)

## [0.180.22] - 2026-11-13

### Fixed

- **ai/review**: report inline delivery apart from eligibility (#3428) (e42c6a9)

## [0.180.21] - 2026-11-13

### Fixed

- **tools**: ignore echoed file paths when scanning fix stderr (#3435) (a2d3206)

## [0.180.20] - 2026-11-13

### Fixed

- **ai/review**: carry renamed findings in full review rounds (#3430) (fe99e5e)

## [0.180.19] - 2026-11-13

### Fixed

- **ai/review**: word the sticky footer from what was posted inline (#3425) (eb4ee53)

## [0.180.18] - 2026-11-13

### Fixed

- **tools**: never remove an npm lock lintro no longer owns (#3424) (28b530d)

## [0.180.17] - 2026-11-13

### Fixed

- **tools**: stop concurrent npx cache repairs from growing stale entry names (#3420)
  (43319a8)

## [0.180.16] - 2026-11-13

### Fixed

- **tools**: stop claiming inspection on Ruff --fix config errors and config-ignored
  files (#3416) (2401d07)

## [0.180.15] - 2026-11-13

### Changed

- fix environment-dependent unit and script tests (#3418) (252a4fb)

### Fixed

- **ai/review**: re-verify open findings a delta round would not show (#3409) (f8384bb)

## [0.180.14] - 2026-11-12

### Fixed

- **tools**: mark failed fix stages unmeasured so a clean retry cannot overwrite them
  (#3408) (38ef05f)

## [0.180.13] - 2026-11-12

### Fixed

- **tools**: version gate resolves Node binaries without cwd (#3394) (69a0b93)

## [0.180.12] - 2026-11-12

### Fixed

- **tools**: report all-ignored stylelint and html-validate runs as no files (#3395)
  (4d9d496)

## [0.180.11] - 2026-11-12

### Fixed

- **tools**: fail markup linter and sqlfluff runs that print no verdict (#3391)
  (64c60b4)
- **ci**: absorb a probe timeout in the dogfood skip gate only with a sibling verdict
  (#3400) (c091f93)

## [0.180.10] - 2026-11-12

### Fixed

- **tools**: anchor ruff fix path to the project root (#3399) (595a983)

## [0.180.9] - 2026-11-12

### Fixed

- **baseline**: harden fingerprint baselines left over from #3084 (#3390) (ab4a7f3)

## [0.180.8] - 2026-11-12

### Fixed

- **tools**: separate ruff and bandit execution failures from bad reports (#3387)
  (bc6163a)

## [0.180.7] - 2026-11-12

### Fixed

- **core**: show the --transport flag in the pre-execution AI status (#3386) (ab4a005)

## [0.180.6] - 2026-11-12

### Fixed

- **tools**: report a timed-out version probe as `probe_timeout` (#3382) (7fe8986)

## [0.180.5] - 2026-11-12

### Changed

- Black: since 0.177.8 (#3169), an initial check that times out during `lintro format`
  leaves the initial issue count unknown instead of reporting 0, and an incomplete
  initial check (for example, one file with a syntax error) makes `lintro format` change
  nothing instead of formatting the other files. This matches prettier and oxfmt
  (#3354).

### Fixed

- **black**: finish fix-mode accounting after #3169 (#3381) (29ae79e)
- Black: a summary-only final report no longer counts an already retained file twice;
  findings kept after a failed formatting pass read "Would reformat file"; a failed
  initial E501 check sets `execution_failed`; a completed diff preview survives a failed
  final check; a reported name matching no input (such as one split by CR or LF) is a
  parse failure; a Ruff `Failed to lint` warning fails the E501 check; and
  `quiet = true` in `[tool.black]` is named when Black prints no report (#3354).

## [0.180.4] - 2026-11-12

### Fixed

- **tools**: retain ruff formatting without black (#3374) (695cf9f)

## [0.180.3] - 2026-11-12

### Fixed

- **ai**: refuse retired Claude 4 dated model ids at validation (#3377) (06ab93d)

## [0.180.2] - 2026-11-12

### Fixed

- **dotenv-linter**: isolate baseline native tests (#3376) (632f7ad)

## [0.180.1] - 2026-11-11

### Fixed

- **import-linter**: surface lint-imports error output instead of a bare failure (#3375)
  (46b8879)

## [0.180.0] - 2026-11-11

### Added

- **ai/review**: build size-refused PR diffs locally (#3307) (3d313c0)
- AI pull request review reconstructs size-refused GitHub diffs from verified local
  commits, retaining path exclusions and reporting the diff source (#3304).

## [0.179.1] - 2026-11-10

### Changed

- **deps**: update python:3.14-slim docker digest to 9aaa474 (#3301) (8fc98b9)

### Fixed

- **ai/review**: exit 2 with an error report when the review context cannot be collected
  (#3305) (9bde8d8)
- Review context collection failures now exit 2 with a structured context error and
  preserve stored findings under `--post`. Nothing to review now exits 0 with an
  explicit skip and excluded-file reasons, instead of exit 1. Wrappers must distinguish
  these skips from completed clean reviews. Context errors include `error.code` and a
  null `error.status`; MCP skips retain `findings_coverage_complete: false` alongside
  `outcome`, `review_ran` and `skipped_files` (#3303). Failures leave live boards
  unchanged when state is unavailable and upsert a separately marked latest-attempt
  notice naming the head commit when known. Refused notice edits create no replacement;
  duplicate notices are cleaned up best-effort. Successful sticky writes clear notices
  even if inline posting fails; recoverable error and skip re-renders clear them only
  after the sticky write succeeds. Skips without recoverable state also attempt cleanup.
  Failed comment lookup posts nothing; recognized error-only stickies update in place.
  Environment-detected PR reviews reject `--base` and `--uncommitted` as usage errors
  without posting.

## [0.179.0] - 2026-11-09

### Added

- **config**: make execution.enabled_tools a strict allowlist; an explicit empty list is
  deprecated and warns on validate (#3287) (570788f)

### Changed

- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to af5fc6e
  (#3292) (1ea6224)
- **dogfood**: remove the unapproved stylelint and trufflehog skip tolerations (#3298)
  (2c96f02)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to f4eddfc (#3299)
  (7ba58b8)
- **deps**: consolidated dependency catch-up (open and rate-limited Renovate updates)
  (#3283) (94986fb)
- **config**: `execution.enabled_tools` is now a strict allowlist. Tools outside a
  non-empty list are no longer listed one per row as `SKIP | not in enabled_tools`; the
  pre-execution summary prints one dim count line and `--verbose` (or JSON output) names
  them. An explicit `enabled_tools: []` is deprecated: it behaves like an omitted key
  (all tools run) and `lintro config validate` now warns. **Migration:** delete the
  `enabled_tools: []` line, or list the tools to run. `lintro init` no longer writes
  `enabled_tools: []`. Closes #3066.

## [0.178.2] - 2026-11-09

### Fixed

- **security,ai**: clear the red-main advisories and exclude lockfiles from the review
  diff (#3289) (148551c)

## [0.178.1] - 2026-11-05

### Fixed

- **tools-image**: verify hadolint against checksums.sha256 with upstream asset names
  (#3273) (157a3ea)
- **ci**: give every main-push run its own concurrency group (#3277) (1e74f12)
- **ci**: refresh stale All Checks Gate after a successful retry (#3201) (203f961)

## [0.178.0] - 2026-11-05

### Added

- **ai/providers**: add Cursor API transport via cursor-sdk (#3258) (bc999c3)

### Changed

- **ai**: name dangling-link checkpoint fallback divergence and pin it (#3254) (bc4780e)
- **audit**: use distinct same-named section models (#3270) (0323b29)
- **audit**: cover ambiguous section model lookup (#3263) (b2e4adf)
- **ai**: align checkpoint symlink skip reason (#3261) (dc062d5)
- **audit**: share pinned section set across title guard assertions (#3262) (085344f)
- **ci**: remove the CodeRabbit review-request workflow (#3260) (f3e7fd1)
- **audit**: pin exact config section model set in title guard (#3257) (6437bc7)
- **ai**: tidy dangling-link checkpoint divergence tests and wording (#3256) (c0f9908)
- **audit**: note custom-title caveat for config section matching (#3255) (7505a75)

### Fixed

- **security**: bump klauspost/compress to v1.20.3 in the locked gitleaks rebuild
  (#3274) (0daadd1)
- **cargo-deny**: place global format option before check (#3212) (38d65d3)

## [0.177.26] - 2026-11-05

### Changed

- **ai**: clarify checkpoint fallback delete edge cases and pin normal delete (#3250)
  (3333cca)
- **audit**: tidy version-timeout config warning detail and tests (#3248) (3207474)
- **audit**: sharpen version-timeout config warnings and contract tests (#3245)
  (2cf9a54)

### Fixed

- **ai**: align checkpoint fallback restore errors with the descriptor path (#3247)
  (e7f41a7)

## [0.177.25] - 2026-11-05

### Changed

- **ai**: qualify checkpoint restore docs and tighten config-error tests (#3242)
  (ff2daca)
- **ai**: clarify checkpoint and shared fixture docstrings (#3240) (58efa1b)
- **ai**: keep raw-response and audit writes out of the checkout (#3243) (9cee1cf)
- **audit**: tidy version-timeout warnings and review-state tests (#3241) (925c083)
- **audit**: tighten version-probe and free-disk follow-ups (#3236) (3207af4)
- **ai**: tidy shared AI config fixtures (#3239) (b2e6651)
- **ai**: share the invalid ai config project fixture (#3237) (f891518)

### Fixed

- **ai**: report file ancestors as checkpoint errors and tidy restore docs (#3244)
  (da6f2cb)

## [0.177.24] - 2026-11-05

### Changed

- **ai**: tighten invalid ai config test coverage (#3232) (e9ae0a2)

### Fixed

- **tools**: retry a timed-out version probe once and make its timeout configurable
  (#3235) (d311403)

## [0.177.23] - 2026-11-05

### Changed

- **ai**: share invalid ai config error prefix (#3230) (9fb781e)

### Fixed

- **ci**: free runner disk before every hosted docker image build (#3233) (2e3d771)

## [0.177.22] - 2026-11-04

### Fixed

- **ai**: report invalid ai config in review and mcp without traceback (#3228) (66ebe68)

## [0.177.21] - 2026-11-04

### Fixed

- **ai**: refuse checkpoints through symlinked parents (#3222) (876e16f)

## [0.177.20] - 2026-11-04

### Fixed

- **ci**: raise dogfood Bandit timeout to 300s (#3223) (5c9314b)

## [0.177.19] - 2026-11-04

### Fixed

- **ai**: preserve exact checkpoint working-tree bytes (#3218) (63ceed7)

## [0.177.18] - 2026-11-04

### Fixed

- **ai**: label suggestion estimates separately from session spend (#3217) (4d15787)

## [0.177.17] - 2026-11-04

### Changed

- **ai**: clarify refinement exceptional exits (#3213) (9325fc3)

### Fixed

- **ai**: count observed fix provider outcomes in telemetry (#3215) (2dda69d)

## [0.177.16] - 2026-11-04

### Changed

- **ai**: pin zero-charge cache-hit callbacks (#3207) (ada7b6d)

### Fixed

- **ai**: retain transport turn-limit charges in fix sessions (#3210) (3a1ab82)
- **ai**: retain observed fix charges on exceptional exits (#3208) (96cd5ac)

## [0.177.15] - 2026-11-04

### Fixed

- **ci**: adopt verified Trivy for release image staging (#3203) (790e3c4)

## [0.177.14] - 2026-11-04

### Changed

- **tests**: split workflow wiring contracts by concern (#3176) (ecd8aac)
- **ai**: pair custom-agent scalar privacy cases (#3198) (2d7ff19)

### Fixed

- **ai**: retain charges for rejected fix responses (#3202) (c047244)

## [0.177.13] - 2026-11-04

### Changed

- **ai**: cover custom-agent JSON element diagnostics (#3196) (f82f5ea)
- **black**: make native source fixtures portable (#3195) (138185c)
- **clippy**: clarify parser stats and timeout expectations (#3193) (d732fa4)
- **ai**: clarify custom-agent offline response fixture (#3191) (112beca)

### Fixed

- **ci**: adopt repaired Trivy acquisition for tools promotion (#3199) (2e22dcc)
- **ci**: adopt released Trivy repair for tools image (#3197) (24c5db7)
- **ai**: add safe custom-agent rejection context (#3194) (24cdaab)
- **clippy**: account for malformed diagnostic records (#3180) (55dc342)

## [0.177.12] - 2026-11-03

### Fixed

- **ai**: reject non-object custom-agent findings (#3183) (2a3cca0)

## [0.177.11] - 2026-11-03

### Changed

- **ai**: cover single-response structured and empty snippets (#3179) (8ca74e4)
- **black**: cover native CRLF and CR source previews (#3178) (9f5983c)

### Fixed

- **prettier**: avoid conflicting generated config flags (#3181) (d721f75)

## [0.177.10] - 2026-11-03

### Fixed

- **ruff**: frame reports before trailing warnings (#3175) (c1c506d)

## [0.177.9] - 2026-11-03

### Fixed

- **black**: distinguish diff context from report records (#3172) (c803a33)
- **ai**: normalize JSON recursion failures (#3170) (cedc212)

## [0.177.8] - 2026-11-03

### Changed

- **ai**: cover oversized integer refinement responses (#3168) (13c0589)

### Fixed

- **black**: keep failed inspection provenance unknown (#3169) (e78314c)

## [0.177.7] - 2026-11-03

### Changed

- **config**: make malformed mapping type expectations explicit (#3166) (21ba5bd)
- **config**: extract mapping value validation helper (#3164) (f410186)
- **ai**: pin snippet validation before empty filtering (#3160) (a8f25f1)

### Fixed

- **ai**: contextualize oversized JSON integer errors (#3165) (fea1ca4)

## [0.177.6] - 2026-11-03

### Changed

- **ruff**: cover scalar reports with stray warning text (#3159) (31e8f88)
- **ai**: pin suggestion parser compatibility controls (#3158) (c40d929)
- **ruff**: pin scalar report rejection contracts (#3156) (953cb34)
- **ai**: pin checkpoint retention before allocation failure (#3157) (926cc05)

### Fixed

- **docker**: refresh markdownlint from app version source (#3163) (29ec746)
- **security**: upgrade markdownlint and remove expired exceptions (#3161) (fbdb3eb)

## [0.177.5] - 2026-11-02

### Changed

- **fix-retry**: strengthen payload preservation controls (#3154) (41f3a3d)
- **ai**: pin shared answer predicate legacy controls (#3151) (fae9572)
- **config**: pin mapping section inventory contract (#3150) (7db5a79)

### Fixed

- **config**: require mappings in private section parsers (#3153) (ea201bd)

## [0.177.4] - 2026-11-02

### Changed

- **ai**: cover real git-index checkpoint failures (#3144) (07aea20)

### Fixed

- **ci**: park unfunded provider API smoke rows (#3149) (8f4fc30)
- **licenses**: report configuration failures consistently (#3145) (6703398)
- **config**: fail closed on invalid license YAML (#3139) (2a850b7)
- **ai**: preserve rollback after checkpoint capture failures (#3142) (67e31d1)

## [0.177.3] - 2026-11-02

### Fixed

- **ci**: disable Semgrep startup update checks in dogfood (#3141) (a7073ec)

## [0.177.2] - 2026-11-02

### Fixed

- **ai**: harden suggestion parsing follow-ups (#3138) (88ed899)
- **semgrep**: restore only shipped packaged rule identifiers (#3137) (e0c6c6e)

## [0.177.1] - 2026-11-02

### Changed

- **ai**: isolate shared `check_answered` helper (#3135) (d1a0209)

### Fixed

- **semgrep**: isolate runtime options between checks (#3134) (120ea79)
- **ai**: label unmeasured validation as unverified (#3133) (4845f43)
- **config**: reuse pyproject section mapping guard (#3132) (d7d9be2)

## [0.177.0] - 2026-11-01

### Changed

- **tools**: cached capability probing and graceful degradation for unavailable tools
  (#1485) (a894a90)
- **BREAKING (tools/JSON)**: missing tools now report `status: unavailable` with
  `unavailable_reason` (#1244), replacing their previous `skipped: true` result.
  Non-strict unavailable results carry `skipped: false`, `success: true`, and unknown
  fix counts; strict mode exits 1. Consumers must check `status` or `unavailable`
  instead of treating `skipped: false` or `success: true` as proof a tool ran. See the
  [migration guide](docs/plugins.md#cached-availability-migration-for-json-consumers).
- **BREAKING (plugin runtime)**: API-v2 plugins with `in_process=None`, no version
  metadata, and no resolvable executable now fail `chk`/`fmt` with exit 1 even when
  `strict_missing_tools` is false. Set `ToolDefinition(in_process=True)` for Python
  execution, or `in_process=False` for an external tool and install its executable.
  External tools no longer bypass failed version probes merely because they have no
  minimum version. `list-tools` preserves healthy rows and reports each ambiguous plugin
  as unavailable with migration diagnostics. API version 2 and existing positional
  constructors remain supported; the runtime change requires migration. See the
  [execution mode guide](docs/plugins.md#execution-mode-and-cached-availability-api-v2).

### Fixed

- **config**: address focused review followups (#3130) (8886cfd)
- **ai**: preserve rollback on checkpoint capture errors (#3129) (6be1f1c)

## [0.176.0] - 2026-11-01

### Added

- **core**: add opt-in finding fingerprint baselines with
  `baseline create|update|prune`, `--baseline`, and the `baseline:` configuration key
  (#438). (#3084) (0642c0d)

### Fixed

- **release**: verify existing signatures on Rekor conflicts (#3127) (e7d2486)
- **core**: fail closed on empty Ruff reports and unexplained nonzero per-file check
  exits, including runs without fingerprint baselines (#438).

## [0.175.5] - 2026-11-01

### Fixed

- **parsers**: fail closed on invalid primary report containers (#3123) (217fe66)

## [0.175.4] - 2026-11-01

### Fixed

- **ci**: restore source-labelled main image publication (#2995) (d879af3)

## [0.175.3] - 2026-11-01

### Changed

- **core**: freeze tool outcomes and publish validated replacements (#3118) (4489a4a)
- **core**: consume explicit ToolResult outcomes (stage 3) (#3109) (521c3ae)
- **BREAKING (core/plugin API)**: freeze `ToolResult` and validate immutable
  replacements (#3019, stage 4). Plugin API-v2 constructors retain skipped success and
  unset inactive inspection defaults. Plugins that assign result fields after
  construction must migrate to `from_outcome`, `with_outcome` or `dataclasses.replace`;
  see the [guide](docs/plugins.md#immutable-toolresult-migration-api-v2). Mutable
  payloads such as metadata remain shallowly shared. **Construction now rejects
  conflicting execution flags and invalid accounting** with `ValueError`, rather than
  deferring rejection until `.outcome` is read (for example, no-files results with
  `success=False` or skipped results carrying nonzero counts).
- **BREAKING (AI API)**: `lintro.ai.pipeline.run_fix_pipeline` now requires the
  `all_results` keyword argument. Pass the owning run's `list[ToolResult]` so verified
  replacements reach aggregation, summaries and exit-code calculation.

### Fixed

- **shellcheck**: fail closed on malformed comments reports (#3121) (64099a6)
- **bandit**: reject missing or invalid results (#3119) (395d63d)
- **shellcheck**: fail closed on malformed comments, invalid JSON and reports with
  trailing noise; preserve execution diagnostics (#3025)

## [0.175.2] - 2026-11-01

### Fixed

- **ai**: retain silent claims across checkpoint resumes (#3111) (8a61c26)

## [0.175.1] - 2026-11-01

### Changed

- **core**: construct explicit producer outcomes (stage 2) (#3106) (c17358e)

### Fixed

- **ai**: preserve provenance for all-carried reviews (#3105) (398140b)

## [0.175.0] - 2026-11-01

### Added

- **rules**: ship opt-in no-direct-formatter pack (#3096) (43ee07a)

### Changed

- **core**: add frozen ToolResult outcomes (stage 1) (#3097) (b00fee6)

## [0.174.1] - 2026-11-01

### Fixed

- **tests**: remove obsolete optional Semgrep findings guard (#3099) (9c14645)

## [0.174.0] - 2026-10-31

### Added

- **rules**: ship opt-in Semgrep packs and none-coercion advisories (#3092) (1f246ba)

### Changed

- **core**: make result collections non-optional (#3065) (a99381d)

## [0.173.7] - 2026-10-31

### Changed

- **core**: required collaborators instead of optional fields (#3081) (3d34c08)
- **ai**: null objects for the cost budget and fix progress (#3082) (e732601)

### Fixed

- **parsers**: validate required fields without stringifying null (#3073) (69abd04)
- **ai**: validate fix-suggestion metadata and parse failures (#3060) (72a9d58)
- **module-size**: report unreadable files (#3075) (b77ae27)
- **config**: reject null sections and non-mapping documents (#3074) (c15240c)

## [0.173.6] - 2026-10-31

### Changed

- **mypy**: enable None-related strictness checks (#3064) (63c7f49)
- **core**: preserve fix-retry payload fields (#1868) (#3069) (8dbc764)

### Fixed

- **core**: record structured tool inspection coverage (#3067) (d2230c6)
- **ai/review**: preserve unknown fix counts in history expanders (#3078) (b15e73e)
- **ai**: report unreadable CLI contract versions as unknown (#3077) (2cc45b0)
- **output**: preserve unknown counts when formatters crash (#3072) (514be2c)
- **ai/review**: reject null verification when reusing stored rounds (#3063) (1ff0660)
- **ai/review**: record malformed adversarial sweeps as degraded (#3061) (7be4d3c)

## [0.173.5] - 2026-10-31

### Changed

- **release**: version 0.173.4 (#3051) (37b43f3)

### Fixed

- **ai/review**: reject malformed artifact collections (#3062) (aba3bbf)
- **reporting**: reject unreported badge failures and scope baselines (#3048) (381ca89)
- **oxlint**: reject invalid reports and normalize nullable diagnostics (#3005) (#3041)
  (af235b7)
- **semgrep**: fail closed on invalid scan reports (#3004) (#3037) (ad45a2f)
- **black**: surface unmeasured E501 supplements (#3011) (#3044) (20fc4ee)
- **licenses**: fail checks when npm inventory is uncollected (#3006) (#3053) (d1e6386)
- **ci**: reject stale release candidates during publication (#3055) (f446566)

## [0.173.4] - 2026-10-31

### Fixed

- **tools**: a failed batch with no parsed issues is never clean (#3000) (#3034)
  (aca3ec1)
- **cargo-audit**: reject missing or invalid vulnerability reports (#3003) (#3036)
  (ab5e202)
- **ai**: reject unusable custom-agent answers (#3002) (#3040) (b8600dc)
- **ai**: abort checkpoint capture on enumeration failure (#3001) (#3039) (06188d2)
- **ai**: keep unmeasured post-fix checks unverified (#2998) (#3038) (aa94677)
- **cargo-deny**: keep the exit status so a failed run is never clean (#2999) (#3033)
  (0e772a2)

## [0.173.3] - 2026-10-31

### Changed

- **tools**: add registry-wide failed-run contract (#2997) (#3027) (469606c)

### Fixed

- **security**: time-box GHSA-g3hv-75wg-m249 for minimatch 3.1.5 (#3031) (#3032)
  (3d73323)

## [0.173.2] - 2026-10-30

### Changed

- **changelog**: record the #2362 and #2427 public-surface removals as breaking (#2920)
  (47d7632)
- **deps**: update dependency katex to 0.19.1 (minor) (#2992) (37b5223)
- **deps**: update dependency golangci/golangci-lint to 2.15.0 (minor) (#2991) (7f5b47f)
- **deps**: update dependency setuptools to 84.1.0 (minor) [security] (#2974) (a2dc2b5)
- add all-checks gate workflow (#2959) (c7ca041)
- **deps**: update dependency svelte to 5.57.3 (patch) (#2990) (c8f0f2a)
- **deps**: update dependency checkov to 3.4.0 (minor) (#2986) (cd2e260)
- **deps**: update dependency oven-sh/bun to 1.4.4 (patch) (#2985) (1398929)
- **deps**: update dependency astral-sh/uv to 0.13.6 (patch) (#2984) (be7a1b8)
- **deps**: update python:3.14-slim docker digest to cd89c30 (#2983) (4793c24)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to 5dd0c01 (#2890)
  (0c4e538)
- **deps**: update lgtm-hq/lgtm-ci to v0.78.1 (#2980) (8d7c611)
- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to 5049c07
  (#2957) (a8fe26a)
- **deps**: update test-tools to 5.0.5 (patch) (#2958) (452f28e)
- **deps**: update dependency golang to 1.27.3 (patch) (#2955) (7b983a2)
- **deps**: update github-actions (#2956) (3f6bf2b)
- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to 61db776
  (#2954) (8261d57)
- **deps**: update dependency checkov to 3.3.30 (patch) (#2945) (1f507d6)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.78.0 (minor) (#2951) (c4ff6e8)
- **deps**: update python:3.14-slim docker digest to fbecd46 (#2948) (341e370)
- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to 0a20c41
  (#2943) (f9842cf)
- **deps**: update python:3.14-slim docker digest to 29e1fe7 (#2944) (94c343f)
- **deps**: update ghcr.io/lgtm-hq/py-lintro docker tag to 0.173.1 (minor) (#2897)
  (c533f64)
- **deps**: update dependency astral-sh/uv to 0.13.4 (minor) (#2904) (5e7e409)
- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to e235dd0
  (#2900) (91825d3)

### Fixed

- **ci**: make review error characterization deterministic (#2989) (53dbb5d)
- **security**: repair dependency locks and images (#2977) (9bf4070)
- **ci**: temporarily switch harden-runner egress to audit (#2979) (4296843)
- **ci**: allow artifact results receiver in version hook (#2966) (2b418b2)
- **ci**: allow artifact results receiver in dogfood gate (#2964) (85d34e0)
- **deps**: update dependency @lgtm-hq/turbo-themes to 0.44.52 (patch) (#2960) (76b1b13)
- **ci**: drop the certifi .lgtm-ci-tooling grype workaround now on lgtm-ci v0.78.0
  (#2953) (91d7afe)
- **ci**: ignore certifi GHSA-6q48-6c7w-9gw2 in the lgtm-ci tooling checkout only
  (#2950) (9771108)
- **docker**: retry transient download errors in the tools image build (#2947) (e704fa8)
- **deps**: resolve the certifi and npm advisories published 2026-10-20 (#2941)
  (06ce776)

## [0.173.1] - 2026-10-20

### Changed

- **mcp**: invalidate the import caches before the second finder lookup (#2916)
  (9fc0281)

### Fixed

- **ai/review**: synthesis prompt and note say what the budget cut (#2918) (af70d13)

## [0.173.0] - 2026-10-19

### Added

- **ai/review**: skip a head the last finished round already covered (#2913) (eb7a446)

## [0.172.0] - 2026-10-19

### Added

- **ai/review**: route configured finding categories to the notes block (#2910)
  (e724bb4)
- **ci**: walk the declared fallback chain on a dead lane (ADR-0011 D) (#2907) (b85e3c7)
- **ci**: fail the review check when the run endpoint or model contradicts its lane
  (#2906) (85ee9bf)
- **ci**: drive the dogfood review from the lane manifest, selected by repo variable
  (#2901) (92d99a3)
- **ci**: add the review-lanes manifest and its resolver, inert (#2899) (a8a62a0)
- **ai/review**: show the endpoint, model verification and cost basis on the sticky
  (#2896) (6538bcc)
- **ai/review**: record endpoint, credential and reported model on each run (#2886)
  (33790c8)

### Changed

- **adr**: add ADR-0011 dogfood review lanes, provenance and degradation (#2875)
  (d9e1662)
- **ci**: name a weekly smoke row for every dogfood lane's real endpoint (ADR-0011 A)
  (#2908) (b5e322b)
- **security**: suppress GHSA-84m7-p3x7-pcfv on the semgrep-pinned mcp 1.29.0 (#2905)
  (1e684c5)
- **deps**: update test-tools to 5.0.4 (patch) (#2902) (d8447bb)
- **deps**: update dependency smol-toml to 1.9.1 (patch) (#2892) (dd15914)
- **deps**: update dependency oven-sh/bun to 1.4.3 (patch) (#2891) (6ef0fc4)
- **deps**: update dependency svelte to 5.57.2 (patch) (#2894) (22a630c)
- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to 777fb0a
  (#2888) (399c065)
- **deps**: update dependency golang to 1.27.2 (patch) (#2885) (49102fc)
- **deps**: update dependency golangci/golangci-lint to 2.14.0 (minor) (#2819) (1307233)
- **deps**: update docker/dockerfile:1 docker digest to 4edf897 (#2879) (24b4968)
- **deps**: update dependency @types/sanitize-html to 2.16.2 (patch) (#2884) (d94f999)
- **deps**: update python:3.14-slim docker digest to a2b82f3 (#2883) (f2e0afd)
- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to f7e3c13
  (#2881) (38d0f28)
- **deps**: update dependency google/osv-scanner to 2.7.0 (minor) (#2776) (99514cc)
- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to 378cdb3
  (#2717) (fd6e664)
- **deps**: update github-actions (#2779) (6825b04)
- **deps**: update dependency checkov to 3.3.29 (patch) (#2769) (3199aa7)

### Fixed

- **ai/providers**: CLI transport correctness (#2911) (64fb262)
- **ai-review**: keep a rerun's verdict and warn on a failed question pass (#2836)
  (9517671)
- **deps**: update dependency @lgtm-hq/turbo-themes to 0.44.23 (patch) (#2903) (9281499)
- **deps**: update linting tools (#2493) (ace4e4e)
- **deps**: update dependency @lgtm-hq/turbo-themes to 0.44.15 (minor) (#2492) (18ad07b)
- **deps**: update smol-toml to 1.9.0 and patch npm advisories [security] (#2861)
  (e33f35f)

## [0.171.3] - 2026-10-04

### Changed

- **deps**: update ai agent clis (#2822) (59b74fb)
- **deps**: regenerate semgrep locks on Renovate branches (#2844) (308f819)
- **renovate**: bump the html-validate docs pin in the same PR as the tool (#2843)
  (136eade)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.75.1 (patch) (#2857) (f8a52cd)

### Fixed

- **ci**: keep pinned lintro-tools digests from being swept (#2855) (dbb0d36)

## [0.171.2] - 2026-10-03

### Changed

- **deps**: update dependency yaml to 2.9.1 (patch) (#2773) (a958f6c)
- **deps**: update ghcr.io/lgtm-hq/py-lintro docker tag to 0.171.1 (minor) (#2820)
  (d04637d)
- **deps**: update dependency svelte to 5.57.1 (patch) (#2772) (4c96263)
- **ci**: create the mirror bump commit with lgtm-ci's shared signing script (#2835)
  (6f88cb4)

### Fixed

- **deps**: resolve open security advisories (#2847) (ebcac23)
- **ci**: sign candidate digest commits via lgtm-ci create-signed-commit (#2831)
  (51ce5a0)

## [0.171.1] - 2026-09-25

### Changed

- **deps**: bump the Claude Code CLI pin to 2.1.282 (#2830) (f087b43)
- **deps**: update dependency astral-sh/uv to 0.12.19 (patch) (#2768) (f4e1231)
- **deps**: update python:3.14-slim docker digest to caaf356 (#2738) (43cd867)

### Fixed

- **ai-review**: parse Opus-shaped question answers, classify and retry once (#2826)
  (9cf863f)
- **ai-review**: keep the cumulative PR spend total on every state path (#2817)
  (1796e58)

## [0.171.0] - 2026-09-25

### Added

- **ai-review**: two review slots and a per-PR review budget (#2811) (ae22696)

## [0.170.0] - 2026-09-24

### Added

- **ai/review**: request a review round from a pull-request comment (#2806) (b9bfb95)

### Changed

- drop the githubapp.com egress grants harden-runner v2.21.1 makes redundant (#2809)
  (8c85744)
- request a CodeRabbit review on bot-authored PRs (#2801) (ef5a052)

## [0.169.1] - 2026-09-24

### Fixed

- **tests**: freeze the clocks behind two wall-clock flakes (#2791) (9e66208)

## [0.169.0] - 2026-09-24

### Added

- **ai/review**: delta rounds — from round two a `--pr` review's chunk calls embed the
  change since the last recorded round's head (restricted to the pull request's own
  files; the whole-PR hunk stays what the gates and budgets see) instead of the whole
  diff; a prior finding is resolvable only on a line the round re-read; files with an
  open finding are re-read every round; a rewritten branch, a merged-in base, a missing
  prior head or an uncomputable range falls back to a full read and the sticky says
  which; every finding on the JSON surface carries a stable `finding_id` taken from the
  match (#2627).

### Fixed

- **ci**: pin kimi-k3 and glm-5.3-flash smoke rows and log empty bodies (#2784)
  (f2e2e71)

## [0.168.4] - 2026-09-24

### Changed

- **deps**: update ai agent clis (#2767) (bedee33)
- **deps**: update lockfile (#2782) (1814c64)
- **deps**: update ghcr.io/lgtm-hq/py-lintro docker tag to 0.168.3 (minor) (#2778)
  (4adab22)
- **deps**: update test-tools to 5.0.1 (patch) (#2774) (2c0035d)

### Fixed

- **ci**: sign and attribute the mirror bump commit and stop racing its merge (#2763)
  (c456c0b)

## [0.168.3] - 2026-09-21

### Changed

- **ai/review**: a `--pr` review reads the pull request's head — fetched into a private
  ref and checked out in a temporary worktree that is the working directory of every CLI
  call and is removed when the run ends — never the tree the command runs in; without a
  clone, or when the head cannot be fetched, the run has no tree: every call runs in an
  empty temporary repository and without tools, recorded as a `no_tree_for_agent`
  degradation; the ambient checkout is never the fallback (#2733).

### Fixed

## [0.168.2] - 2026-09-21

### Fixed

- **ci**: let the provider smoke download uv under the egress block (#2745) (5851348)

## [0.168.1] - 2026-09-21

### Changed

- **deps**: update ghcr.io/lgtm-hq/py-lintro docker tag to 0.152.3 (minor) (#2502)
  (d458a1e)
- **ai/review**: the repository-context section admits every eligible changed text file
  (a workflow, a config, a doc), not only source code, so a one-file workflow PR no
  longer reviews from the hunk alone (#2731).

### Fixed

- **ai/review**: a chunk that hits the CLI transport's per-call turn limit now retries
  single-shot (no generated questions, no tools) instead of repeating the same call, and
  a run whose every chunk reviewed nothing skips the synthesis narrative, is reported as
  a stopped run and exits 1 (#2731).

## [0.168.0] - 2026-09-21

### Added

- **ai/review**: a per-round verification pass (#2728, lintro-ops milestone 0 step
  0.11): one provider call after the synthesis pass and before the severity gates asks
  the run's own model to refute every P1 and every low-confidence finding against its
  cited code. A refuted finding is dropped and recorded with the verifier's evidence; a
  weakened P1 moves to P2 with the new `refutation_weakened` reason; a confirmed finding
  is marked `verified`. New `review.verify` mode (`off` / `p1` / `p1+low-confidence`,
  default `p1+low-confidence`), a `verification` block in the JSON output, `refuted` /
  `verified` run-record counts, a `verification` timing phase, a `verification_failed`
  narrative degradation and a shared note on every surface.

### Changed

- **ai/review**: the built-in chunk and synthesis passes no longer apply the P1 and P2
  evidence gates at parse time; the round's findings are gated once in the finalizer,
  after the verification pass, so the gates read the verified severities (#2728).
  Custom-agent findings are exempt from both the verifier and the round-level gates.

## [0.167.0] - 2026-09-20

### Added

- **ai/review**: gate unevidenced test-gap and contract-drift P2s to P3 (0.10) (#2729)
  (6043b5e)
- **ai/review**: a P2 evidence gate beside the P1 gate: a `test-gap`, `contract-drift`
  or `code-smell` finding reported at P2 without diff-local evidence (`evidence_style`
  other than `diff_local`) is moved to P3 at parse time, recorded on the finding as
  `severity_downgrade_reason: p2_unevidenced`, counted as `downgraded_p2` on the run
  record, and named on the terminal, the review body and the sticky beside the existing
  P1 downgrade notice (#2723)

### Changed

- **ai/review**: the severity prose in the system prompt and the output rules defines P2
  as verified incorrect behaviour on a reachable input or a documented contract the
  change makes false; "incomplete test coverage" and "contract drift" are no longer P2
  criteria, and a test gap is P3 unless the PR claims to fix a bug it does not test
  (#2723). The P1 gate's rewrite now also carries
  `severity_downgrade_reason: p1_no_failure_scenario`
- **ai/review**: review-state schema v4. Category labels are canonicalized at parse time
  (`TEST_GAP`, `test gap` → `test-gap`) and finding fingerprints are computed over the
  canonical label, so a finding record persisted by a v2/v3 state may carry a hash the
  current parser cannot reproduce; instead of migrating, every open record read from a
  pre-v4 blob is archived as `rebaselined` — kept for history, never matched, never
  counted as open or fixed — and the first round after the upgrade reports the
  still-present findings as new once, with the count named in the sticky's findings
  heading (#2723)

## [0.166.0] - 2026-09-20

### Added

- **ai/review**: review rubric and once-per-run generated questions (step 0.9) (#2725)
  (95e27b3)
- **ai/review**: every chunk prompt now reviews against a short severity-by-behaviour
  rubric plus questions generated once per run for the PR under review (one extra
  provider call over the redacted whole-PR diff, title and body; shared by all chunks;
  `ai.review_generated_questions` turns it off). The questions are surfaced in the JSON
  output, the run record and `--show-checklist all`; a failed pass degrades the run to
  the rubric alone and is recorded as `GENERATED_QUESTIONS_FAILED` (#2720)

### Changed

- **ai/review**: the output rules no longer ask the model to echo the checklist or to
  answer questions; a question or rubric item restated as a finding is out of scope, and
  the depth-2 per-chunk question generator is replaced by the once-per-run pass (#2720)

### Removed

- **ai/review**: the built-in checklist corpus is trimmed to its evidence-backed core
  (logic bugs, silent failures, security, integration; 26 items removed), and the
  generated corpus JSON Schema with its generator script and drift test are gone — the
  loader's validation against the Python enums is the only authority (#2720)

## [0.165.0] - 2026-09-17

### Added

### Changed

- **deps**: pin lgtm-ci to v0.74.5 (#2718) (5961563)

## [0.164.0] - 2026-09-17

### Added

- **ai/review**: diff-bounded finding gate: a chunk finding whose line lies outside
  every hunk of the chunk's diff is dropped before the P1 evidence gate, one within
  `ai.review_diff_gate_lines` lines of a hunk (default 3) is re-anchored to the nearest
  changed line, and occurrences are checked individually; counts are reported as
  `findings_dropped_by_reason.outside_diff`, `findings_reanchored` and
  `findings_unanchored` in the JSON output and `dropped_outside_diff` on the run record
  (#2711, lintro-ops milestone 0 step 0.7)

- **ai/review**: the chunk prompt carries a read-only repository context section: the
  post-change (head-side) content of the chunk's files, whole or as definition windows
  around the hunks, plus one-hop importers and sibling tests among the PR's changed
  files, fenced and redacted like the diff and preceded by an "understanding only,
  findings only on changed lines" instruction; budget `ai.review_context_tokens`
  (default 6000, 0 disables), tokens reported as `token_usage.context` and on the run
  record (#2714, lintro-ops milestone 0 step 0.8)

### Changed

- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to 6e8f529
  (#2716) (609f1b0)
- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to 7359dfe
  (#2507) (f128661)

## [0.163.0] - 2026-09-16

### Added

- **ai/review**: every CLI call is bounded per provider: Claude gets
  `--tools Read,Grep,Glob` (a required contract flag, so a binary without it is refused
  before any session) and `--max-turns N` (accepted but unadvertised, so sent with the
  unknown-option backstop), codex and cursor keep their read-only modes; the limit
  follows the call's kind (12 for review-type calls, 1 for summary and fix) unless
  `ai.transports.cli.max_turns` overrides it; a call that hits the limit twice records a
  `turn_limit_reached` coverage degradation and leaves the chunk's files for a later
  round; the review prompt states what the readable tree holds
  (`ReviewContext.checkout`: the base ref for a CI PR review, the change itself for a
  branch or uncommitted review, or a request to check when undetermined) and that the
  diff is authoritative; under Claude's shell-less tool surface the delegated `git diff`
  opt-in is ignored for oversized chunks (redacted diff embedded, recorded as
  `delegated_diff_embedded` on the run) (#2685, lintro-ops milestone 0 step 0.6)

### Changed

- **deps**: pin lgtm-ci to v0.74.4 (#2710) (584eedc)

## [0.162.0] - 2026-09-16

### Added

- **ai/review**: `ai.review_synthesis_diff_tokens` (default 24000) gives the cross-chunk
  synthesis pass its own input budget, clamped to the context-window remainder, instead
  of the per-chunk budget; the `synthesis` JSON block records the call's input and
  output tokens, the output limit it ran under, the input budget, the estimated prompt
  size and how many changed files reached the prompt; the persisted run record carries
  `synthesis_degraded` so the sticky's run history marks such a round, without feeding
  the convergence guard (#2704)

### Changed

- **release**: record the #2633 scenario runs and close out the validation runbook
  (#2698) (3996683)

## [0.161.0] - 2026-09-16

### Added

- **ai/review**: review every transport in small parallel file-group chunks
  (`ai.review_chunk_diff_tokens`, default 7000) with a findings-only chunk contract; the
  synthesis pass now runs by default on every round and writes the summary, walkthrough
  and verdict reasoning, merges duplicate findings (`duplicates_merged` in the
  `synthesis` JSON block) and reports cross-file findings; inline threads are posted for
  P1/P2 only, with P3 nits listed in the sticky comment; per-call wall time and
  transport-reported turns are recorded in the chunk timings (#2680, lintro-ops
  milestone 0 step 0.5)
- `lintro review` reviews a single file that exceeds the per-chunk target whole, up to
  the context-window remainder, and records a `diff_truncated` coverage degradation when
  the file had to be cut. The synthesis JSON block carries `narrative_missing` when the
  synthesis answer lacks its required summary or verdict.
- **ai/review**: `merged_duplicates` on a finding in `lintro review --output json`,
  naming each finding a duplicate merge folded into it so the lifecycle ledger keeps
  their records open. Present only on a finding a merge actually folded into, elided
  when empty, and not carried in the MCP payload (#2683)

### Changed

- **docker**: verify images against the nested lgtm-ci signer and the cosign bundle
  format (#2652) (c60e6ae)
- **deps**: pin lgtm-ci to v0.74.3 (#2703) (602482e)
- **release**: stop arming auto-merge on version PRs (#2699) (349cdbe)
- **pr**: enforce a 90-character PR title limit before merge (#2686) (3225606)
- **release**: checkpoint prerelease 0.160.3rc4 (#2633) (#2684) (95ea5ea)
- **release**: checkpoint prerelease 0.160.3rc3 (#2633) (#2681) (b96e987)
- **release**: checkpoint prerelease 0.160.3rc2 (#2633) (#2679) (1a2aaec)
- **ci**: bump every lgtm-ci pin to v0.74.2 and protect the publish workflows from
  auto-rerun (#2678) (6906686)
- **release**: allow the attestation-store host in the Docker promote job (#2676)
  (48d287a)
- **release**: checkpoint prerelease 0.160.3rc1 (#2633) (#2675) (8ce0078)
- **release**: add the validation channel switch, fault injection and the S1-S4 runbook
  (#2672) (88e9ca4)
- **audit**: read the Homebrew version from the formula url when no version stanza
  exists (#2674) (4f3e0ec)
- **ci**: bump every lgtm-ci pin to v0.74.1 (#2671) (4925b8b)
- **release**: add the release recovery entry workflow (9eb6506)
- **npm**: verify binaries and packed files before publishing to npm (d7d796a)
- **ci**: bump every lgtm-ci pin to v0.74.0 (#2666) (cabcf90)
- **test**: run the bats suites in CI and gate merges on them (#2665) (dc784be)
- **release**: notify on failed tag runs and document the gated release (9bc371b)
- **release**: allow Sigstore egress for the dist attestation and cut checkpoint
  0.160.3a4 (#2562) (5118a8a)
- **release**: checkpoint prerelease 0.160.3a3 (#2562) (#2662) (3e5f363)
- **ci**: bump every lgtm-ci pin to v0.73.2 (#2661) (ddba512)
- **release**: checkpoint prerelease 0.160.3a2 (#2562) (#2660) (522e9b4)
- **release**: gate every publish behind verified, attested artifacts (#2659) (870b69b)
- **release**: stage Docker images before the pypi gate and promote by digest (#2658)
  (00666b6)
- **ci**: bump every lgtm-ci pin to v0.73.1 (#2657) (14f55ab)
- **release**: split build-binary.yml into build and publish stages (#2655) (1a84107)
- **ci**: bump every lgtm-ci pin to v0.72.0 (#2656) (fab87de)
- **ci**: bump every lgtm-ci pin to v0.71.0 and grant the build-dist attestation
  permissions (#2653) (fafef7a)
- **ai/review**: the chunk answer is `findings` and `flagged_files` only; the
  `file_assessments` and `checklist` keys are gone from the review JSON and the MCP
  payload, and `pr_summary` / `verdict_reasoning` come from the synthesis pass (null
  when it did not run or failed); `review.synthesis.enabled` defaults to `true`;
  `ai.max_parallel_calls` is clamped to 3 on the CLI transport unless set explicitly
  (#2680)
- **ai/review**: with `review.synthesis.enabled: false`, or when the synthesis call
  fails, `summary` is empty where earlier releases joined the per-chunk summaries, so
  the sticky's Summary section renders nothing; the findings, TL;DR and verdict surfaces
  are unaffected (#2683)

### Deprecated

- **ai/review**: `ai.cli_max_diff_tokens` (use `ai.review_chunk_diff_tokens`) and
  `ai.cli_max_findings_per_call` (no-op) are still accepted with a warning; both are
  removed not before 2026-10-15 (#2680)

### Removed

- **ai/review**: the enforced per-call findings cap (`findings_cap_applied`, the
  `findings_cap` degradation field, the tighter-cap retry); the
  `ai.cli_max_findings_per_call` key itself stays a deprecated no-op (see Deprecated).
  An oversized chunk answer splits the chunk by file and reviews each half instead
  (#2680)

### Fixed

- **ai/review**: stop classifying 4xx provider prose as output exhaustion (#2701)
  (a1704f5)
- **ai/review**: a truncated or failed synthesis pass no longer makes a review
  "partial": `findings_coverage_complete` now tracks per-file finding depth only, so the
  CI check no longer exits 1 on a complete review whose whole-PR narrative pass saw part
  of the diff; the synthesis note says that cross-chunk duplicate merging may be
  incomplete (#2702)
- **ai/review**: a duplicate merge no longer marks live findings resolved in the
  lifecycle ledger. The survivor carries each finding the merge folded into it, and the
  matcher pairs those prior records to the survivor per record rather than per
  fingerprint, so a merged-away finding is carried forward open instead of being stamped
  "Addressed" while the defect is still live (#2683)

## [0.160.2] - 2026-09-14

### Fixed

- **docker**: enable provenance and SBOM on the three release images in every publish
  path (#2640) (936732a)

## [0.160.1] - 2026-09-13

### Fixed

- **ci**: raise the GHCR prune legs' timeout to 30 minutes (#2647) (b9c1f5c)

## [0.160.0] - 2026-09-13

### Added

- **tools**: every mutating capability declares CHECK (#2635) (8d5d658)

### Changed

- Every mutating capability declares `CHECK`, so the central verify pass covers every
  formatter and is the only source of residuals; rustfmt's private post-format recheck
  and dotenv-linter's per-file recheck are gone, and the console no longer guesses a
  remaining count from a tool's prose output (#2607). `lintro check` tool selection is
  unchanged — it already ran the four formatters; the `CHECK` capability is read by the
  fmt run's verify pass, not by check-run selection.

## [0.159.7] - 2026-09-13

### Fixed

- **ci**: coerce the GHCR prune min-age dispatch input to a number (#2645) (ef73a30)

## [0.159.6] - 2026-09-13

### Fixed

- **ci**: pass min-age-days to the GHCR prune as a bare expression (#2641) (d909828)

## [0.159.5] - 2026-09-13

### Changed

- **adr**: reconcile ADR-0010 with the verification issue and the milestone plan (#2636)
  (ae5e76c)

### Fixed

- **npm**: dist-tag reconcile no longer aborts live re-runs under OIDC (#2637) (84ae03b)
- **npm**: a live re-run of the npm publish no longer aborts at the first
  already-published package (#2631). The dist-tag reconcile now reads before it writes
  (`npm dist-tag ls`), treats "tag already correct" as success, and — when the tag
  really has drifted and the OIDC trusted-publishing token refuses the write — warns per
  package, publishes the remaining packages, and fails at the end instead of stranding
  the release half-published.

## [0.159.4] - 2026-09-13

### Fixed

- **ci**: report the GHCR cleanup verdict on main and auto-file failures (#2628)
  (67cba5b)
- **release**: drop the dead TestPyPI lane (#2618) (b8f104c)

## [0.159.3] - 2026-09-13

### Changed

- **release**: version 0.159.2 (#2625) (e6de0c1)
- **core**: two tools that can rewrite the same file never share a parallel batch
  (#2606). Overlap is computed from the run-scoped candidate files each mutating tool
  would actually be handed, canonicalised with `realpath`, so `Cargo.toml` relates to
  `*.toml` and `*.py` relates to `test_*.py` — comparisons a glob-string test never
  found. A project-scoped writer (`partitionable=False`, or a claim with no patterns), a
  name the registry cannot resolve, and a run with no scan paths all split the batch
  rather than risk a lost write. Read-only capabilities never conflict, so
  `lintro check`, `format --dry-run` and the verify pass batch exactly as before. This
  replaces the temporary one-tool-at-a-time mutation phase: a `format` run is parallel
  again, inside batches the scheduler has proved independent.
- **core**: for two tools that contend over one scope the **winner** is the authority —
  it runs last, so where both rewrite a file its layout is the one left on disk, and
  every other tool's `FORMAT` is recorded as demoted for that scope while its `CHECK`
  stays enabled (#1744). The winner is chosen by a configured override, then `FIX`
  before `FORMAT`, then fewer mutating capabilities, then tool id, and the decision is
  re-resolved on every run. `lintro check --explain-order`, `lintro doctor` and
  `lintro init` name the winner, the loser, the scope and the rule. The record sets
  order and reporting; the one per-tool format switch that exists today (ruff's, when
  black is selected) still follows the pre-existing ruff/black policy until a follow-up
  wires it to the record.
- **config**: new `execution.precedence`, a list of `[winner, loser]` tool pairs that
  overrides the derived write precedence. Contradictory pairs fail planning with a
  message naming both tools and the config key, rather than falling back silently.

### Fixed

- **core**: overlapping mutators never share a batch; precedence, demotion, idempotence
  (#2621) (6355d4e)

## [0.159.2] - 2026-09-13

### Fixed

- **release**: skip the mirror bump with a warning until `MIRROR_REPO_TOKEN` exists
  (#2623) (2bac2a4)
- **ci**: resolve the nightly dogfood image at run time (#2619) (1954fd2)

## [0.159.1] - 2026-09-13

### Fixed

- **release**: call mirror-release from the tag publish pipeline (#2617) (27518dd)

## [0.159.0] - 2026-09-13

### Added

- **core**: run format as mutate-then-verify with a fingerprint-narrowed verify pass
  (#2452) (44026a7)
- **core**: `lintro format` (alias `fmt`) now runs as a mutate-then-verify pipeline.
  Every mutating capability (`FIX`, `FORMAT`) runs in derived DAG order, and then a
  single verify pass runs the `CHECK` capability of the same tools; for every mutator
  that declares `CHECK`, that one pass is the run's authoritative residual count, and
  the private post-fix re-lints taplo and sqlfluff carried are deleted. A per-tool
  self-verify could not see cross-tool interference — if ruff fixes a file and prettier
  then reformats it, ruff's own post-fix lint has already run — so counts reported after
  a multi-tool format run are now measured once, at the end, over the final bytes on
  disk. Format-only tools (prettier, oxfmt, rustfmt, shfmt) do not declare `CHECK`, so
  they are not verified centrally and keep their own result contract until the follow-up
  that makes every mutator declare it (#2607). The verify pass is narrowed by file
  fingerprint: only files whose stat moved between a pre- and post-mutation snapshot are
  re-checked, degrading to every file handed to a mutating capability when fingerprints
  cannot be trusted. `lintro check` stays read-only — no snapshot, no verify pass — and
  so does `format --dry-run`.
- **core**: a tool whose residual the verify pass could not measure — its `CHECK`
  crashed, timed out or was skipped — now reports **residual unknown**, a third state
  beside "clean" and "N remaining". The run fails, the summary prints `unknown` in the
  count columns with the reason beside it, and the JSON report carries
  `"remaining": null`, `"net_resolved": null` and `"residual_unknown": true`. An
  unmeasured residual is never presented as a measured after-count.

### Changed

- **core**: the mutation phase of a `format` run executes one tool at a time. Batching
  and derived DAG order are unchanged, but two mutating capabilities are never in flight
  at once, so one tool's write can no longer be lost to another's. `lintro check` and
  the verify pass keep the full parallel fan-out. A bridge until the scheduler keeps
  overlapping mutators out of the same batch (#2606).
- **output**: the before-minus-after figure is labelled **net resolved**, not "fixed" —
  it is the difference between two measurements, not any tool's reported fix count, and
  a finding one tool fixed and another reintroduced nets out of it. In the console the
  summary column reads `Net Resolved`, the totals row reads `Net Resolved (Native)`, the
  plain-text report line reads `Total Net Resolved:` and the final status line reads
  `N net resolved`. "Fixed" is kept where a tool reports its own fix count.
- **output**: the machine-readable reports gain `summary.total_net_resolved`, a result's
  `net_resolved`, the JSONL stream's `net_resolved_count` and the MCP tool summary's
  `net_resolved`. Nothing is removed: every existing key is still emitted with the same
  value, so no consumer breaks.
- **plugins**: `DEFAULT_EXCLUDE_PATTERNS` moved to `lintro.utils.path_filtering` and is
  now a `tuple[str, ...]` instead of a `list[str]`. It is still re-exported from
  `lintro.plugins.base` and `lintro.plugins.file_discovery`, so imports keep working,
  but out-of-tree callers that mutated it (`DEFAULT_EXCLUDE_PATTERNS.append(...)`) or
  concatenated a list to it (`DEFAULT_EXCLUDE_PATTERNS + [...]`) must copy it first:
  `list(DEFAULT_EXCLUDE_PATTERNS) + [...]`.

### Deprecated

- **output**: `summary.total_fixed`, a result's `fixed`, the JSONL stream's
  `fixed_issues_count` and the MCP tool summary's `fixed_count` are deprecated in favour
  of `summary.total_net_resolved`, `net_resolved`, `net_resolved_count` and
  `net_resolved`. Both spellings carry the same value; the old ones are removed in a
  later release. The figure is a before-minus-after difference, not a tool's own fix
  count, and the new names say so.

### Removed

- **plugins**: `VerifyMode.ALWAYS` (`lintro.tools.core.fix_runner`). Since the run-level
  verify pass measures the residual once after every mutating tool has run, a per-file
  re-lint after a failed fix could only report an earlier, less accurate number.
  Out-of-tree plugins using it should declare `VerifyMode.AFTER_SUCCESS`.

### Fixed

- **core**: the run totals no longer present an unmeasured residual as a measured zero.
  A tool in the residual-unknown state is excluded from `total_net_resolved` and
  `total_remaining` (its pre-fix findings still reach `total_issues`), the TOTALS table
  gains a `Residual Unknown (tools)` row plus a line naming them, and the JSON summary
  gains `residual_unknown_tools`. Before this the table could print "Remaining Issues 0"
  directly under a tool row reading "unknown".
- **core**: `lintro badge` and the severity baseline classify a "nothing was examined"
  result by the structured `no_files` flag instead of its message. Bandit nulls its
  output for that case, making it byte-identical to a clean pass, so the prose heuristic
  could not tell them apart; it is kept underneath the flag for producers that do not
  set it yet.
- **pip-audit**: a file discovery matched and pip-audit declined — a `setup.py` inside
  an importable package — is no longer reported as "no files matched". The flag is
  dropped from that branch and the message says the matched paths held nothing
  auditable.
- **core**: a verifying tool whose `CHECK` timed out is no longer read as a verdict. A
  multi-root aggregator such as golangci-lint returns one result carrying the findings
  the roots that finished produced plus `timed_out=True`; the run-level verify pass now
  treats that partial answer as no answer, so every pre-fix finding survives and the run
  reports a failure instead of counting the difference as fixed.
- **tools**: the hand-built "nothing was examined" results now carry the structured
  `no_files` flag. The framework's own early return
  (`lintro.plugins.execution_preparation`) stamps it for every tool whose discovery
  matched nothing, and these thirteen wrappers stamp the results they build themselves:
  actionlint, bandit, cargo-audit, cargo-deny, clippy, golangci-lint, mypy, osv-scanner,
  rustfmt, stylelint, trufflehog, typos and yamllint. The summary table reads the flag
  before falling back to matching the message text, so a tool whose wording the suffix
  list does not recognise is still annotated. Two shapes are deliberately not covered
  and are still classified by their message: wrappers that decline to run at all without
  setting `skipped` (vale and commitlint emit a `Skipping <name>: ...` result), and
  pip-audit's declined-after-match branch, which matched files and refused them rather
  than finding none.

## [0.158.0] - 2026-09-12

### Added

- **ci**: weekly provider API smoke, manual-only CLI smoke, replay fixtures (#2614)
  (81378a4)

## [0.157.1] - 2026-09-12

### Fixed

- **cargo**: resolve nested workspaces and reject parent package-only roots (#2539)
  (e7d1e4a)

## [0.157.0] - 2026-09-12

### Added

- **ai**: present providers without a default (#2150) (42c4a93)

## [0.156.4] - 2026-09-12

### Fixed

- **ci**: refuse to promote a tools-image candidate built from a stale manifest (#2542)
  (c6dda8c)

## [0.156.3] - 2026-09-12

### Fixed

- **mcp**: build the binary in package mode and bundle the MCP SDK (#2593) (9055f33)

## [0.156.2] - 2026-09-12

### Fixed

- **review**: wait for the exact-head lint report and keep the header note (#2587)
  (27651f8)

## [0.156.1] - 2026-09-12

### Changed

- **adr**: record the review shape and protocol decisions as ADR-0010 (#2588) (b5097a3)

### Fixed

- **ai**: wrap the CLI batch fix schema and surface provider errors (#2592) (c64d0df)

## [0.156.0] - 2026-09-11

### Added

- **release**: drop the Intel and universal macOS binaries (#2585) (cf65e74)

### Changed

- **release**: point Intel Mac npm users at Homebrew or PyPI and send the tap a single
  macOS checksum (#2579)

### Removed

- **release**: drop the macOS `x86_64` and universal binaries; Apple silicon keeps the
  prebuilt binary (#2579)

## [0.155.0] - 2026-09-11

### Added

- **review**: gate inline posting on finding confidence and route notes to the sticky
  (#2583) (1b0e60f)

## [0.154.1] - 2026-09-11

### Fixed

- **review**: stop emitting positive checklist confirmations as findings (#2581)
  (197120e)

## [0.154.0] - 2026-09-11

### Added

- **review**: feed the untrusted lint job's report to the dogfood review (#2576)
  (9adae8f)

### Changed

- **release**: ship lintro and pygments as bytecode in the binary builds (#2568)
  (ffa6c03)

## [0.153.9] - 2026-09-11

### Fixed

- **discovery**: stop excluding source files whose name contains "cache" (#2575)
  (ffabb0e)

## [0.153.8] - 2026-09-11

### Fixed

- **pytest**: honour per-invocation options when building the check command (#2543)
  (b9842f1)

## [0.153.7] - 2026-09-11

### Fixed

- **ci**: make a plain build-binary dispatch side-effect free and check caller grants
  (#2563) (f796b0f)

## [0.153.6] - 2026-09-10

### Fixed

- **ai/review**: fit the sticky archive and count pruned fixed rows honestly (#2544)
  (79a6640)

## [0.153.5] - 2026-09-10

### Fixed

- **ci**: resume AI review reruns, cap the job at 38 minutes, serialise it, and honour
  Retry-After (#2547) (83f2bcc)

## [0.153.4] - 2026-09-10

### Fixed

- **ai/review**: record the findings cap only when a chunk actually hits it (#2564)
  (f9edc68)

## [0.153.3] - 2026-09-10

### Fixed

- **ai/review**: degrade to the main pass when a deeper `call_ai` pass fails (#2545)
  (664fdb5)

## [0.153.2] - 2026-09-10

### Fixed

- **ci**: wire Tier 2 AI CLI smoke auth and egress like the dogfood review job (#2536)
  (de2407e)

## [0.153.1] - 2026-09-10

### Changed

- **ai/providers**: add the registry parity suite and per-provider test packages (#2538)
  (f2e8215)

### Fixed

- **release**: skip the version PR only when the last tag publish failed at startup
  (#2551) (0568fa1)

## [0.153.0] - 2026-09-10

### Added

- **tools**: add checkov Infrastructure-as-Code security scanner (#1156) (0fd27db)

### Changed

- **ai**: prove fallback overlap structurally instead of by wall clock (#2540) (32ed58e)
- **ai/config**: nest provider-specific settings under ai.providers (#2471) (711690a)
- **ci**: derive pinned action SHAs in workflow tests from the workflow files (#2531)
  (a711fb7)

### Fixed

- **ci**: restore permissions: {} on publish-pypi-on-tag (#2524) (98c720b)
- **golangci-lint**: propagate `timed_out` through the merged fix result (#2541)
  (1014ae7)
- **release**: gate the version PR on the last tag publish being green (#2534) (ef0804e)

## [0.152.9] - 2026-09-09

### Changed

- **tests**: keep assertpy with an import guard and a designated fallback (#2468)
  (223f76f)

### Fixed

- **ai/review**: classify the claude cli session-limit error as quota, not
  `server_error` (#2529) (d84f0e7)
- **ai/providers**: pass model through the CLI streaming fallback and default cursor to
  cli transport (#2527) (648ac4d)

## [0.152.8] - 2026-09-09

### Changed

- **tsc**: restore the `set_options` validation tests removed by #2427 (#2525) (a382c9c)

### Fixed

- **deps**: restore astro 7.2.9 in the docs site (#2526) (32b7115)

## [0.152.7] - 2026-09-09

### Changed

- **deps**: override smol-toml to 1.8.0 to clear GHSA-7w5x-hrqm-74c2 (#2520) (c0297e5)

### Fixed

- **release**: grant actions: read on the homebrew-tap caller job (#2518) (3e37ec7)

## [0.152.6] - 2026-09-09

### Fixed

- **ci**: give the AI Review job a 120-minute budget for large diffs (#2508) (f51c971)

## [0.152.5] - 2026-09-09

### Changed

- **deps**: update lintro-ai-tools docker digest to 5dfda12 (#2496) (2e3e2bd)
- allow the hosted-compute watchdog hosts on the linux binary job (#2487) (5d5572a)

### Fixed

- **ci**: grant actions:read at the publish caller; upgrade httpx2 (#2503) (4522f34)

## [0.152.4] - 2026-09-09

### Changed

- **deps**: renovate bump (#2486) (af2d97b)
- **deps**: update rust-lang/rust to 1.98.1 (#2465) (cbe03f5)

### Fixed

- **ci**: pin the lintro-tools image built from main's rustc 1.98.1 manifest (#2499)
  (e8d2293)

## [0.152.3] - 2026-09-09

### Changed

- **deps**: update svelte to 5.57.0 (#2474) (65ef998)
- **deps**: renovate bump (#2463) (0e250b8)
- **deps**: renovate bump (#2462) (8dc9d05)
- **deps**: renovate bump (#2469) (2f89251)

### Fixed

- **deps**: update dependency astro to 7.2.8 (patch) [security] (#2483) (54c5a5e)

## [0.152.2] - 2026-09-08

### Fixed

- **ai**: normalize the codex review schema for OpenAI strict mode (#2480) (79acce7)

## [0.152.1] - 2026-09-08

### Changed

- **ai**: close out the #2473 dogfood review test gaps (#2477) (06727fa)
- **ai**: invoke the codex installer and session restore steps (#2476) (1db5c04)

### Fixed

- **ai**: pass the codex review schema as a file path (#2478) (63ec662)

## [0.152.0] - 2026-09-08

### Added

- **ci**: add Codex subscription and z.ai GLM lanes to dogfood AI review (#2473)
  (f758656)

### Changed

- **deps**: update ghcr.io/lgtm-hq/py-lintro docker tag to 0.147.7 (patch) (#2467)
  (6595048)
- **deps**: update lintro-ai-tools docker digest to b5f7f65 (#2466) (527b6cc)
- **deps**: update lintro-ai-tools docker digest to b5f7f65 (#2466) (6cb9930)
- **deps**: renovate bump (#2461) (930b30f)
- **deps**: renovate bump (#2460) (a66be9f)
- **ai/providers**: make plugin metadata the single source for doctor, pricing and
  validation (#2453) (83a21e0)
- **deps**: update devalue to 5.9.2 (#2459) (5164734)
- **deps**: tools digest bump (#2458) (08bc361)
- **deps**: update astral-sh/uv to 0.12.10 (#2457) (c6e3f3f)
- **deps**: renovate bump (#2454) (e1ff951)
- **deps**: renovate bump (#2448) (4afd6ae)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.69.8 (patch) (#2455) (000634e)
- **deps**: renovate bump (#2423) (1857c96)
- **deps**: renovate bump (#2451) (573acc3)
- **deps**: renovate bump (#2424) (3df2c20)
- **deps**: renovate bump (#2234) (f8ea406)

## [0.151.4] - 2026-09-07

### Changed

- **ai/providers**: migrate providers behind the registry (#2425) (ebd532f)

### Fixed

- **deps**: update linting tools (#2232) (2c40d98)

## [0.151.3] - 2026-09-07

### Fixed

- **ci**: refuse live npm dispatches that cannot authenticate and stop retrying e404
  (#2443) (6544350)

## [0.151.2] - 2026-09-07

### Changed

- **deps**: pin lintro-tools image digest to c46c3aea (#2445) (762fc2c)

### Fixed

- **ci**: make the binary release jobs idempotent and the asset swap atomic (#2440)
  (452302c)
- **ci**: give the dogfood gate's version probe 120s (#2444) (a41e739)

## [0.151.1] - 2026-09-07

### Fixed

- **ci**: gate semgrep lockfile drift in ci and drop the dead renovate tasks (#2439)
  (f7ee955)

## [0.151.0] - 2026-09-07

### Breaking (recorded retroactively, 2026-10-20)

- **core**: #2427 made tool order derive from declared capabilities. Hard breaks:
  `list-tools --show-conflicts` is gone (use `lintro check --explain-order`), and the
  `ToolDefinition.priority` / `conflicts_with` plugin fields are removed.
- **core**: #2427 also retired the config keys `execution.tool_order`,
  `execution.tool_order_custom`, `execution.tool_priorities` and
  `[tool.lintro.post_checks]`. Leftover keys are ignored. Only the flat `[tool.lintro]`
  form and `[tool.lintro.post_checks]` log an unknown-key warning on a run; a nested
  `[tool.lintro.execution]` table and `.lintro-config.yaml` drop them silently, so run
  `lintro config validate` to find them. See
  `docs/configuration.md#tool-ordering-configuration`.

### Added

- **core**: make derived DAG ordering authoritative, delete priority scalars (#2427)
  (d9d49e2)

### Changed

- **ai/review**: decompose RunRecord into nested value objects (#2419) (e2c2541)

## [0.150.0] - 2026-09-07

### Added

- **tools**: add cppcheck for C/C++ static analysis (#1157) (65ca506)

### Changed

- **ai/review**: single comment-lifecycle owner, v1 state paths retired (#2412)
  (ad046a1)

## [0.149.0] - 2026-09-07

### Added

- **core**: shadow-mode diff of derived vs current tool order (#2422) (6aacad4)

## [0.148.1] - 2026-09-07

### Changed

- bump harden-runner to v2.21.1 and lgtm-ci to v0.69.6 (#2431) (ccdca32)

### Fixed

- **review**: address retro AI review findings from the Cursor outage (#2429) (d50415b)

## [0.148.0] - 2026-09-07

### Added

- **plugins**: declare claims, capabilities and scope on all tools (#2420) (d80f0c3)

### Changed

- **ai/providers**: provider plugin contract and adr (#2421) (e14e9d7)
- **tools**: delete the definition shims, discover per-tool packages (PR K) (#2409)
  (e0f3786)
- **ai/review**: one body-assembly pipeline for github comments (#2411) (33c5501)

## [0.147.7] - 2026-09-07

### Changed

- **tools**: move the last 7 definitions and the ts-checker family (PR J) (#2408)
  (92d5476)
- **ai**: split the CLI capability guard out of `cli_transport` (#2414) (2a6e5a0)
- **ai/review**: one contract module for github comment invariants (#2407) (6ce23df)
- **ai**: drop argv command inference from transcript filenames (#2415) (65918df)
- **ai**: reconcile manifest-name vocabularies in chunker and classifier (#2413)
  (e2e9391)
- **tools**: move 10 more definitions into per-tool packages (PR I) (#2406) (6ce6325)
- **ai**: the review session owns provider lifetime and closes it once (#2405) (a11b64a)
- **tools**: move 12 more definitions into per-tool packages (PR H) (#2402) (28295b4)
- **ai**: split the last oversized review modules and ratchet the size (#2401) (6e2ed12)
- **tools**: move 12 definitions into per-tool packages (PR G) (#2397) (de1c09a)
- **ai**: extract the chunk runner and drop the orchestrator baselines (#2398) (cf533ba)

### Fixed

- **ci**: extend typos and black timeouts in the dogfood runs (#2404) (89b7c25)

## [0.147.6] - 2026-09-06

### Changed

- **ai**: move per-chunk review passes out of the orchestrator (#2394) (480ba92)
- **tools**: fold ruff and pytest implementations into tool packages (#2392) (a4c6ed6)
- **ai**: move cross-chunk review merge out of the orchestrator (#2388) (f4b822e)
- **unit**: registry isolation, split leftovers, and randomised order (#2375) (49e4efb)
- **tools**: share cargo-root and `node_modules` helpers (PR F) (#2389) (97487c1)

### Fixed

- **golangci-lint**: allow parallel runners so findings never vanish (#2396) (2cb6fcd)

## [0.147.5] - 2026-09-06

### Breaking (recorded retroactively, 2026-10-20)

- **core**: #2362 removed the `lintro setup` command, the `--score` / `--fail-under`
  flags, the `score:` config block, the `health_score` key in JSON output and the
  `score` / `fail_under` parameters of `lintro.api.check`. This shipped as a patch
  release without a breaking-change marker.

### Changed

- **tools**: add `run_batch_check` and migrate 14 definitions (PR E) (#2385) (dfb53d6)
- **ai**: move review prompt construction out of the orchestrator (#2384) (4d0fe5d)
- **ai**: carry review run settings in a session options object (#2383) (8f3eccc)
- **tools**: add `run_per_file_check` and migrate 6 definitions (PR D) (#2382) (50ce56d)
- **ai**: step 3 — shared review preparation consumed by the CLI and MCP adapters
  (#2377) (45a37ba)
- **tools**: add `run_per_file_fix` and migrate 3 definitions (PR B) (#2380) (06bb54c)
- **tools**: factor the shared check/fix scaffolding out of the 45 tool definitions — PR
  A (#2376) (9f70219)
- **ai**: step 2 — one effective-config resolver for every AI surface (#2373) (060f616)
- **cli**: cut cold-start via lazy imports (#2372) (088a7ac)
- **quality**: close the phase 0 checkpoint follow-ups (#2370) (52a4dcf)
- **ai**: add characterization gap list and golden tests before the review decomposition
  (#2363) (7ffbba4)
- **packaging**: find packages, ship py.typed, trim the sdist (#2364) (638f8ce)
- **core**: delete the setup command and the health score (#2362) (61df25b)
- **deps**: one dev dependency list, delete tox, widen the matrix (#2361) (90d4214)

### Fixed

- **deps**: keep pydoclint importable against docstring-parser (#2381) (c26ca50)

## [0.147.4] - 2026-09-06

### Fixed

- **ci**: let the duplicate-code guard tolerate environment-dependent pylint counts
  (#2366) (c38e3f6)

## [0.147.3] - 2026-09-05

### Changed

- **ci**: pin the fork-fallback image once and delete orphaned scripts (#2322) (16da987)
- **ci**: delete the dead changes job from test-ci (#2320) (b539ee0)
- **ci**: integration suite in the required gate; missing tool is a failure inside
  Docker (#2326) (7d75401)
- **ci**: drop fail-fast from CI test runs so a red run reports every failure (#2319)
  (4f68973)

### Fixed

- **ci**: fail-closed required lint check when the lint job produces no verdict (#2324)
  (9f4a1d6)

## [0.147.2] - 2026-09-05

### Changed

- **ci**: make coverage blocking repo-side (#2321) (e6a6dd7)

### Fixed

- **post-checks**: honour --tool-options for post-check tools (#2357) (30f341a)

## [0.147.1] - 2026-09-05

### Changed

- **quality**: ratcheting duplicate-code gate on tool definitions (#2354) (9f45637)

### Fixed

- **ci**: allow hosted-runner watchdog egress on long-running jobs (#2353) (8162c56)

## [0.147.0] - 2026-09-05

### Added

- **tools**: add pylint tool plugin (#2334) (7736c09)

### Changed

- **quality**: enable ruff structural families with a per-file baseline (#2323)
  (b301132)
- **quality**: import-layering contract with a ratcheting baseline (#2333) (6e253d2)

## [0.146.0] - 2026-09-05

### Added

- **tools**: add import-linter tool plugin (#2325) (da4f15f)

## [0.145.0] - 2026-09-05

### Added

- **evals**: add a cross-provider review agreement matrix harness (#2276) (a4cb90c)

## [0.144.0] - 2026-09-05

### Added

- **ai**: add a numeric convergence score as a deterministic re-review stop signal
  (#2263) (1fd2356)

## [0.143.0] - 2026-09-04

### Added

- **ai**: add an off-by-default cross-chunk synthesis pass to the review finalize step
  (#2316) (1881aff)

### Changed

- **ai**: polish the cost-cap override docs, blank-flag handling, precedence and labels
  (#2282) (0d123a1)

## [0.142.1] - 2026-09-04

### Fixed

- **ai**: make cursor workspace trust a required provider argument with AIConfig as the
  only default (#2285) (6155cf0)

## [0.142.0] - 2026-09-04

### Added

- **ai**: downgrade findings that claim a changed file is untouched (#2268) (1c5c81d)

## [0.141.4] - 2026-09-04

### Fixed

- **ci**: classify nightly dogfood runner-loss kills before pinging the tracker (#2279)
  (9362ad0)

## [0.141.3] - 2026-09-04

### Fixed

- **release**: npm publish stuck in waiting — npm lags a released version, tripping the
  skew audit (#2251) (3ac3500)

## [0.141.2] - 2026-09-03

### Fixed

- **ai**: report the real inline-post failure instead of a line-mapping guess (#2273)
  (c6b193d)

## [0.141.1] - 2026-09-03

### Fixed

- **ai**: pair tests with hyphenated or non-mirrored sources in the review chunker
  (#2270) (13aef16)

## [0.141.0] - 2026-09-03

### Added

- **ci**: consume authoritative timeout-flake in the code quality gate (#2267) (266e216)

## [0.140.1] - 2026-09-03

### Changed

- **ci**: drop the duplicated full-repo lintro run in the no-silent-skip gate (#2258)
  (dac996b)

### Fixed

- **ci**: renovate tool bumps redden main until the tools-image digest republishes —
  close the manifest-image ordering gap (#2252) (bd6a25d)

## [0.140.0] - 2026-09-03

### Added

- **ai**: surface findings-cap and output-exhaustion as incomplete coverage (#2261)
  (412c195)

## [0.139.0] - 2026-09-02

### Added

- **ai**: add per-phase timing instrumentation to lintro review (#2255) (58488b5)

## [0.138.1] - 2026-09-02

### Fixed

- **ci**: stop displacement-cancelling queued main CI - Docker runs (#2254) (41870aa)

## [0.138.0] - 2026-09-02

### Added

- **ai**: validate suggested patches against head file contents before posting (#2256)
  (3a2d447)

## [0.137.7] - 2026-09-02

### Changed

- **ci**: raise auto-rerun max-reruns for runner-loss failures (#2249) (04a63ca)

### Fixed

- **ci**: raise full-repo lint job timeout budgets before duration creep crosses 20
  minutes (#2250) (03c275d)

## [0.137.6] - 2026-09-01

### Changed

- **deps**: update dependency rust-lang/rust to 1.98.0 (minor) (#2137) (d131ed9)
- **deps**: update test-tools to 4.1.11 (patch) (#2231) (350bf72)
- **renovate**: couple rustfmt and clippy pins to the rustc toolchain (#2213) (56c7267)
- **deps**: update dependency svelte to 5.56.10 (patch) (#2230) (41dcdda)
- **deps**: update dependency oven-sh/bun to 1.4.0 (minor) (#2136) (052bba1)
- **deps**: update dependency sharp to 0.35.4 (patch) (#2227) (62c1002)

### Fixed

- **deps**: pin Rust 1.98 tools image digest (#2235) (0d7443b)

## [0.137.5] - 2026-08-30

### Changed

- **deps**: update dependency fast-uri to 4.1.3 (patch) (#2225) (5509a6f)
- **deps**: update dependency devalue to 5.9.1 (patch) (#2224) (2daa9c5)
- **deps**: update dependency astral-sh/uv to 0.12.7 (patch) (#2223) (2076b04)
- **deps**: update softprops/action-gh-release digest to efb3536 (#2222) (be7109b)
- **deps**: update python:3.14-slim docker digest to cae66f2 (#2219) (2fdb0f9)
- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to d9605c7
  (#2140) (4fbb1a3)
- restore golangci-lint 2.13.0 pin until tools image ships 2.13.2 (#2218) (fc6187b)
- **deps**: update dependency golangci/golangci-lint to 2.13.2 (patch) (#2139) (b4ee88b)

### Fixed

- **deps**: apply golangci-lint 2.13.2 with matching tools digest (#2221) (128fdc5)

## [0.137.4] - 2026-08-30

### Fixed

- **ci**: enforce app-image bridge coverage for newly-added binary tools (#2209)
  (793b04a)

## [0.137.3] - 2026-08-29

### Fixed

- **ci**: give gitleaks an explicit timeout in dogfooding lint jobs (#2211) (d229a18)

## [0.137.2] - 2026-08-29

### Fixed

- **ci**: bump pinned py-lintro image to 0.137.0 for build-time artifact self-heal
  (#2208) (224eee5)

## [0.137.1] - 2026-08-29

### Changed

- update contributor guidance for build-time artifact generation (#2199) (a7f80d9)
- **tools**: align per-tool test layout with `tests/unit/tools/<tool>` convention
  (#1277) (2cd448c)
- **tests**: align per-tool test layout with `tests/unit/tools/<tool>` convention
  (#1277)

### Fixed

- **ci**: regenerate builtin index before the universal-binary smoke test (#2203)
  (11643c5)

## [0.137.0] - 2026-08-29

### Added

- **config**: add user-level global config with project-override precedence (#1273)
  (631a245)

### Changed

- **build**: generate version artifacts at package build time (#2197) (a3dfc0a)
- **cli**: clear caches only on config change (#1272) (dcd2d03)
- regenerate version artifacts explicitly in checkout-time consumers (#2195) (c6728df)
- **cli**: clear discovery/config caches only when cwd, PATH, or Lintro config inputs
  change; set `LINTRO_NO_CACHE=1` to force a clear (#1272)

### Fixed

- **cli**: invalidate in-process caches when PATH or a parent `.lintro-config.yaml` /
  `.lintro-ignore` changes (#1272)

## [0.136.0] - 2026-08-28

### Added

- **deps**: add dependency version policy validation (#1177) (1f846b0)

### Changed

- **tools**: split manifest.json into committed source and generated output (#2194)
  (6ddbdab)
- **release**: automate lintro-pre-commit mirror version bumps (#1176) (74fe1ef)
- **scripts**: consolidate artifact generators into an importable build package (#2189)
  (db0815c)

## [0.135.1] - 2026-08-28

### Fixed

- **docker**: bridge buf into app image until next tools digest (#2190) (4e318c6)

## [0.135.0] - 2026-08-28

### Added

- **cli**: add per-tool performance profiling (--profile) (#1161) (386920e)
- **cli**: `--profile` reports per-tool timing. Timing is always captured; the flag only
  controls rendering. JSON uses `files_with_issues` (distinct issue paths) and the same
  issue merge as `results[]`. Crashed tools keep their duration in the table.

## [0.134.0] - 2026-08-28

### Added

- **tools**: add buf for Protocol Buffer linting and formatting (#1155) (8b30d03)

## [0.133.0] - 2026-08-27

### Added

- **cli**: add watch mode for continuous linting (#1168) (2f09fd4)
- **cli**: add `lintro watch` / `w` for debounced continuous linting on file changes
  (#1168)

## [0.132.0] - 2026-08-27

### Added

- **tools**: add spectral for OpenAPI/AsyncAPI/JSON Schema linting (#1154) (7aa4e9a)

## [0.131.5] - 2026-08-25

### Fixed

- **ci**: retry locate and seed older review-state (#2175) (71a0cf5)
- **ci**: retry and log prior-state locate failures, skip runs with a missing
  `created_at` instead of aborting the walk, and seed the immediately older same-PR
  persist so an empty-restart artifact cannot hide richer coverage (#2156)

## [0.131.4] - 2026-08-25

### Fixed

- **ci**: persist review-state across runner cancel (#2173) (4442681)

## [0.131.3] - 2026-08-25

### Fixed

- **ai-review**: persist coverage when the runner sends SIGTERM (#2171) (68a9f42)

## [0.131.2] - 2026-08-25

### Fixed

- **ai-review**: persist coverage on timeout and raise CLI budget (#2167) (6a1ed22)
- **ai-review**: persist coverage and this-run findings when a chunk times out, and
  write incremental artifact parts after each finished chunk so a later SIGTERM can
  resume and still post those issues (#2156)

## [0.131.1] - 2026-08-24

### Changed

- **ai**: drop committed cost cap for uncapped dogfood (#2164) (e377c06)
- **ai-review**: remove the committed `ai.max_cost_usd: 2.00` dogfood cap so CI can
  overlay `LINTRO_AI_MAX_COST_USD=uncapped` (#2156)
- **ai**: raise the default CLI review timeout from 900s to 1800s so a large semantic
  chunk can finish under serial dogfood (#2156)

### Fixed

- **ai**: raise default CLI timeout to 1800s (#2168) (4f32c84)

## [0.131.0] - 2026-08-24

### Added

- **ai-review**: file-level resume, INCOMPLETE verdict, artifact-backed state, and
  sticky redesign (#2154, #2157)

### Changed

- **ai**: file-level review resume and sticky redesign (82d2ccb)
- **ai-review**: add inert artifact plumbing for review state (#2161) (99348bc)

### Removed

- **ai**: overlay `0` for `LINTRO_AI_MAX_COST_USD` / `--max-cost-usd` is rejected. Use
  `uncapped`. YAML `0` remains a literal $0 cap.

## [0.130.0] - 2026-08-24

### Added

- **ai**: add `LINTRO_AI_REVIEW` invocation override (#2159) (956547b)

### Changed

- **ai-review**: forward `LINTRO_AI_MAX_COST_USD` repo variable (#2155) (adb7315)

## [0.129.0] - 2026-08-22

### Added

- **cli**: add config validate and config init/show subcommands (6ebec28)
- **cli**: add `config validate` plus `config init` / `config show` subcommands (#1165)

### Fixed

- **config**: auto-detect `config validate` ignores non-mapping YAML the same way
  `load_config` does and continues to `[tool.lintro]`; a null `enforce` / `execution` /
  `defaults` / `tools` section or a non-string `tools:` key raises `ConfigurationError`
  instead of crashing (#1165)

## [0.128.0] - 2026-08-22

### Added

- **ai**: calibrate review P2 vs P3 severity to stabilize verdicts (#2146) (a4c937d)
- **review**: P2 vs P3 severity rubric in the review prompt so borderline findings stay
  nits instead of flipping the derived verdict (#1968)

## [0.127.0] - 2026-08-22

### Changed

- **ai**: require an explicit AI provider (#2144) (a14a558)

## [0.126.0] - 2026-08-21

### Added

- **doctor**: tool update advisories with per-tool update-channel resolver (#1480)
  (63bec8d)

## [0.125.0] - 2026-08-21

### Added

- **build**: replace Makefile with just command runner (#1174) (d9c1ba1)

### Changed

- **bench**: add hyperfine CLI overhead benchmark suite (#1572) (280e783)

## [0.124.0] - 2026-08-20

### Added

- **tools**: add typos spell-checker plugin (#1146) (1a61c40)

### Changed

- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to 61d1c91 (#2121)
  (62921d3)
- **deps**: update dependency golangci/golangci-lint to 2.13.0 (minor) (#2133) (2721d88)
- **deps**: update dependency html-validate to 11.8.0 (minor) (#2135) (1998b82)
- **deps**: update dependency golang to 1.27.0 (minor) (#2129) (f625245)
- **docker**: repin setup-buildx-action to v4.3.0 tag SHA (#2134) (9153b88)

## [0.123.3] - 2026-08-20

### Fixed

- **deps**: update dependency @lgtm-hq/turbo-themes to 0.41.20 (patch) (#2131) (29da073)

## [0.123.2] - 2026-08-19

### Changed

- **deps**: update ghcr.io/lgtm-hq/py-lintro docker tag to 0.122.0 (minor) (#2127)
  (1bb3c13)
- **deps**: update dependency golang to 1.26.7 (patch) (#2125) (7af5525)

### Fixed

- **deps**: update dependency @lgtm-hq/turbo-themes to 0.41.19 (patch) (#2128) (5ec73c7)

## [0.123.1] - 2026-08-19

### Fixed

- **deps**: update dependency @lgtm-hq/turbo-themes to 0.41.17 (patch) (#2124) (b6bcf26)

## [0.123.0] - 2026-08-19

### Added

- **cli**: scope no-config first run to detected languages (e06974b)

### Changed

- **deps**: update all major dependencies (major) (#2082) (9428d2c)
- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to cfed414
  (d469ae2)

## [0.122.0] - 2026-08-19

### Added

- **cli**: add --group-by category for issue grouping (141b3ab)

### Changed

- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to da2ecac
  (c66de9f)

## [0.121.0] - 2026-08-18

### Added

- **cli**: add lintro badge command for shields.io score (9a62d3e)

### Changed

- **deps**: update dependency vue-tsc to 3.3.10 (patch) (28e3b88)
- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to 16e8f94
  (56fbf17)
- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to 7f94fd0
  (8f488c3)
- **deps**: update ghcr.io/lgtm-hq/py-lintro docker tag to 0.120.0 (minor) (#2115)
  (3246821)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to b94e655
  (a2936a6)

## [0.120.0] - 2026-08-18

### Added

- **mcp**: migrate to mcp SDK 2.x and drop the 1.x implementation (#2113) (28eaafc)

## [0.119.0] - 2026-08-18

### Added

- **tools**: isolate semgrep into a hash-pinned lockfile venv (`requirements-semgrep.in`
  / `requirements-semgrep.txt`) so its pins no longer collide with lintro's shared
  resolver (#2104)

### Changed

- **deps**: update ghcr.io/lgtm-hq/py-lintro docker tag to 0.118.5 (patch) (#2103)
  (f3cd599)
- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to b296b88
  (#2095) (981d945)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to 7e7e900 (#2096)
  (d0ba017)
- **ci**: path-filter test-ci with pipeline-skip and always-green gate (#1386) (358e506)
- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to 68e7019
  (#2089) (3272915)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.63.7 (patch) (#2090) (4af3346)
- **execution**: exercise real multi-tool parallel execution (#1458) (34e247b)
- **ci**: update labeler.yml with missing label rules (#1478) (e73f7e9)
- **env**: add Cloud Agent development environment config (#2049) (692d8dc)
- **docker**: the CI `full` image re-syncs isolated semgrep from
  `requirements-semgrep.txt` so dogfood does not wait on a tools-image digest bump
  (#2104)

### Removed

- **tools**: `lintro[tools]` no longer installs semgrep. Install it with
  `./scripts/utils/install-semgrep.sh` (pinned lockfile), `uv tool install semgrep`, or
  `brew install semgrep` (#2104)

### Fixed

- **ci**: always run Python tests so bump PRs report required checks (#2109) (1cdecfb)

## [0.118.5] - 2026-08-18

### Changed

- **deps**: update dependency setuptools to 84.0.0 (patch) (#2091) (57d3ed7)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to fde87fd (#2093)
  (6637deb)
- **deps**: update dependency google/osv-scanner to 2.5.1 (patch) (#2087) (0f0c1eb)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to 96992b5 (#2086)
  (2b70e73)
- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to b014a5d
  (#2085) (4790b98)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.63.6 (#2088) (bbc1dda)
- **deps**: update lockfile (#2083) (16d01e9)

### Fixed

- **ci**: drop unused PyPI publish endpoints from test-job egress allowlist (#1466)
  (6d7c63b)

## [0.118.4] - 2026-08-17

### Changed

- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to a93fc25
  (#2081) (faf3daa)
- **deps**: update ai agent clis (#2076) (4c81c19)
- **deps**: update github-actions (#2077) (6f54eeb)
- **deps**: pin lintro-tools digest after linting-tools rebuild (#2080) (5d5a11e)

### Fixed

- **deps**: update dependency @lgtm-hq/turbo-themes to 0.41.14 (minor) (#2078) (a3ad1e6)

## [0.118.3] - 2026-08-17

### Changed

- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to dcc2020 (#2075)
  (3110b7b)
- **deps**: update dependency google/osv-scanner to 2.5.0 (minor) (#2073) (85778db)
- **deps**: update ghcr.io/lgtm-hq/py-lintro docker tag to 0.118.1 (minor) (#2074)
  (280b0d3)
- **deps**: update ghcr.io/lgtm-hq/lintro-ai-tools:latest docker digest to 2bece1f
  (#2061) (8eb3853)
- **deps**: update dependency devalue to 5.9.0 (minor) (#2072) (1efa950)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to 131636a (#2070)
  (4f023cd)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.63.2 (patch) (#2068) (dab343b)
- **deps**: update dependency golang to 1.26.6 (patch) (#2067) (f73cff6)
- **deps**: update dependency svelte to 5.56.9 (patch) (#2069) (ea21558)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to fe4f492 -
  abandoned (#2062) (5450272)
- **deps**: update dependency astral-sh/uv to 0.12.5 (patch) (#2065) (6abbed3)
- **deps**: update python:3.14-slim docker digest to ce40764 (#2063) (8a8c0eb)
- **deps**: pin lintro-tools digest to 48a00d2 after #1858 (#2066) (9e5c80c)

### Fixed

- **deps**: update linting tools (#2071) (3ef7322)

## [0.118.2] - 2026-08-16

### Changed

- **deps**: update docker/dockerfile:1 docker digest to ecfaec9 (#2060) (7609675)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to 9a976b3 (#1817)
  (948292e)
- **deps**: update dependency astral-sh/uv to 0.12.2 (minor) (#1845) (b381feb)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.63.0 (minor) (#1818) (aa583ff)
- **cli**: pin check --output-format json stdout contract (#2057) (c7d7554)

### Fixed

- **deps**: update linting tools (#1858) (cd98c91)

## [0.118.1] - 2026-08-16

### Fixed

- **ci**: mint lintro-review token without contents:read (#2058) (a66976e)

## [0.118.0] - 2026-08-15

### Added

- **ci**: post AI review comments as lintro-review[bot] (#2055) (c6a592c)

## [0.117.2] - 2026-08-15

### Fixed

- **ci**: run ai-review on `pull_request_target` (#2053) (36308cc)

## [0.117.1] - 2026-08-15

### Fixed

- **ci**: harden ai-review audit, Cursor egress, and 0.50 provenance (#2051) (c00d3e3)

## [0.117.0] - 2026-08-14

### Added

- **ai**: add cost-cap override via env and flag (#2033) (d27971f)

## [0.116.2] - 2026-08-14

### Changed

- **ai**: remove PR-head side-checkout and re-tighten the ai-review trust boundary
  (#2036) (ccb2fe5)

### Fixed

- **tools**: make npx fallback non-interactive and bound `node_modules` walk (#2034)
  (8139a7b)

## [0.116.1] - 2026-08-14

### Fixed

- **install**: verify local-first discoverability and version progress (#2031) (ae30403)

## [0.116.0] - 2026-08-14

### Added

- **ai**: grant cursor workspace trust by default (#2030) (a2b2898)

### Changed

- **build**: derive builtin index via AST and smoke-test JSON output (#2032) (706bd52)

## [0.115.4] - 2026-08-14

### Fixed

- **install**: respect the project's Node package manager and local pins (#2014)
  (230f56b)

## [0.115.3] - 2026-08-14

### Changed

- **ci**: extract inline shell from build-binary.yml into dedicated scripts (#1439)
  (4ddc701)

### Fixed

- **build**: discover builtin tools from a compiled module index (#2009) (4a8aea1)

## [0.115.2] - 2026-08-14

### Fixed

- **tools**: resolve every Node tool through the pinned local-first chain (#2013)
  (05076fe)

## [0.115.1] - 2026-08-13

### Changed

- **ai**: drive AI-review config via repo Actions variables (#2018) (9f43a98)

### Fixed

- **install**: make install retries convergent and actionable (#2012) (73dd323)

## [0.115.0] - 2026-08-13

### Added

- **ai**: add env-var and CLI-flag override layer for AI config (#2016) (a3ca539)

## [0.114.1] - 2026-08-11

### Fixed

- **ci**: re-pin dogfood release image to 0.113.3 (#2007) (e0515ef)

## [0.114.0] - 2026-08-11

### Added

- **ai**: transport-aware AI review config and reporting (#1923) (#1981) (6e2cbdc)

## [0.113.3] - 2026-08-11

### Fixed

- **ai**: harden CLI transport for large diffs (#1967) (#1982) (ce471b7)

## [0.113.2] - 2026-08-10

### Changed

- **ai**: honor `max_parallel_calls` under cost caps (#1969) (#1978) (39e10a8)

### Fixed

- **ai**: fence untrusted review prompt fields with boundary markers (#1884) (#1979)
  (1332c8a)

## [0.113.1] - 2026-08-09

### Changed

- **ai**: raise ai-review ceiling to 75 until parallel fan-out lands (#1990) (e82d053)

### Fixed

- **ai**: cap sticky comment with state block and harden marker parse (#1866) (#1977)
  (c5b0b00)

## [0.113.0] - 2026-08-09

### Added

- **ai**: add close/aclose lifecycle to AI provider clients (#1885) (#1976) (28d1658)

### Changed

- **ai**: phase 1 ADR and characterization tests for review architecture (#1972) (#1980)
  (1fef3b6)
- **ai**: raise ai-review job ceiling for stacked review calls (#1989) (33a864f)
- **ci**: make AI CLI Tier 1 contract check merge-queue safe (#1119) (#1975) (fee0226)

## [0.112.7] - 2026-08-08

### Fixed

- **ci**: bump lintro-tools digest for markdownlint-cli2 0.23.2 (#1987) (72e9a51)

## [0.112.6] - 2026-08-08

### Fixed

- **deps**: remediate nanoid and js-yaml security advisories (#1983) (ea88a24)

## [0.112.5] - 2026-08-07

### Fixed

- **review**: keep the mission-control sticky when a run fails (#1960) (b817258)

## [0.112.4] - 2026-08-07

### Fixed

- **deps**: bump js-yaml to 4.3.1 for GHSA-5p4m-2wfm-xmqj (#1964) (e98e010)

## [0.112.3] - 2026-08-06

### Fixed

- **review**: render the sticky This-run stats as badge tables (#1958) (b215467)

## [0.112.2] - 2026-08-06

### Fixed

- **review**: always render the fix prompt inline in the per-review comment (#1957)
  (ac24f20)

## [0.112.1] - 2026-08-06

### Fixed

- **review**: close mock-parity gaps from the #1905 comment-surfaces audit (#1952)
  (3fd782e)

## [0.112.0] - 2026-08-06

### Added

- **review**: close inline finding threads with an addressed lifecycle (#1949) (d203946)

## [0.111.0] - 2026-08-05

### Added

- **review**: rebuild inline finding comments with a conditional fix slot (#1947)
  (5a1451a)

## [0.110.0] - 2026-08-05

### Added

- **review**: rebuild the per-review comment body (#1943) (bc0c83b)

## [0.109.0] - 2026-08-04

### Added

- **review**: rebuild the sticky comment as a mission-control status board (#1942)
  (1c8837c)

## [0.108.0] - 2026-08-04

### Added

- **review**: add corpus-informed finding model to the review pipeline (#1939) (fd8c0ec)

## [0.107.0] - 2026-08-04

### Added

- **review**: add fix-all and per-finding AI agent prompt rendering (#1913) (04b2e79)

## [0.106.0] - 2026-08-04

### Added

- **review**: add structured summary, verdict reasoning, and file assessments (#1915)
  (5168140)

### Fixed

- **ci**: raise semgrep timeout to 600s across dogfood jobs (#1932) (cbf6476)

## [0.105.2] - 2026-08-04

### Fixed

- **deps**: bump cryptography to 50.0.0 for GHSA-g6cj-pr64-35w5 (#1936) (5e98280)

## [0.105.1] - 2026-08-03

### Fixed

- **deps**: bump fast-uri to 4.1.2 for CVE-2026-18446 (#1928) (19c5ea8)

## [0.105.0] - 2026-08-03

### Added

- **review**: state schema v2 with per-run stats history and cross-run finding matching
  (18a1af2)

## [0.104.3] - 2026-08-02

### Changed

- **ai**: run the AI review on every PR without a paths filter (#1904) (304bb38)

### Fixed

- **ci**: raise AI review limits so large-diff reviews can complete (258e55b)

## [0.104.2] - 2026-08-02

### Fixed

- **ci**: pass --timeout 600 to the CLI-transport AI review (#1901) (addeaf9)

## [0.104.1] - 2026-08-01

### Changed

- **ai**: run the AI review dogfood on the CLI transport (fd1ad37)

### Fixed

- **ci**: stop binary-build jobs from syncing the dev group (cfafdc9)

## [0.104.0] - 2026-08-01

### Added

- **mcp**: add introspection toolkit for tools, versions, and doctor (#1893) (2e882c6)

## [0.103.0] - 2026-08-01

### Added

- **mcp**: add review toolkit exposing AI diff review (#1891) (c4d69ab)

## [0.102.0] - 2026-08-01

### Added

- **mcp**: add check and format toolkit with structured findings (e4d2abf)

## [0.101.0] - 2026-08-01

### Added

- **mcp**: add core MCP server command with tool registry (3978bfb)

## [0.100.0] - 2026-08-01

### Added

- **ai**: add git-checkpoint rollback for fix application (#1576) (41e41df)
- **cli**: move advisory AI finders out of chk into lintro review (ade6658)

## [0.99.0] - 2026-07-31

### Added

- **review**: add user-defined review agents as markdown files (#1878) (bd1f92d)

### Changed

- **ai**: assert full uv-managed regeneration command in corpus headers (#1882)
  (d54992a)

## [0.98.0] - 2026-07-31

### Added

- **ai**: add generated JSON Schema authoring support for checklist corpus (#1877)
  (0057f6b)

### Changed

- **design**: format checklist-yaml-authoring-evaluation with prettier (#1880) (fa008e5)
- **design**: evaluate authoring-time validation for checklist YAML corpus (#1574)
  (afbf251)

## [0.97.1] - 2026-07-31

### Fixed

- **ci**: tolerate semgrep probe exit-lag in manifest verification (#1875) (6cb3016)

## [0.97.0] - 2026-07-31

### Added

- **ai**: add opt-in NDJSON transcript logging for provider calls (#1577) (ff589fb)

### Changed

- **ai**: flatten class-based tests in claude/codex CLI provider suites to pytest
  functions (#1381) (2720536)
- **ai**: keep provider calls concurrent under ai.max_cost_usd budget gate (#1870)
  (4904608)

## [0.96.0] - 2026-07-31

### Added

- **core**: split `run_lint_tools_simple` into execute and render phases (#1867)
  (ba0faf3)

### Changed

- split oversized modules under the size gate (#1481) (d4120dd)
- **ci**: dedupe allowed-endpoints across docker image jobs (#1865) (a369677)

## [0.95.0] - 2026-07-30

### Added

- **core**: remove deprecated `ai_metadata` alias and JSON dual-emit (#1863) (dcf4104)

## [0.94.8] - 2026-07-30

### Fixed

- **ai**: recover prose review responses instead of discarding findings (#1853) (#1861)
  (50bebe0)

## [0.94.7] - 2026-07-30

### Changed

- **ai**: complete config reference and correct privacy claims (#1186) (4fbbf4f)

### Fixed

- **ai**: detect CLI auth mode instead of forcing --bare (#1838) (#1859) (bc6ef28)

## [0.94.6] - 2026-07-29

### Changed

- **ai**: compatibility floors, ai image variant, and CI transport auth (#1854)
  (dbdb863)
- **deps**: update ghcr.io/lgtm-hq/py-lintro docker tag to 0.94.3 (patch) (#1855)
  (e4352c6)

### Fixed

- **deps**: update dependency @lgtm-hq/turbo-themes to 0.40.13 (patch) (#1856) (520002c)

## [0.94.5] - 2026-07-29

### Fixed

- **deps**: update dependency @lgtm-hq/turbo-themes to 0.40.9 (patch) (#1850) (d44ad61)

## [0.94.4] - 2026-07-29

### Fixed

- **deps**: update dependency @lgtm-hq/turbo-themes to 0.40.7 (patch) (#1848) (70ed51c)

## [0.94.3] - 2026-07-29

### Fixed

- **deps**: update dependency @lgtm-hq/turbo-themes to 0.40.6 (patch) (#1846) (7ab3b9b)

## [0.94.2] - 2026-07-28

### Changed

- **ai**: tiered agent-CLI contract tests + presence→liveness gating (#1834) (e901053)
- **deps**: update ghcr.io/lgtm-hq/py-lintro docker tag to 0.94.1 (patch) (#1842)
  (34e857a)
- **deps**: update docker/login-action action to v4.5.2 (patch) (#1841) (427bb4a)
- **deps**: update dependency astral-sh/uv to 0.11.33 (patch) (#1840) (0f6cff8)
- **deps**: update ghcr.io/lgtm-hq/py-lintro docker tag to 0.94.0 (minor) (#1835)
  (824a5f8)

### Fixed

- **deps**: update dependency @lgtm-hq/turbo-themes to 0.40.5 (patch) (#1843) (7f1b917)

## [0.94.1] - 2026-07-28

### Fixed

- **ai**: surface CLI stdout causes and classify CLI auth failures (#1837) (f9ebca5)

## [0.94.0] - 2026-07-28

### Added

- **output**: rename ToolResult.ai_metadata to metadata and drop the last core->AI
  import (#1830) (1bb73b5)

### Changed

- correct Node tool install advice to match resolution (#1799) (#1810) (e7c1c4c)
- **config**: decouple AIConfig from LintroConfig (#1829) (397a657)
- **deps**: update dependency svelte to 5.56.8 (patch) (#1828) (1fc7a28)
- **ai**: add AI interface facade and move AI out of the executor (#1827) (fb8a862)
- **ai**: migrate providers to async/await (#1825) (5633d00)
- **output**: move SARIF rendering out of the AI package (#1824) (89e6254)
- **ai**: add baked ai image variant (#1819) (0c91443)
- **deps**: update ghcr.io/lgtm-hq/py-lintro docker tag to 0.93.1 (patch) (#1820)
  (4e4fb40)
- **deps**: update ghcr.io/lgtm-hq/py-lintro docker tag to 0.93.0 (minor) (#1816)
  (dbe200b)
- **ai**: add lintro-ai-tools base image (#1812) (dc13707)

## [0.93.1] - 2026-07-27

### Changed

- **deps**: update ghcr.io/lgtm-hq/py-lintro docker tag to 0.91.59 (patch) (#1803)
  (a9f6c02)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to 8ad3e30 (#1805)
  (7cf5397)

### Fixed

- **ci**: drop unnecessary contents:write from SBOM jobs (#1809) (0aa0ece)

## [0.93.0] - 2026-07-27

### Added

- **json**: serialize tool timeout state and auto-emit the JSON artifact in CI (#1802)
  (5743b2b)

## [0.92.0] - 2026-07-27

### Added

- **ai**: hybrid capability guard for CLI transports (#1804) (a84a103)

### Changed

- **deps**: update dependency lgtm-hq/lgtm-ci to v0.62.0 (minor) (#1801) (3fe101a)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to e7afee4 (#1797)
  (3c6b0a9)
- **deps**: update ghcr.io/lgtm-hq/py-lintro docker tag to 0.91.58 (patch) (#1800)
  (96a0cd2)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.61.0 (minor) (#1795) (95e9580)
- **deps**: update ghcr.io/lgtm-hq/py-lintro docker tag to 0.91.57 (patch) (#1798)
  (8aa3617)

## [0.91.59] - 2026-07-27

### Changed

- **deps**: update dependency lgtm-hq/lgtm-ci to v0.60.0 (minor) (#1794) (a0c2ee9)

### Fixed

- **deps**: update dependency @lgtm-hq/turbo-themes to 0.40.3 (minor) (#1792) (dd73751)

## [0.91.58] - 2026-07-27

### Changed

- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to 0c902d3 (#1788)
  (ddef117)
- **deps**: update github-actions (#1790) (b79fef7)

### Fixed

- **config**: keep plugin tool config and warn on unknown keys (#1757) (#1785) (90ca51f)

## [0.91.57] - 2026-07-27

### Changed

- **deps**: update all major dependencies (major) (#1606) (1884d0a)
- **deps**: update ghcr.io/lgtm-hq/py-lintro docker tag to 0.91.56 (patch) (#1789)
  (6bf34f0)
- **deps**: update lockfile (#1783) (eac1f56)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.59.30 (patch) (#1782) (410c6ff)
- **deps**: update dependency svelte to 5.56.7 (patch) (#1784) (c8b846b)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to 1b6b254 (#1755)
  (5fbd2fd)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.59.28 (patch) (#1776) (9e6558f)

### Fixed

- **html-validate**: make the bunx fallback fail actionably (#1786) (ed54f6e)

## [0.91.56] - 2026-07-26

### Fixed

- **ci**: make the lgtm-ci pin self-maintaining across bumps (#1779) (b2ad050)

## [0.91.55] - 2026-07-26

### Changed

- **deps**: update linting tools (#1607) (517d70a)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.59.25 (patch) (#1769) (50e5484)

### Fixed

- **ci**: auto-rerun every workflow whose failure reddens main (#1777) (a766c4d)

## [0.91.54] - 2026-07-26

### Fixed

- **ci**: verify persistent GHCR tags survive the CI-tag sweep (#1652) (#1772) (dc304b6)

## [0.91.53] - 2026-07-26

### Changed

- **ci**: trace gate memory to diagnose the repeated runner kills (#1761) (#1766)
  (ad8ba8e)

### Fixed

- **tools**: pin down builder cwd resolution contract (#1758) (#1770) (73c395d)

## [0.91.52] - 2026-07-26

### Fixed

- **ci**: bump the pinned release image and keep it synced (#1590) (#1764) (058acea)

## [0.91.51] - 2026-07-26

### Fixed

- **osv_scanner**: honor .lintro-ignore and --exclude patterns (#1732) (bf334fe)

## [0.91.50] - 2026-07-26

### Fixed

- **ci**: alarm on post-release version skew across PyPI, npm, and Homebrew (#1712)
  (#1738) (9383923)

## [0.91.49] - 2026-07-26

### Fixed

- **ci**: classify dogfood tool-execution timeouts (diagnostic; gate absorb deferred to
  lgtm-ci#746) (#1733) (98de8ac)
- **html-validate**: pin executable resolution and pass literal paths (#1731) (50a9c26)

## [0.91.48] - 2026-07-26

### Fixed

- **ci**: wire transient-infra signatures into the auto-rerun matcher (#1728) (324ded5)
- **trufflehog**: stop routing absent paths into the scan set (#1736) (7a1e873)

## [0.91.47] - 2026-07-25

### Fixed

- **ci**: retry transient infra failures in tag publish pipeline (#1571) (73fb1e6)

## [0.91.46] - 2026-07-25

### Changed

- **deps**: update dependency devalue to 5.8.2 (patch) (#1753) (c0bc3fc)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to 4c5f412 (#1750)
  (0680e0c)
- **deps**: update dependency astral-sh/uv to 0.11.32 (patch) (#1749) (3c60a2f)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to 7c309ca (#1604)
  (77fba17)

### Fixed

- **ci**: manage the pinned py-lintro release image as one Renovate set (#1751) (#1752)
  (9d70078)

## [0.91.45] - 2026-07-25

### Fixed

- **ci**: bump dogfooding mypy timeout to 120s (#1721) (8275a3b)

## [0.91.44] - 2026-07-25

### Fixed

- **ci**: bound dogfood no-silent-skip gate timeout at 20 min (#1704) (#1708) (ce6bace)

## [0.91.43] - 2026-07-25

### Fixed

- **ci**: bound binary build timeouts and instrument OOM diagnostics (#1702, #1707)
  (#1713) (a4a8fee)

## [0.91.42] - 2026-07-25

### Fixed

- **ci**: reconcile npm dist-tag on idempotent publish skip/conflict paths (#1710)
  (aa9a1c9)

## [0.91.41] - 2026-07-25

### Fixed

- **ci**: strip rustup HTML doc trees from lintro-tools image (#1703) (#1709) (d48f25a)

## [0.91.40] - 2026-07-25

### Fixed

- **ci**: drop dead free-text failure-reason heuristic from code-quality gate (#1711)
  (cfe670c)

## [0.91.39] - 2026-07-24

### Fixed

- **ci**: retry and idempotency for npm publish to survive Sigstore tlog 409 (#1688)
  (fcc6024)

## [0.91.38] - 2026-07-24

### Fixed

- **ci**: retry transient registry blips in CI image promote (#1696) (#1698) (625789d)

## [0.91.37] - 2026-07-24

### Fixed

- **security**: bump postcss to >=8.5.18 (GHSA-r28c-9q8g-f849) (#1700) (d1a1f58)

## [0.91.36] - 2026-07-24

### Fixed

- **ci**: run the release SBOM vulnerability gate pre-merge (#1675) (e5025e7)

## [0.91.35] - 2026-07-24

### Fixed

- **ci**: absorb dogfooding lint infra flakes in code-quality gate (#1650) (0491ae2)
- **core**: prettier reports PASS when `node_modules` is absent instead of skipping
  loudly (#1683) (c0fe1c1)

## [0.91.34] - 2026-07-24

### Fixed

- **ci**: retry cosign OIDC token fetch flakes in docker publish (#1690) (cbe8c90)
- **trufflehog**: fail closed when scan errors cannot be classified (#1671) (54cc33b)

## [0.91.33] - 2026-07-24

### Fixed

- **ci**: backtick-wrap `snake_case` identifiers in generated CHANGELOG (MD037) (#1687)
  (f042074)

## [0.91.32] - 2026-07-24

### Changed

- **ai**: remove dead `AUDIT_FILE` constant and unused `_rotate_audit_log` wrapper
  (#1669) (d6367ff)

### Fixed

- **ci**: validate `MIN_AGE_DAYS` floor and `TAG_PREFIX` in GHCR CI-tag sweep (#1674)
  (aaa4124)

## [0.91.31] - 2026-07-24

### Fixed

- **output**: --output-format csv emits doubled CR on Windows stdout (#1672) (0e33b4d)

## [0.91.30] - 2026-07-24

### Fixed

- **tools**: keep commitlint install hint when companion version is unresolvable (#1668)
  (deba2f2)

## [0.91.29] - 2026-07-24

### Fixed

- **ci**: built-package validation cancels itself on consecutive main pushes (#1676)
  (0f89b40)

## [0.91.28] - 2026-07-24

### Fixed

- **security**: override mcp>=1.28.1 and bump click>=8.3.3 (#1660) (092ddf1)

## [0.91.27] - 2026-07-24

### Fixed

- **ci**: defer GHCR CI-tag cleanup for partial reruns (#1645) (2da2225)

## [0.91.26] - 2026-07-24

### Fixed

- **security**: re-enable release SBOM fail-on-severity high (#1648) (cf953e3)

## [0.91.25] - 2026-07-24

### Fixed

- **output**: summary accuracy for black, files, init (#1465) (048459b)

## [0.91.24] - 2026-07-24

### Fixed

- **ci**: add preflight fallback for scheduled lintro analysis (#1326) (0578175)

## [0.91.23] - 2026-07-23

### Fixed

- **ai**: AI-module hygiene — remove dead code, JSONL audit log, test coverage (#1188)
  (d9a0203)

## [0.91.22] - 2026-07-23

### Fixed

- **formatters**: unify rule-code across output formats (#1463) (7ae350e)

## [0.91.21] - 2026-07-23

### Fixed

- **tools**: add missing @commitlint/cli install hint (#1636) (e0028b6)

## [0.91.20] - 2026-07-23

### Changed

- **ai**: add fallback concurrency regression tests (#1441) (4cf515a)

### Fixed

- **ci**: guard single-run scheduled lintro analysis invariant (#1169) (466f037)

## [0.91.19] - 2026-07-23

### Fixed

- **docker**: backfill dispatch input-validation gaps (#1327) (af2d25b)

## [0.91.18] - 2026-07-23

### Fixed

- **output**: --output-format markdown/csv stdout clean like json/sarif (#1464)
  (da2bca6)

## [0.91.17] - 2026-07-23

### Fixed

- **trufflehog**: ignore benign missing-path scan errors (#1633) (05c6e31)

## [0.91.16] - 2026-07-23

### Fixed

- **cli**: accept hyphenated names in --tools selection (#1635) (ad37502)

## [0.91.15] - 2026-07-23

### Fixed

- **cli**: render clean --help text for subcommands (#1457) (b7b5fbe)

## [0.91.14] - 2026-07-23

### Fixed

- **ci**: upload build-binary artifacts on `workflow_dispatch` (#1634) (60572af)

## [0.91.13] - 2026-07-23

### Fixed

- **cli**: let explicit --tools bypass `enabled_tools` allowlist (#1451) (9def246)

## [0.91.12] - 2026-07-23

### Fixed

- **cli**: force UTF-8 stdio under ASCII locales (#1479) (fc4abf2)

## [0.91.11] - 2026-07-23

### Fixed

- **cli**: warn when --diff targets mix repo and non-repo paths (#1628) (b43aa3d)

## [0.91.10] - 2026-07-23

### Fixed

- **ai**: only pass --json-schema-name when the claude CLI supports it (#1626) (329ccb4)

## [0.91.9] - 2026-07-23

### Fixed

- **core**: anchor tool cwd to the files' project root for scope-independence (#1623)
  (edf70c4)

## [0.91.8] - 2026-07-23

### Fixed

- **cli**: resolve symlinks in --diff changed-file matching (#1621) (db7e5e2)

## [0.91.7] - 2026-07-23

### Fixed

- **cli**: resolve --diff per repository for multi-repo scans (#1383) (c06ce16)

## [0.91.6] - 2026-07-23

### Changed

- **security**: retire homebrew-tap write credential references (#1459) (fe37b8a)

### Fixed

- **cli**: resolve --diff cwd and reject path tokens (#1335) (d8b57ff)

## [0.91.5] - 2026-07-23

### Changed

- **deps**: update dependency astral-sh/uv to 0.11.31 (patch) (#1603) (1b40902)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to eda3491 (#1602)
  (1304e8d)
- **deps**: update linting tools (#1477) (ecad0ec)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.59.2 (minor) (#1482) (e2b5faf)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to 7623a30 (#1443)
  (a8f7c48)
- **deps**: update github-actions (#1589) (0d74038)

### Fixed

- **gitleaks**: surface non-zero exits, resolve prepared source path; extend ai-review
  secret scope guard (#1385) (f2cc1df)

## [0.91.4] - 2026-07-22

### Changed

- **deps**: update dependency fast-uri to 4.1.1 (patch) [security] (#1600) (0374661)

### Fixed

- **deps**: update dependency @lgtm-hq/turbo-themes to 0.29.3 (minor) (#1563) (8f879c7)

## [0.91.3] - 2026-07-21

### Fixed

- **licenses**: SPDX/npm evaluation gaps can false-pass a deny policy (#1330) (e03b71b)

## [0.91.2] - 2026-07-21

### Fixed

- **security**: bump fast-uri and svgo past new advisories (#1597) (bb991c0)

## [0.91.1] - 2026-07-21

### Fixed

- **security**: make external plugin loading opt-in with a trust model (#1256) (29e47df)

## [0.91.0] - 2026-07-21

### Added

- **tools**: add html-validate for HTML validation (#1153) (266e94e)

## [0.90.1] - 2026-07-21

### Changed

- **deps**: update dependency astral-sh/uv to 0.11.30 (patch) (#1587) (a8f4790)

### Fixed

- **ci**: tolerate baked-tool version lag and bump astro to 7.1.3 (#1591) (3bfe08b)

## [0.90.0] - 2026-07-21

### Added

- **tools**: add trufflehog for secrets detection (#1149) (7ad74bf)

## [0.89.1] - 2026-07-21

### Fixed

- **security**: time-box suppression for astro GHSA-4g3v-8h47-v7g6 (#1585) (f0dae4a)

## [0.89.0] - 2026-07-20

### Added

- **tools**: add golangci-lint Go meta-linter plugin (#1148) (700b595)

### Fixed

- **tools**: complete golangci-lint registration to unbreak main (#1581) (b3bd671)

## [0.88.1] - 2026-07-20

### Fixed

- **ci**: tolerate PR-introduced tools in the docker-ci manifest gate (#1566) (b9fa926)

## [0.88.0] - 2026-07-20

### Added

- **docker**: bundle pinned Go toolchain in lintro-tools image (#1553) (87a7c6f)

## [0.87.1] - 2026-07-20

### Changed

- **deps**: update actions/setup-python action to v7.0.0 (major) (#1547) (511a54d)

### Fixed

- **markdownlint**: forward nested defaults.markdownlint rule options (#1554) (c2df0c2)

## [0.87.0] - 2026-07-20

### Added

- **oxlint**: add type-aware linting support with doctor checks (#1526) (1f6a979)
- **pip_audit**: close parity gaps with `osv_scanner` (#1525) (1171941)
- **ci**: run verify-manifest-tools inside built and pinned images to catch
  manifest-vs-image drift (#1528) (1ee3b3b)

### Changed

- **tools**: add parametrized tool-completeness gate over the plugin registry (#1524)
  (06f203c)

## [0.86.0] - 2026-07-20

### Added

- **ci**: add repo-root .stylelintrc.json and fix hex violations (#1519) (4aa2234)

## [0.85.2] - 2026-07-20

### Fixed

- **docker**: deliver and verify pip-audit in runtime image (#1523) (3714ed6)

## [0.85.1] - 2026-07-20

### Fixed

- **ci**: allow raw.githubusercontent.com in generate-man-page egress allowlist (#1557)
  (76c4b1a)

## [0.85.0] - 2026-07-20

### Added

- **vale**: add repo-root .vale.ini for prose linting (#1522) (39e953c)

### Changed

- add adding-a-new-tool guide, issue template, and PR checklist (#1530) (08a0512)
- add idiom-review documentation across README, configuration, and tool analysis (#1527)
  (5a7ce54)

## [0.84.1] - 2026-07-20

### Changed

- **core**: migrate os.path usage to pathlib in core modules (#1537) (ac761d9)

### Fixed

- **manifest**: drop formatter tag from dotenv-linter entry (#1521) (858ddac)

## [0.84.0] - 2026-07-20

### Added

- **cli**: add shell completions and man page generation (#1541) (a5ba92a)

## [0.83.0] - 2026-07-20

### Added

- **ci**: fail dogfooding when an enabled tool silently skips (#1536) (89a9e5b)

### Changed

- **tests**: normalize new-tool test and fixture placements (#1538) (2dd1d42)

## [0.82.3] - 2026-07-20

### Changed

- **deps**: update dependency svelte to 5.56.6 (patch) (#1544) (437ddf5)
- **deps**: update renovatebot/github-action action to v46.1.20 (patch) (#1545)
  (61a8087)

### Fixed

- **output**: gate ASCII art on TTY and add --no-art (#1539) (5ed0ad3)

## [0.82.2] - 2026-07-20

### Changed

- **deps**: update pypa/gh-action-pypi-publish action to v1.14.1 (patch) (#1542)
  (888e926)

### Fixed

- **output**: stop routing bandit no-files message through JSON parser (#1540) (a4640e5)

## [0.82.1] - 2026-07-19

### Fixed

- **release**: stamp SECURITY.md support table on minor bumps (#1467) (bf46365)

## [0.82.0] - 2026-07-18

### Added

- **commitlint**: add root commitlint.config.js extending config-conventional (#1518)
  (69de320)

### Changed

- **idiom-review**: remove dead `DEFAULT_ENABLED` ClassVar (#1520) (fd4ad29)

## [0.81.3] - 2026-07-18

### Fixed

- **pip-audit**: continue auditing remaining targets after a per-target timeout (#1507)
  (d0211ce)

## [0.81.2] - 2026-07-18

### Fixed

- **deps**: exclude `test_samples` fixtures from Renovate tracking (#1504) (a8e051e)

## [0.81.1] - 2026-07-18

### Changed

- add AGENTS.md with Cursor Cloud dev environment instructions (#1503) (ff00551)

### Fixed

- **ci**: retry setup-uv in binary builds and disable matrix fail-fast (#1514) (2e24483)

## [0.81.0] - 2026-07-18

### Added

- **tools**: add pip-audit for Python dependency vulnerability scanning (#1145)
  (8d37f54)

### Changed

- **deps**: update python:3.14-slim docker digest to cea0e60 (#1489) (0ca34b1)
- **deps**: update dependency svelte to 5.56.5 (patch) (#1488) (9b19881)

## [0.80.11] - 2026-07-17

### Changed

- format CONTRIBUTING.md with prettier (#1475) (5b1e8f3)
- **deps**: pin dependencies (#1472) (06bc820)

### Fixed

- **ci**: bump pinned lintro image past identify dependency (#1462) (4a1609a)

## [0.80.10] - 2026-07-17

### Changed

- **repo**: add root CONTRIBUTING.md pointer and remove stray findings.md (#1455)
  (504e31d)
- replace bare assert with assertpy `assert_that` across test suite (#1389) (4fc76f4)
- move inline tool sample inputs to `test_samples` fixtures (#1382) (9f75984)

### Fixed

- **mypy**: run mypy from project root for individual files (#1270) (75ffacb)

## [0.80.9] - 2026-07-17

### Fixed

- **core**: route programmatic execution through real library API (#1269) (6e5cda4)

## [0.80.8] - 2026-07-17

### Fixed

- **tools**: preserve explicit timeout=0 and route ruff through `_prepare_execution`
  (#1266) (ca1b013)

## [0.80.7] - 2026-07-17

### Changed

- **deps**: update ubuntu:latest docker digest to 3131b4c (#1468) (6fd6e6b)
- **ai**: remove process-global os.chdir from rerun path (#1265) (9103dbc)

### Fixed

- **execution**: handle BaseException in gather results and nested event loops (#1264)
  (7252969)

## [0.80.6] - 2026-07-16

### Changed

- **tools**: rename manifest ToolRegistry to ManifestRegistry (#1260) (f729796)

- **tools/core**: rename `lintro.tools.core.tool_registry.ToolRegistry` to
  `ManifestRegistry` to disambiguate it from `lintro.plugins.registry.ToolRegistry`
  (#1220)

### Deprecated

- **tools/core**: `lintro.tools.core.tool_registry.ToolRegistry` is deprecated in favor
  of `ManifestRegistry`; importing or using the old name now emits a
  `DeprecationWarning` and will be removed in a future release (#1220)

### Fixed

- **ci**: use valid npm range syntax for astro allowedVersions (#1454) (e012d9d)

## [0.80.5] - 2026-07-16

### Changed

- **site**: add missing rehype devDependencies for doc-links suite (#1446) (140fd7c)

### Fixed

- **security**: pin astro to 7.0.9 to drop flagged 7.1.0 (MAL-2026-10726) (#1448)
  (491792f)

## [0.80.4] - 2026-07-16

### Changed

- **docker**: pin BuildKit syntax frontend by digest (#1384) (b183963)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to 0024f54 (#1438)
  (7c191f7)
- **deps**: hold prettier >3.9.4 in Renovate (#1437) (7dc2c08)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to fb89bff (#1435)
  (bf2e4bf)
- **deps**: update dependency rust-lang/rust to 1.97.1 (patch) (#1429) (f921f80)
- **deps**: hold TypeScript 7 and js-yaml 5 in Renovate (#1436) (c92445e)
- **deps**: migrate apps/site to Astro 7 and Vite 8 (#1428) (56181e0)

### Fixed

- **ai/review**: preserve Findings in section-aware `_cap_body` truncation (#1334)
  (f3d98f2)

## [0.80.3] - 2026-07-16

### Changed

- **deps**: ignore Renovate bumps for lintro npm placeholders (#1426) (f93c8d8)
- **deps**: update dependency astral-sh/uv to 0.11.29 (patch) (#1427) (25a7978)
- **deps**: update ubuntu:latest docker digest to 651ba3f (#1414) (cd97660)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to 90978e9 (#1395)
  (f81d76d)
- **deps**: update all major dependencies (major) (#1402) (24faad8)
- **deps**: update rust toolchain to 1.97.0 (minor) (#1397) (9237163)
- **deps**: update dependency yaml to 2.9.0 (minor) (#1396) (8134abd)
- **deps**: update dependency google/osv-scanner to 2.4.0 (minor) (#1303) (9942f74)
- **deps**: update python:3.14-slim docker digest to d3400aa (#1393) (4a32469)
- **deps**: update ghcr.io/lgtm-hq/lintro-tools:latest docker digest to 45aa715 (#1392)
  (a04dcf5)
- **deps**: pin docker/dockerfile docker tag to 87999aa (#1391) (df821a1)
- **deps**: pin dependencies (#1254) (ce73c19)
- **deps**: update dependency rust-lang/rustfmt to 1.9.0 (minor) (#1310) (1882c7d)
- **deps**: update actions/cache to v6.1.0 (major) (major) (#916) (b94b0f9)
- **deps**: update github-actions (#1295) (0f1da6a)

### Fixed

- **tools**: pin TypeScript to 6.0.3 for Astro CLI verify (#1431) (ceb6ef1)

## [0.80.2] - 2026-07-14

### Changed

- **release**: dispatch Homebrew updates to the tap (#1380) (04ac4dc)
- **ci**: unify lgtm-ci pin at v0.54.0 (#1377) (5670fc7)

### Fixed

- **ci**: Renovate tool-pin bumps break generated-versions check (#1387) (510bd10)

## [0.80.1] - 2026-07-14

### Changed

- **ci**: invert docker-ci path filter to deny-by-default skip-list with drift test
  (#1373) (7aa0d36)

### Fixed

- **test**: bump osv clean sample to setuptools 83.0.0 (#1375) (3d482e3)

## [0.80.0] - 2026-07-14

### Added

- **docker**: build full image FROM published lintro-tools base (#1367) (294f252)
- **docker**: publish lintro-tools base image with digest-pinned FROM (#1364) (ef9e24b)

### Changed

- **ci**: skip heavy CI on auto version-bump PRs (#1371) (fb5676e)
- **ci**: changed-files dogfood lint on PRs with full-lint fallback and nightly full run
  (#1370) (703fa15)
- **ci**: promote docker images by digest instead of rebuilding in publish (#1368)
  (cd2e9fb)
- **ci**: add path filters to docker-ci and test-ci with always-green gates (#1363)
  (d9ee7cf)

### Fixed

- **ci**: allow timestamp.sigstore.dev egress in lintro-tools publish (#1366) (5c748cb)

## [0.79.4] - 2026-07-13

### Fixed

- **pytest**: honor zero coverage threshold and guard pyproject parsing (#1333)
  (7d61362)

## [0.79.3] - 2026-07-13

### Fixed

- **config**: address unresolved #1267 review threads (#1354) (dca09af)

## [0.79.2] - 2026-07-13

### Fixed

- **ci**: sync vuln-suppression workflow pin assertion (#1341) (c7208ac)
- **ci**: harden vuln suppression install against curl exit 23 (#1328) (0d9923d)

## [0.79.1] - 2026-07-13

### Changed

- **security**: verify `ANTHROPIC_API_KEY` exposure ordering for dogfood AI review
  (#1325) (c5caf17)

### Fixed

- **ci**: restore OpenSSF Scorecard webapp publish (#1331) (298fb34)

## [0.79.0] - 2026-07-13

### Added

- **config**: split ai.enabled into ai.lint / ai.review toggles (#1267) (d1ceac6)

### Changed

- **config**: reconcile configuration docs with runtime (#1275) (9f2c7d6)
- **config**: derive tool-section filter from tool registry (#1257) (2520c01)
- **node**: bump Node.js to 24 LTS everywhere it's pinned (#1271) (68c9ff3)
- **renovate**: drop package rules redundant with org preset (#1263) (707f758)

## [0.78.2] - 2026-07-12

### Changed

- **deps**: pin dependencies (#1293) (1980fbd)
- **docker**: allow deb.debian.org egress in docker publish builds (#1304) (8287eb7)

### Fixed

- **docker**: stop main-push overwriting multi-arch latest (#1323) (845531c)

## [0.78.1] - 2026-07-12

### Changed

- **deps**: update dependency setuptools to 83.0.0 (patch) (#1294) (c426508)

### Fixed

- **ci**: unblock main deploy-pages egress and dogfooding black finding (#1300)
  (70a9d48)

## [0.78.0] - 2026-07-12

### Added

- **tools**: add dotenv-linter for .env file validation (#1144) (d428037)

## [0.77.4] - 2026-07-12

### Fixed

- **test**: reconcile pytest addopts coverage with lintro banner (#1164) (a42b985)

## [0.77.3] - 2026-07-12

### Changed

- **deps**: pin dependencies (#1292) (4ecf180)
- **bench**: add comparative benchmark harness vs meta-linters (#1139) (52dfe8a)
- **ai**: externalize prompt templates to packaged files (#1134) (505894d)
- **deps**: update dependency fast-uri to 3.1.3 (patch) (#1291) (1aa1dbc)
- **deps**: update dependency defu to 6.1.7 (patch) (#1290) (7372683)

### Fixed

- **homebrew**: harden formulas and add brew audit/style CI (#1187) (7b65ca4)

## [0.77.2] - 2026-07-11

### Changed

- **ci**: adopt canonical emoji check names (#1283) (eb63aa7)
- **ci**: unify lgtm-ci pins at v0.52.3 (#1281) (2ef4016)

### Fixed

- **ci**: pass complete egress allowlist to release version-pr job (#1288) (623fb06)
- **ci**: grant permissions required by lgtm-ci v0.52.3 reusables (#1285) (d50428e)

## [0.77.1] - 2026-07-11

### Fixed

- **release**: gate publish jobs on anchored prerelease classifier (#1274) (47b2225)

## [0.77.0] - 2026-07-11

### Added

- **licenses**: add dependency license compliance checking (#1178) (83cf9a7)

## [0.76.0] - 2026-07-11

### Added

- **reporting**: add 0-100 health score to check runs (#1173) (83ff3ef)

## [0.75.0] - 2026-07-11

### Added

- **plugins**: support third-party tool plugins via Python entry points (#1137)
  (d659c93)

### Changed

- **config**: scope subprocess lint suppressions (B404/B603/B607) (#1135) (a2b597e)
- **ai/review**: externalize builtin checklist corpus to YAML (#1130) (9f9205c)

## [0.74.0] - 2026-07-10

### Added

- **tools**: add stylelint for CSS/SCSS/Less linting and fixing (#1143) (a81df54)
- **integration**: add consumer-facing pre-commit hook support (#1167) (3557eb6)

## [0.73.0] - 2026-07-10

### Added

- **ai/review**: machine-readable JSON error contract for provider failures (#1131)
  (c8d0aad)
- **tools**: add commitlint for conventional commit validation (#1147) (c6030df)

### Fixed

- **docker**: drop USER lintro so entrypoint can match volume owner (#1170) (8ebc9b2)
- **ci**: allow npm dist-tag for version backfills (#1208) (3fcf55c)

## [0.72.0] - 2026-07-10

### Added

- **tools**: add vale for prose/documentation linting (#1150) (9c1e1f9)
- **ai**: add idiom-review tool plugin (idiomatic-miss + duplication) (#1142) (33c7a27)

### Changed

- add ADRs and test-mapping guide for onboarding (#1166) (5f3c40d)
- **ai/review**: split monolithic chunker workflow module (#1132) (8f9cf8a)

### Fixed

- **mypy**: stop strict false-positives when project deps aren't installed (#1128)
  (fb74548)

## [0.71.3] - 2026-07-10

### Fixed

- **release**: format generated CHANGELOG and remove its .lintro-ignore entry (#1127)
  (f79349b)

## [0.71.2] - 2026-07-10

### Fixed

- **ci**: restore main Pages deploy after docs site merge (#1233) (c7d38d4)

## [0.71.1] - 2026-07-10

### Fixed

- **ci**: decouple lintro report from stale GHCR :latest pulls (#1032) (9904cd7)

## [0.71.0] - 2026-07-10

### Added

- **docs**: add documentation site and GitHub Pages deployment (#974) (3707809)

## [0.70.6] - 2026-07-10

### Changed

- **deps**: update digest (#917) (a69fbe5)
- **deps**: update rust-lang/rust to 1.96.1 (minor) (#915) (4c9825b)
- **deps**: update @astrojs/check to 0.9.9 (#866) (b346fc2)

### Fixed

- **astro-check**: run non-interactively to prevent prompt hang and timeout (#958)
  (0b1ea63)

## [0.70.5] - 2026-07-09

### Fixed

- **security**: update security policy and improve scorecard compliance (#787) (9eb520b)

## [0.70.4] - 2026-07-09

### Fixed

- **vue-tsc**: respect tsconfig.app.json preference in shared config discovery (#1125)
  (819e3e3)

## [0.70.3] - 2026-07-09

### Fixed

- **ci**: use Node 24 bundled npm for trusted publish (#1205) (d0543ab)

## [0.70.2] - 2026-07-09

### Fixed

- **homebrew**: sync binary formula generator with tap's authoritative output (#1199)
  (8dbd1ca)

## [0.70.1] - 2026-07-09

### Fixed

- **ci**: correct setup-node pin to real v6.4.0 SHA (#1201) (7ee16b1)

## [0.70.0] - 2026-07-08

### Added

- **npm**: publish via OIDC trusted publishing on release tags (#1194) (84b032e)

### Changed

- **deps**: update astral-sh/uv to 0.11.28 (#911) (63dfa6c)
- **deps**: update oven-sh/bun to 1.3.14 (#914) (936b078)
- **release**: version 0.69.6 (#1197) (1d42fa3)
- **docker**: bump lgtm-ci to v0.48.0 and add historical backfill dispatch (#1193)
  (1174f17)

### Fixed

- **npm**: scope meta-package as @lgtm-hq/lintro (#1182) (ca3a270)
- **ci**: always run CodeQL on PRs so its required check reports (#1196) (9d34024)

## [0.69.6] - 2026-07-08

### Changed

- **docker**: bump lgtm-ci to v0.48.0 and add historical backfill dispatch (#1193)
  (1174f17)

### Fixed

- **ci**: always run CodeQL on PRs so its required check reports (#1196) (9d34024)

## [0.69.5] - 2026-07-07

### Changed

- **ci**: bump lgtm-ci reusables to v0.47.1 (#1191) (7b34b01)

### Fixed

- **release**: surface release automation failures on main via run-name (#1133)
  (c964659)

## [0.69.4] - 2026-07-07

### Fixed

- **security**: remediate high-severity dependency vulnerabilities (#1126) (c674b5e)

## [0.69.3] - 2026-07-07

### Fixed

- **execution**: route all execution paths through per-execution isolated tool copies
  (#1124) (691bd54)

## [0.69.2] - 2026-07-07

### Fixed

- **output**: suppress 'run lintro fmt' hint in test mode (#1123) (94cd961)

## [0.69.1] - 2026-07-07

### Changed

- **contributing**: document merge-discipline and no-paper-over norms (#1121) (edba1ac)
- **build**: allow setup-uv endpoints in binary build egress policy (#1152) (969d8ac)

### Fixed

- **ai/review**: classify ValueError as `INVALID_RESPONSE` before shared severity
  signatures (#1122) (14b618f)

## [0.69.0] - 2026-07-06

### Added

- **install**: distribute lintro as npm package via platform binaries (#1141) (15078fb)

## [0.68.0] - 2026-07-06

### Added

- **shellcheck**: support source-following for repo-local includes (#1110) (3db899c)

## [0.67.0] - 2026-07-06

### Added

- **cli**: add fmt --dry-run mode to preview fixes without writing (#1109) (a53b686)

### Changed

- **sbom**: set fail-on-severity=high to stop 'negligible or higher' warnings (#1108)
  (30c715e)
- ignore auto-generated CHANGELOG.md + resync uv.lock to 0.66.0 (#1104) (6173f73)

### Fixed

- **ai/review**: prioritize non-diff-mappable findings before sticky-comment truncation
  (#1107) (8f343e1)
- **ci**: keep main green — revert SBOM hard-fail + decouple flaky Pages deploy (#1111)
  (2208ef3)
- **ai/review**: graceful partial when cost cap trips before any chunk (#1103) (d7d733c)

## [0.66.0] - 2026-07-06

### Added

- **ai/review**: post rich, telemetry-informative review comments (--post) (#1097)
  (2c9e3f6)
- **output**: show auto-fixable indicator in check output (#1093) (41c4d7a)

### Changed

- **changelog**: wrap release-note lines to satisfy lint gate (#1088) (1180000)
- **tools**: deduplicate tsc and `vue_tsc` definitions (76% identical) (#1092) (e13bb69)
- **tools**: replace repetitive tool-option type validation with schema-based checks
  (#1076) (caa0540)

### Fixed

- **ai/review**: provider-aware error taxonomy — surface real cause (not generic
  'aborted') (#1102) (08867ca)
- **ai/review**: exclude interpreter command-string operands from workflow script
  matching (#1090) (be07eeb)
- **mypy**: treat no Python files as a clean skip (#1089) (6164283)
- **osv_scanner**: treat malformed exit-0 payload as scan error, not clean (#1085)
  (e544d09)
- **plugins**: tool option mutation is not safe under parallel/thread execution (#1080)
  (6fe24b6)

## [0.65.0] - 2026-07-06

### Added

- **ci**: dogfood lintro review on py-lintro pull requests (#1072) (f2406a9)
- **ai**: wire review, summary, and fix to unified transport (#1023) (252d7e8)
- **ai**: unified AI transport foundation (#1022) (7a24fb3)
- **ai/review**: finding-centric checklist display (#1020) (9b99cef)
- **ai/review**: speed up review and add strictness tuning (#1019) (166d0b4)
- **ai/review**: add live progress bar for review operations (#1018) (e747d6f)
- **ai**: add Cursor provider via agent CLI (#1017) (35de0e7)
- **ai/review**: add --with-lint to feed tool results into review (#1038) (d0bea2b)
- **ai/review**: add GitHub PR review posting (#1037) (091df5d)
- **ai/review**: add terminal and JSON output formatters (#1036) (3761712)
- **cli**: add lintro review command (#1035) (b1b0b09)
- **ai/review**: add review orchestrator with depth and chunking (#1034) (45cbbd1)
- **ai/review**: add review prompt templates (#1011) (8e16733)
- **ai/review**: add checklist registry with file-glob triggers (#1003) (05f60c5)
- **ai/review**: add diff collection, classifier, and chunker (#1000) (4ae62b3)
- **ci**: migrate thin reusables to lgtm-ci v0.46.0 (#990) (b13f92d)

### Changed

- **site**: add honest comparison page vs trunk, MegaLinter, pre-commit, qlty (#1058)
  (9eab1b3)
- **config**: enforce module size limit via lint gate (#1078) (276929e)
- **output**: SARIF output should emit standard lint results, not only AI metadata
  (#1079) (4a423f1)
- **utils**: extract shared `find_file_upward` helper for duplicated config-walk logic
  (#1077) (8d983ca)
- pin `merge_group` activity type to `checks_requested` (#1059) (5f8edcd)
- **plugins**: separate stdout/stderr from subprocess and harden parsers (#1061)
  (23f6f09)
- **deps**: update actions/attest-build-provenance to v4.1.1 (#874) (d839d3d)
- **deps**: update python digest (#968) (eb2de3f)
- **deps**: update svelte to 5.56.4 (minor) (#969) (70d9001)

### Fixed

- **ai/review**: lintro review --pr crashes on invalid gh baseRepository field (#1084)
  (819040f)
- **ai/review**: guarantee secret redaction in git-native review mode (#1075) (a92fd93)
- **ci**: run dogfood review with trusted base-ref lintro, not PR code (#1074) (488c9b1)
- **ai/review**: correct patch line mapping and head-repo fallback (#1067) (6a07761)
- **ai/review**: harden review AI — secret redaction, severity normalization, response
  robustness (#1069) (7b0afe0)
- **ai**: Cursor provider cost accounting and opt-in --trust (#1068) (0a3af28)
- **output**: unify report counts and clean JSON stdout (#1060) (5111d6c)
- **ai/review**: CLI mode wiring broken — --uncommitted, --pr, and CI runs always fail
  (#1056) (4d0ccce)
- **ci**: unblock Renovate PRs blocked by mypy and artifact updates (#1057) (9159290)
- **deps**: update sqlfluff to 4.2.0 (minor) (#927) (efe3ea2)
- **ai/review**: Cursor review timeout reliability (#1021) (4cd3c7c)

## [0.64.5] - 2026-06-19

### Changed

- **ci**: bump lgtm-ci from v0.32.3 to v0.45.2 (#986) (36f047d)

### Fixed

- **ci**: grant missing permissions for lgtm-ci v0.45.2 reusable workflows (#988)
  (4636b7a)

## [0.64.4] - 2026-06-05

### Bug Fixes

- **renovate**: scope postUpgradeTasks to regex managers only (#970) (f196589)

### Other Changes

- **deps**: update lgtm-hq/lgtm-ci to v0.32.0 (minor) (#971) (90e6727)

## [0.64.3] - 2026-05-26

### Bug Fixes

- **ci**: repin coverage Pages publish to lgtm-ci v0.19.2 (#947) (88cd875)
- **ci**: annotate SHA pins and enable Renovate for lgtm-ci updates (#946) (9a54b4a)
- **ci**: repin lgtm-ci to v0.18.3 and fix egress allowlists (#943) (070e106)
- **ci**: merge coverage artifacts, add grype and Docker Hub egress (#942) (c6b4442)

### Other Changes

- **ci**: migrate to lgtm-ci v0.18.1 reusable workflows (#939) (7bfa7e7)

### Previously Unreleased

- **install**: Default `pip install lintro` is now lightweight (CLI only); bundled
  Python tools (ruff, black, mypy, bandit, pydoclint, yamllint) moved to `lintro[full]`
- **install**: Install profiles (`minimal`, `recommended`, `python`, `web`, `ci`,
  `full`) driven by `manifest.json`
- **install**: Interactive profile and tool selection in TTY mode; `--yes` / `-y` for
  non-interactive use
- **install**: `--write-lock` exports resolved plan to `.lintro-install.lock.json`
- **install**: Manual install bucket for tools whose package manager is unavailable
- **init**: `lintro init` detects project languages and generates `.lintro-config.yaml`;
  merges with existing config on rerun instead of clobbering
- **doctor**: Config-aware — respects `enabled_tools` and per-tool `enabled: false`;
  `--all` overrides; `--tools` takes explicit precedence
- **doctor**: `INCOMPATIBLE` status for versions below `min_version`; structured JSON
  output includes `min_version`, `recommended`, `disabled` counts
- **doctor**: `--fix` now also remediates `INCOMPATIBLE` tools
- **version**: `min_version` field in manifest for version tolerance; execution warns
  when installed version is below recommended but above minimum
- **parser**: `parse_failures_count` on `ToolResult`; surfaced in CLI and JSON output
- **onboarding**: First-run guidance when no tools are available; post-install next
  steps suggest `lintro init`, `lintro doctor`, `lintro check .`
- **homebrew**: Lightweight `lintro` formula (binary); `lintro-full` formula (PyPI with
  bundled tools)
- **tsc/vue-tsc**: Support TypeScript project references in monorepos — automatic
  sub-project discovery via `references` and directory walking (#803, #805)
- **tsc/vue-tsc**: Per-project framework detection in monorepos — Astro/Vue/Svelte
  detection is scoped per sub-project, not globally
- **tsc/vue-tsc**: "Deepest tsconfig wins" partitioning — overlapping parent/child
  configs no longer cause duplicate checking under conflicting compiler options
- **AI-Powered Features** (BYO API key, install with `'lintro[ai]'`):
  - AI-powered issue summaries with pattern analysis and prioritized actions
  - Interactive fix suggestions with AI-generated code diffs
  - AI-driven risk classification (`safe-style` vs `behavioral-risk`)
  - Multi-provider support: Anthropic Claude and OpenAI GPT
  - Post-fix summary contextualizing applied changes
  - Configurable retry, context lines, search radius, and timeout settings
  - Docker AI support via `WITH_AI` build arg
- **Plugin Architecture Migration**: Complete migration from tool-specific classes to
  unified plugin system
  - **API Changes**:
    - Old: `from lintro.tools.implementations.tool_ruff import RuffTool` and
      `RuffTool()`
    - New: `from lintro.plugins import ToolRegistry` and `ToolRegistry.get("ruff")`
    - Tool instances now expose `tool.definition.name` instead of `tool.name`
  - **Deleted Modules**:
    - All `lintro/tools/implementations/tool_*.py` files (12 files)
    - `lintro/tools/core/tool_base.py`
    - `lintro/models/core/tool.py` and `tool_config.py`
    - All `lintro/formatters/tools/*_formatter.py` files (13 files)
    - `lintro/tools/implementations/yamllint_config.py` and `yamllint_runner.py`
  - **New Plugin System**:
    - Tool definitions now in `lintro/tools/definitions/*.py`
    - Plugins use `lintro.plugins.BaseToolPlugin` base class
    - Unified formatter at `lintro/formatters/unified.py` replaces per-tool formatters
    - `ToolRegistry.get("tool_name")` to get tool instances
- **Python Version**: Lowered minimum Python version from 3.13 to 3.11
  - `pyproject.toml` updated with classifiers for 3.11, 3.12, 3.13
- **tsc/vue-tsc**: Respect tsconfig.json `include`/`exclude`/`files` scoping instead of
  overriding with all discovered files (#851)
- **Critical**: Fixed circular import bug in `lintro.parsers` module
  - Issue:
    `ImportError: cannot import name 'bandit' from partially initialized module 'lintro.parsers'`
    when running lintro as a dependency
  - Root causes:
    1. Eager imports in `parsers/__init__.py` causing circular dependencies
    2. Missing `lintro.parsers.bandit` package in setuptools configuration
  - Impact: Prevents lintro CLI from working when installed as a wheel distribution
  - Fix:
    1. Replaced eager imports with lazy loading via `__getattr__` in
       `lintro/parsers/__init__.py`
    2. Added `lintro.parsers.bandit` to setuptools packages list
  - Tests: Added comprehensive import tests for direct imports and lazy loading patterns
  - Verified: Works in both editable install (development) and built wheel (production)
- **PyPI Publication Workflow**: Fixed test failures in PyPI publish workflow by adding
  missing tool installation step
  - Added tool installation step (`./scripts/utils/install-tools.sh --local`) to PyPI
    workflow
  - Added PATH setup to ensure tools are available during test execution
  - Now matches the tool setup used in the main CI workflow
- **Tool Installation Script**: Improved compatibility with uv-based Python environments
  - Updated `install-tools.sh` to use `uv pip install` for Python packages when uv is
    available
  - Added detection for GitHub Actions environment and uv availability
  - Maintains fallback to pip for environments without uv
- **Package Distribution**: Fixed MANIFEST.in file patterns to eliminate build warnings
  - Updated Dockerfile pattern to match actual file names (`Dockerfile.*`)
  - Removed unnecessary `.rst` and `.txt` patterns for docs directory
  - Clean build process with no warnings during package creation
- **Files Modified**:
  - `.github/workflows/publish-pypi.yml` - Added tool installation and PATH setup
  - `scripts/utils/install-tools.sh` - Improved uv compatibility for Python package
    installation
  - `MANIFEST.in` - Fixed file inclusion patterns
- **Root Cause**: PyPI publish workflow was missing external tool dependencies (ruff,
  darglint, prettier, yamllint, hadolint) that integration tests require
- **Impact**: All tests now pass in PyPI publication workflow, enabling successful
  package distribution
- CI script path references for coverage comments
- Package metadata and classifiers
- Logo display in README for PyPI compatibility
- Initial release preparation
- PyPI package configuration
- MANIFEST.in file for asset inclusion
- CHANGELOG.md for version tracking

## [0.1.0] - 2024-07-26

### Added

- Initial release of Lintro
- Unified CLI interface for multiple code quality tools
- Support for Ruff, Darglint, Prettier, Yamllint, and Hadolint
- Multiple output formats (grid, JSON, HTML, CSV, Markdown)
- Auto-fixing capabilities where supported
- Docker support and containerized environments
- Comprehensive test suite with 85% coverage
- CI/CD integration with GitHub Actions
- Documentation and usage examples

### Features

- **Unified CLI**: Single command interface for all tools
- **Multi-language support**: Python, JavaScript, YAML, Docker
- **Rich output formatting**: Beautiful table views and multiple formats
- **Auto-fixing**: Automatic issue resolution where possible
- **Docker ready**: Containerized execution for consistency
- **CI/CD integration**: GitHub Actions workflows for automation

### Supported Tools

- **Ruff**: Python linting and formatting
- **Darglint**: Python docstring validation
- **Prettier**: JavaScript/TypeScript/JSON formatting
- **Yamllint**: YAML syntax and style checking
- **Hadolint**: Dockerfile best practices

### Technical Details

- Python 3.13+ compatibility (historical; minimum later lowered to 3.11)
- MIT License
- Comprehensive type hints
- Google-style docstrings
- Ruff and MyPy linting
- 85% test coverage
- Docker containerization

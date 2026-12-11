"""Contract tests for the semgrep image smoke test (#3618).

``semgrep --version`` never reaches the scan path that crashed under CPython
3.15 with an unlimited hard stack limit, so the image checks run
``scripts/ci/smoke-test-semgrep-scan.sh``. These tests pin what that script
asserts, how it launches the container, and that every image that ships
semgrep runs it.
"""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404 - runs the script under test; every call is shell=False
from pathlib import Path

import pytest
from assertpy import assert_that

from tests.unit.workflow_wiring_helpers import _REPO_ROOT, _load_workflow

_SCRIPT = _REPO_ROOT / "scripts" / "ci" / "smoke-test-semgrep-scan.sh"
_SCRIPT_REF = "scripts/ci/smoke-test-semgrep-scan.sh"

# A stand-in `docker` that logs its argv, answers `getent` and the version
# probe, and prints a canned scan report for the `semgrep` entrypoint.
_STUB_DOCKER = """\
#!/usr/bin/env bash
printf '%s\\n' "$*" >>"$STUB_LOG"
case " $* " in
*" --entrypoint getent "*) exit "${STUB_GETENT_RC:-0}" ;;
*" --entrypoint semgrep "*)
	printf '%s' "${STUB_SCAN_JSON:-}"
	exit "${STUB_SCAN_RC:-0}"
	;;
esac
exit 0
"""

# macOS has no `timeout`; the script bounds each docker call with it.
_STUB_TIMEOUT = '#!/usr/bin/env bash\nshift\nexec "$@"\n'

_GOOD_REPORT = {
    "errors": [],
    "results": [
        {
            "check_id": "tmp.smoke.lintro-image-smoke-eval",
            "path": "/smoke/src/violation.py",
        },
    ],
}

requires_jq = pytest.mark.skipif(
    shutil.which("jq") is None,
    reason="the smoke script parses semgrep's report with jq",
)


def _run_script(
    *,
    tmp_path: Path,
    report: dict[str, object] | None = None,
    scan_rc: int = 0,
    getent_rc: int = 0,
    image: str | None = "ghcr.io/example/image:tag",
    platform: str | None = None,
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run the smoke script against a stub ``docker``.

    Args:
        tmp_path: Scratch directory holding the stubs and the argv log.
        report: JSON report the stub scan prints; ``None`` prints nothing.
        scan_rc: Exit status the stub scan returns.
        getent_rc: Exit status of the stub ``getent passwd lintro`` lookup.
        image: ``IMAGE`` value; ``None`` leaves it unset.
        platform: ``PLATFORM`` value; ``None`` leaves it unset.

    Returns:
        The finished script run and the argv line of every ``docker`` call.
    """
    stub_dir = tmp_path / "stubs"
    stub_dir.mkdir()
    for name, body in (("docker", _STUB_DOCKER), ("timeout", _STUB_TIMEOUT)):
        stub = stub_dir / name
        stub.write_text(body, encoding="utf-8")
        stub.chmod(0o755)
    log = tmp_path / "docker.log"
    env = {
        "PATH": f"{stub_dir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path),
        "STUB_LOG": str(log),
        "STUB_GETENT_RC": str(getent_rc),
        "STUB_SCAN_RC": str(scan_rc),
        "STUB_SCAN_JSON": json.dumps(report) if report is not None else "",
    }
    if image is not None:
        env["IMAGE"] = image
    if platform is not None:
        env["PLATFORM"] = platform
    result = subprocess.run(  # nosec B603 - fixed argv, shell=False, stub docker
        [str(_SCRIPT)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return result, calls


def _scan_call(calls: list[str]) -> str:
    """Return the argv line of the ``docker run`` that executes semgrep.

    Args:
        calls: Every recorded ``docker`` argv line.

    Returns:
        The line for the semgrep scan.
    """
    scans = [call for call in calls if "--entrypoint semgrep" in call]
    assert_that(scans).described_as("semgrep scan calls").is_length(1)
    return scans[0]


@requires_jq
def test_scan_launches_as_non_root_offline_with_the_stack_limit(
    tmp_path: Path,
) -> None:
    """The limit is set at launch, the scan is offline and runs as ``lintro``.

    Args:
        tmp_path: Scratch directory for the stubs.
    """
    result, calls = _run_script(
        tmp_path=tmp_path,
        report=_GOOD_REPORT,
        platform="linux/arm64",
    )

    assert_that(result.returncode).described_as(result.stderr).is_equal_to(0)
    scan = _scan_call(calls)
    assert_that(scan).contains("--ulimit stack=8388608:-1")
    assert_that(scan).contains("--user lintro")
    assert_that(scan).contains("--network none")
    assert_that(scan).contains("--platform linux/arm64")
    assert_that(scan).contains("--metrics off")
    assert_that(scan).contains("--config /smoke/rules.yml")


@requires_jq
def test_scan_falls_back_to_a_numeric_user_when_the_image_has_no_lintro(
    tmp_path: Path,
) -> None:
    """The tools image ships the toolchain, not the user; uid 1000 is used.

    Args:
        tmp_path: Scratch directory for the stubs.
    """
    result, calls = _run_script(tmp_path=tmp_path, report=_GOOD_REPORT, getent_rc=2)

    assert_that(result.returncode).described_as(result.stderr).is_equal_to(0)
    scan = _scan_call(calls)
    assert_that(scan).contains("--user 1000:1000")
    assert_that(scan).does_not_contain("--platform")


@requires_jq
@pytest.mark.parametrize(
    ("report", "case"),
    [
        pytest.param({"errors": [], "results": []}, "no findings", id="no-findings"),
        pytest.param(
            {
                "errors": [],
                "results": [
                    {
                        "check_id": "tmp.smoke.some-other-rule",
                        "path": "/smoke/src/violation.py",
                    },
                ],
            },
            "wrong rule",
            id="wrong-rule",
        ),
        pytest.param(
            {
                "errors": [],
                "results": [
                    {
                        "check_id": "tmp.smoke.lintro-image-smoke-eval",
                        "path": "/smoke/src/other.py",
                    },
                ],
            },
            "wrong file",
            id="wrong-file",
        ),
        pytest.param(
            {
                "errors": [{"type": "SemgrepError", "message": "boom"}],
                "results": _GOOD_REPORT["results"],
            },
            "reported errors",
            id="reported-errors",
        ),
    ],
)
def test_scan_fails_unless_the_expected_rule_and_file_come_back(
    tmp_path: Path,
    report: dict[str, object],
    case: str,
) -> None:
    """A clean exit status alone is not enough; the finding must match.

    Args:
        tmp_path: Scratch directory for the stubs.
        report: Report the stub scan prints.
        case: Human label for the failure mode, for the assertion message.
    """
    result, _ = _run_script(tmp_path=tmp_path, report=report)

    assert_that(result.returncode).described_as(case).is_not_equal_to(0)
    assert_that(result.stderr).contains("did not report lintro-image-smoke-eval")


@requires_jq
def test_scan_fails_when_semgrep_crashes(tmp_path: Path) -> None:
    """A non-zero semgrep exit fails the smoke test even with a report.

    Args:
        tmp_path: Scratch directory for the stubs.
    """
    result, _ = _run_script(tmp_path=tmp_path, report=_GOOD_REPORT, scan_rc=139)

    assert_that(result.returncode).is_not_equal_to(0)
    assert_that(result.stderr).contains("semgrep exited 139")


def test_scan_requires_an_image(tmp_path: Path) -> None:
    """The script refuses to run without ``IMAGE``.

    Args:
        tmp_path: Scratch directory for the stubs.
    """
    result, calls = _run_script(tmp_path=tmp_path, image=None)

    assert_that(result.returncode).is_not_equal_to(0)
    assert_that(result.stderr).contains("IMAGE is required")
    assert_that(calls).is_empty()


def test_script_is_executable() -> None:
    """The reusable workflow executes the script directly."""
    assert_that(_SCRIPT.stat().st_mode & 0o111).is_not_equal_to(0)


@pytest.mark.parametrize(
    ("workflow", "job"),
    [
        pytest.param("docker-tools-publish.yml", "tools-image", id="tools-publish"),
        pytest.param(
            "docker-tools-promote.yml",
            "publish-fallback",
            id="tools-promote",
        ),
        pytest.param(
            "docker-tools-candidate.yml",
            "candidate-build",
            id="tools-candidate",
        ),
        pytest.param("docker-build-publish.yml", "docker-full", id="full"),
        pytest.param("docker-build-publish.yml", "docker-ai", id="ai"),
    ],
)
def test_every_image_that_ships_semgrep_runs_the_scan_per_platform(
    workflow: str,
    job: str,
) -> None:
    """Tools, full and AI images run the scan on both architectures.

    Args:
        workflow: Workflow file name under ``.github/workflows``.
        job: Job that calls the reusable docker workflow.
    """
    inputs = _load_workflow(name=workflow)["jobs"][job]["with"]

    assert_that(inputs["platforms"]).contains("linux/amd64", "linux/arm64")
    assert_that(inputs["smoke-test-script"]).is_equal_to(_SCRIPT_REF)
    assert_that(inputs).does_not_contain_key("smoke-test")


def test_docker_ci_scans_the_ci_built_image_on_pull_requests() -> None:
    """The PR-time gate runs the script against the CI-built image."""
    steps = _load_workflow(name="docker-ci.yml")["jobs"]["integration-test"]["steps"]
    scan = [s for s in steps if s.get("name") == "Smoke Test Semgrep Scan"]

    assert_that(scan).is_length(1)
    assert_that(scan[0]["run"]).is_equal_to(_SCRIPT_REF)
    assert_that(scan[0]["env"]["IMAGE"]).is_equal_to("py-lintro:latest")
    assert_that(scan[0]["if"]).contains("pipeline != 'false'")


@pytest.mark.parametrize(
    "workflow",
    [
        "docker-tools-publish.yml",
        "docker-tools-promote.yml",
        "docker-tools-candidate.yml",
    ],
)
def test_editing_the_script_triggers_the_tools_image_workflows(
    workflow: str,
) -> None:
    """A change to the smoke script re-runs the workflows that depend on it.

    Args:
        workflow: Workflow file name under ``.github/workflows``.
    """
    loaded = _load_workflow(name=workflow)
    # YAML 1.1 reads an unquoted ``on`` as True; these files quote it.
    triggers = loaded.get("on", loaded.get(True))
    paths = [
        path
        for event in triggers.values()
        if isinstance(event, dict)
        for path in event.get("paths", [])
    ]

    assert_that(paths).contains(_SCRIPT_REF)

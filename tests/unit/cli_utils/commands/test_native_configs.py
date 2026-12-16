"""Native init and doctor contracts on isolated projects (#3678)."""

from __future__ import annotations

import hashlib
import json
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml
from assertpy import assert_that
from click.testing import CliRunner, Result

from lintro import __version__
from lintro.cli_utils.commands.doctor import doctor_command
from lintro.cli_utils.commands.init import init_command
from lintro.cli_utils.config_explain import explain_tool
from lintro.config.config_loader import clear_config_cache
from lintro.config.config_validator import validate_config_file
from lintro.utils.config import clear_pyproject_cache
from lintro.utils.jsonc import load_jsonc

CONFIG = Path(".lintro-config.yaml")
FULL = ["--profile", "full", "--with-native-configs"]
FILES = (
    ".prettierrc.json",
    ".yamllint",
    ".markdownlint-cli2.jsonc",
    ".htmlvalidate.json",
    "pyproject.toml",
)


@pytest.fixture(autouse=True)
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate projects and avoid unrelated installation and environment probes."""
    monkeypatch.chdir(tmp_path)
    clear_config_cache()
    clear_pyproject_cache()
    monkeypatch.setattr(
        "lintro.cli_utils.commands.doctor.collect_tool_checks",
        lambda **kwargs: [],
    )
    monkeypatch.setattr(
        "lintro.cli_utils.commands.doctor.collect_full_environment",
        lambda: None,
    )


def _init(*args: str, answer: str = "") -> Result:
    """Run the actual init flow and require success."""
    result = CliRunner().invoke(init_command, args, input=answer)
    assert_that(result.exit_code).described_as(result.output).is_zero()
    return result


def _doctor(*args: str) -> str:
    """Reload the project as a fresh invocation would."""
    clear_config_cache()
    result = CliRunner().invoke(doctor_command, args)
    assert_that(result.exit_code).described_as(result.output).is_zero()
    return result.output


def _records() -> dict[str, Any]:
    """Read the recorded project provenance."""
    return dict(yaml.safe_load(CONFIG.read_text())["generated"])


def test_native_recipes_and_provenance() -> None:
    """Each tool reads its own width spelling and compatibility settings."""
    _init(*FULL, "--line-length", "102")
    assert_that(json.loads(Path(FILES[0]).read_text())).is_equal_to(
        {"printWidth": 102, "proseWrap": "always"},
    )
    assert_that(yaml.safe_load(Path(FILES[1]).read_text())).is_equal_to(
        {
            "extends": "default",
            "rules": {
                "comments": {"min-spaces-from-content": 1},
                "line-length": {"max": 102},
            },
        },
    )
    assert_that(load_jsonc(Path(FILES[2]).read_text())).is_equal_to(
        {
            "config": {
                "MD013": {"line_length": 102, "code_blocks": False, "tables": False},
            },
        },
    )
    assert_that(json.loads(Path(FILES[3]).read_text())).is_equal_to(
        {"extends": ["html-validate:recommended", "html-validate:prettier"]},
    )
    assert_that(tomllib.loads(Path(FILES[4]).read_text())).is_equal_to(
        {"tool": {"ruff": {"line-length": 102}}},
    )
    records = _records()
    assert_that(sorted(records)).is_equal_to(sorted(FILES))
    for name, record in records.items():
        assert_that(record["version"]).is_equal_to(__version__)
        assert_that(record["recipe"]).matches(r"^sha256:[a-f0-9]{64}$")
        assert_that(record["inputs_hash"]).matches(r"^sha256:[a-f0-9]{64}$")
        if name != "pyproject.toml":
            digest = hashlib.sha256(Path(name).read_bytes()).hexdigest()
            assert_that(record["content"]).is_equal_to("sha256:" + digest)
        if name != ".htmlvalidate.json":
            assert_that(record["inputs"]).is_equal_to({"line_length": 102})
    assert_that(CONFIG.read_text()).does_not_contain("enforce:")
    assert_that(validate_config_file(CONFIG).warnings).is_empty()
    snapshot = {p: p.read_bytes() for p in Path.cwd().iterdir() if p.is_file()}
    _init(*FULL, "--line-length", "102")
    for path, content in snapshot.items():
        assert_that(path.read_bytes()).is_equal_to(content)


@pytest.mark.parametrize("flag", ["--with-native-configs", "--update-native-configs"])
def test_retry_adopts_only_exact_recipes(
    flag: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Recover a failed provenance write without claiming a customized file."""
    CONFIG.write_text("execution: {enabled_tools: [markdownlint, prettier]}\n")
    custom = Path(FILES[0])
    custom.write_text('{"printWidth": 88, "proseWrap": "always"}\n')
    markdown = Path(FILES[2])

    def fail_write(_path: Path, _data: bytes) -> None:
        raise OSError("project write failed")

    with monkeypatch.context() as patch:
        patch.setattr("lintro.cli_utils.native_configs.atomic_write_bytes", fail_write)
        failed = CliRunner().invoke(init_command, [flag])
    assert_that(failed.exit_code).is_equal_to(1)
    assert_that(CONFIG.read_text()).does_not_contain("generated:")
    snapshot = {p: (p.read_bytes(), p.stat().st_ino) for p in (markdown, custom)}
    _init(flag)
    records = _records()
    assert_that(list(records)).is_equal_to([markdown.name])
    digest = hashlib.sha256(snapshot[markdown][0]).hexdigest()
    assert_that(records[markdown.name]["content"]).is_equal_to("sha256:" + digest)
    for path, original in snapshot.items():
        assert_that((path.read_bytes(), path.stat().st_ino)).is_equal_to(original)
    assert_that(failed.output).contains(
        f"Already written: {markdown}",
        "project write failed",
    )


def test_force_retains_provenance_across_profile_changes() -> None:
    """Regenerating the project must preserve seeds and pending drift warnings."""
    _init(*FULL, "--line-length", "102")
    data = yaml.safe_load(CONFIG.read_text())
    records = data["generated"]
    records[FILES[0]]["recipe"] = "sha256:" + "0" * 64
    data["generated"]["../other"] = {}
    CONFIG.write_text(yaml.safe_dump(data))
    path = Path(FILES[0])
    edited = path.read_text().replace("102", "120")
    path.write_text(edited)
    _init("--static", "--minimal", "--force", "--with-native-configs")
    assert_that(_records()).is_equal_to({name: records[name] for name in FILES})
    assert_that(path.read_text()).is_equal_to(edited)
    assert_that(_doctor()).contains(path.name, "user-edited")


def test_anchored_yaml_skipped_without_blocking_other_files() -> None:
    """An unsafe insertion point must leave the YAML intact and allow siblings."""
    path = Path(FILES[1])
    original = "rules: &rules\n  comments: disable\n"
    path.write_text(original)
    result = _init("--profile", "full", "--update-native-configs")
    assert_that(result.output).contains("Skipped .yamllint", "anchor")
    assert_that(path.read_text()).is_equal_to(original)
    assert_that(_records()).does_not_contain(path.name)
    assert_that(Path(FILES[0]).exists()).is_true()


@pytest.mark.parametrize(
    ("name", "original", "addition"),
    [
        (FILES[0], '{\r\n    "semi" : false\r\n}\r\n', '"printWidth": 88'),
        (FILES[1], "---\nrules:\n  comments: disable  # keep\n", "max: 88"),
        (
            FILES[2],
            '{ // keep }\n  "config": {"MD013": {"tables": true,},},\n}\n',
            '"line_length": 88',
        ),
        (FILES[3], '{"rules": { "foo": "off" }}', "html-validate:prettier"),
        (FILES[4], "[project]\nname = 'demo' # untouched\n", "line-length = 88"),
    ],
)
def test_reviewed_additions(name: str, original: str, addition: str) -> None:
    """Skip by default, show a diff, preserve existing bytes and conflicting keys."""
    path = Path(name)
    path.write_bytes(original.encode())
    _init(*FULL, "--force")
    assert_that(path.read_bytes()).is_equal_to(original.encode())
    assert_that(_records()).does_not_contain(name)
    declined = _init("--update-native-configs", answer="n\n")
    assert_that(declined.output).contains(addition)
    assert_that(path.read_bytes()).is_equal_to(original.encode())
    _init("--update-native-configs", answer="y\n")
    result = path.read_bytes().decode()
    assert_that(result).contains(addition)
    remaining = iter(result)
    assert_that(all(char in remaining for char in original)).is_true()
    assert_that(_records()).contains_key(name)
    if name == FILES[2]:
        assert_that(load_jsonc(result)["config"]["MD013"]["tables"]).is_true()
    if name == FILES[0]:
        assert_that(result).contains('\r\n    "semi" : false\r\n')


@pytest.mark.parametrize(
    "name",
    ["prettier.config.js", "html-validate.config.mjs", ".markdownlint-cli2.cjs"],
)
def test_executable_configs_are_report_only(name: str) -> None:
    """Executable configs cannot be replaced or shadowed."""
    original = "throw Error('never execute')"
    Path(name).write_text(original)
    result = _init(*FULL)
    assert_that(result.output).contains(name)
    assert_that(Path(name).read_text()).is_equal_to(original)
    assert_that(len(_records())).is_equal_to(4)


def test_existing_selection_and_run_options() -> None:
    """Respect disabled tools, native discovery and an explicit run selector."""
    source = (
        "# keep this\nexecution:\n  enabled_tools: [yamllint, prettier, ruff, markdownlint]\n"
        "tools:\n  yamllint: {config_file: lint.yml}\n  markdownlint: false\n"
        "  prettier: {timeout: 31}\n"
    )
    CONFIG.write_text(source)
    Path("ruff.toml").write_text("line-length = 77\n")
    result = _init("--with-native-configs")
    assert_that(result.output).does_not_contain("black owns FORMAT")
    assert_that(CONFIG.read_text()).contains(source)
    assert_that(list(_records())).is_equal_to([FILES[0]])
    assert_that(json.loads(Path(FILES[0]).read_text())).does_not_contain("timeout")
    for name in FILES[1:]:
        assert_that(Path(name).exists()).is_false()


@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        (FILES[0], "88", "92"),
        (FILES[1], "88", "100"),
        (FILES[2], "88", "96"),
        (FILES[3], "recommended", "custom"),
        (FILES[4], "88", "99"),
    ],
)
def test_doctor_matrix(name: str, old: str, new: str) -> None:
    """Only recipe changes prompt action, and only edited files need a diff."""
    _init(*FULL)
    path = Path(name)
    before = path.read_text()
    if name == "pyproject.toml":
        before += "\n[project]\nname = 'unrelated'\n"
        path.write_text(before)
    assert_that(json.loads(_doctor("--json"))["native_configs"]).is_empty()
    base = CONFIG.read_text()
    data = yaml.safe_load(base)
    data["generated"][name]["recipe"] = "sha256:" + "0" * 64
    changed = yaml.safe_dump(data)
    CONFIG.write_text(changed)
    updates = json.loads(_doctor("--json"))["native_configs"]
    assert_that(updates).is_length(1)
    assert_that(updates[0]["status"]).is_equal_to("update_available")
    CONFIG.write_text(base)
    edited = before.replace(old, new)
    path.write_text(edited)
    assert_that(json.loads(_doctor("--json"))["native_configs"]).is_empty()
    CONFIG.write_text(changed)
    warning = _doctor()
    assert_that(warning).contains(name, "user-edited", "---", "+++", new, old)
    assert_that(warning).does_not_contain("unrelated")
    assert_that(path.read_text()).is_equal_to(edited)
    assert_that(CONFIG.read_text()).is_equal_to(changed)


def test_upgrade_only_changes_native_discovery_after_opt_in() -> None:
    """An existing project retains its run arguments until it requests generation."""
    CONFIG.write_text("execution: {enabled_tools: [prettier]}\n")
    Path("doc.md").write_text("# Heading\n")
    before = explain_tool("prettier", path="doc.md")
    assert_that(json.loads(_doctor("--json"))["native_configs"]).is_empty()
    assert_that(explain_tool("prettier", path="doc.md").commands).is_equal_to(
        before.commands,
    )
    assert_that(Path(FILES[0]).exists()).is_false()
    _init("--with-native-configs")
    after = explain_tool("prettier", path="doc.md")
    assert_that(before.native_config.status.value).is_equal_to("generated")
    assert_that(after.native_config.status.value).is_equal_to("tool-discovery")
    assert_that(after.native_config.detail).contains(FILES[0])


def test_symlinks_are_never_written_or_diffed() -> None:
    """A managed path replaced by a symlink is unsafe even after explicit consent."""
    _init(*FULL)
    target = Path("private")
    target.write_text('{"password":"secret"}')
    path = Path(FILES[0])
    path.unlink()
    path.symlink_to(target)
    result = _init("--update-native-configs", answer="y\n")
    assert_that(result.output).contains("symlink")
    assert_that(_doctor()).does_not_contain("secret")
    assert_that(target.read_text()).is_equal_to('{"password":"secret"}')


def test_update_acknowledgement_preserves_edits_and_reuses_seed() -> None:
    """A changed recipe can be acknowledged without replacing an edited value."""
    _init("--profile", "web", "--with-native-configs", "--line-length", "110")
    path = Path(FILES[0])
    edited = path.read_text().replace("110", "120")
    path.write_text(edited)
    original = _records()[path.name]
    obsolete = CONFIG.read_text().replace(original["recipe"], "sha256:" + 64 * "a")
    CONFIG.write_text(obsolete)
    _init("--with-native-configs")
    assert_that(CONFIG.read_text()).is_equal_to(obsolete)
    review = _init("--update-native-configs", answer="y\n")
    assert_that(review.output).contains("acknowledge", "110", "120")
    assert_that(path.read_text()).is_equal_to(edited)
    updated = _records()[path.name]
    assert_that(updated["recipe"]).is_equal_to(original["recipe"])
    assert_that(updated["content"]).is_not_equal_to(original["content"])
    assert_that(json.loads(_doctor("--json"))["native_configs"]).is_empty()
    path.unlink()
    assert_that(_doctor()).contains("Missing", path.name)
    _init("--update-native-configs")
    assert_that(json.loads(path.read_text())["printWidth"]).is_equal_to(110)


def test_invalid_existing_config_aborts_before_creating_other_files() -> None:
    """Reject a malformed edit without leaving partially generated siblings."""
    path = Path(FILES[2])
    original = '{"config": invalid}'
    path.write_text(original)
    result = CliRunner().invoke(
        init_command,
        ["--profile", "full", "--update-native-configs"],
    )
    assert_that(result.exit_code).is_equal_to(1)
    assert_that(result.output).contains("Native configuration failed")
    assert_that(path.read_text()).is_equal_to(original)
    assert_that(CONFIG.exists()).is_false()
    assert_that(Path(FILES[0]).exists()).is_false()


def test_doctor_only_reads_known_project_records() -> None:
    """An untrusted provenance filename never selects an arbitrary path."""
    _init(*FULL)
    data = yaml.safe_load(CONFIG.read_text())
    records = data["generated"]
    records["../outside.json"] = records.pop(FILES[0])
    records[FILES[1]]["version"] = "0.0.1"
    records[FILES[2]]["inputs_hash"] = "sha256:" + "f" * 64
    CONFIG.write_text(yaml.safe_dump(data))
    notices = json.loads(_doctor("--json"))["native_configs"]
    assert_that(notices).is_length(1)
    assert_that(notices[0]["path"]).is_equal_to(FILES[2])
    assert_that(notices[0]["status"]).is_equal_to("update_available")
    assert_that(
        json.loads(_doctor("--json", "--tools", "ruff"))["native_configs"],
    ).is_empty()

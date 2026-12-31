"""Ask pytest for its settings through its own plugin interface (#4011)."""

from __future__ import annotations

import json
import os
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, fields
from pathlib import Path
from tempfile import TemporaryDirectory

#: Name of the plugin, which pytest imports.
PROBE_MODULE: str = "lintro_settings_probe"

#: The plugin. It only reads, runs in the counting of the tests and not in the
#: test run, and must work with every Python that pytest supports. xdist and
#: pytest-timeout are there when their options are: a project may define a
#: ``--timeout`` of its own.
_SOURCE: str = """
import json
import os
import shlex


def pytest_configure(config):
    option = config.option
    has_timeout = hasattr(option, "timeout_method")

    def is_set(name):
        given = [getattr(option, name, None), os.environ.get("PYTEST_" + name.upper())]
        return any(v not in (None, "") for v in given + [config.getini(name)])

    report = getattr(option, "xmlpath", None)
    if report:
        report = os.path.abspath(os.path.expanduser(os.path.expandvars(report)))
    workers = getattr(option, "numprocesses", None)
    # "auto" is also the default, so look whether somebody wrote it.
    given = list(config.getini("addopts"))
    given += shlex.split(os.environ.get("PYTEST_ADDOPTS", ""))
    facts = {
        "has_xdist": hasattr(option, "numprocesses"),
        "has_timeout": has_timeout,
        "workers": None if workers is None else str(workers),
        "sets_timeout": has_timeout and is_set("timeout"),
        "sets_timeout_method": has_timeout and is_set("timeout_method"),
        "sets_traceback": any(a.split("=")[0] == "--tb" for a in given),
        "report": report or None,
    }
    with open(os.path.join(os.path.dirname(__file__), "facts.json"), "w") as file:
        json.dump(facts, file)
"""


@dataclass(frozen=True)
class PytestFacts:
    """What the pytest that runs the tests says, before Lintro adds anything.

    Attributes:
        is_silent: Whether pytest did not say what the project sets.
        has_xdist: Whether it has pytest-xdist; None when it did not say.
        has_timeout: Whether it has pytest-timeout; None when it did not say.
        workers: Number of workers the project sets.
        sets_timeout: Whether the project sets a time limit for each test.
        sets_timeout_method: Whether the project says how to enforce it.
        sets_traceback: Whether the project sets a traceback style.
        report: Absolute path of the JUnit report the project asks for.
    """

    is_silent: bool = False
    has_xdist: bool | None = None
    has_timeout: bool | None = None
    workers: str | None = None
    sets_timeout: bool = False
    sets_timeout_method: bool = False
    sets_traceback: bool = False
    report: str | None = None


@dataclass(frozen=True)
class Probe:
    """A plugin ready to be loaded, and the place where it answers.

    Attributes:
        folder: Temporary folder with the plugin.
    """

    folder: Path

    @property
    def arguments(self) -> list[str]:
        """Return the arguments that load the plugin.

        Returns:
            list[str]: Arguments for pytest.
        """
        return ["-p", PROBE_MODULE]

    @property
    def environment(self) -> dict[str, str]:
        """Return the environment in which pytest finds the plugin.

        Returns:
            dict[str, str]: Variables to add to the environment.
        """
        paths = [str(self.folder), os.environ.get("PYTHONPATH", "")]
        return {"PYTHONPATH": os.pathsep.join(path for path in paths if path)}

    def answer_with_plugins(self, plugins: Collection[str] | None) -> None:
        """Answer for a pytest that refused the plugin.

        Args:
            plugins: Names of the plugins it has, or None when unknown.
        """
        if plugins is not None:
            facts = {
                "is_silent": True,
                "has_xdist": "pytest-xdist" in plugins,
                "has_timeout": "pytest-timeout" in plugins,
            }
            (self.folder / "facts.json").write_text(json.dumps(facts), encoding="utf-8")

    def facts(self) -> PytestFacts:
        """Read what pytest said.

        Returns:
            PytestFacts: The answer; a silent one when pytest did not get far
                enough to give it.
        """
        try:
            said = json.loads((self.folder / "facts.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return PytestFacts(is_silent=True)
        known = {field.name for field in fields(PytestFacts)}
        return PytestFacts(**{key: said[key] for key in known & said.keys()})


@contextmanager
def settings_probe() -> Iterator[Probe]:
    """Provide the plugin for one run of pytest.

    Yields:
        Probe: The plugin, which is removed afterwards.
    """
    with TemporaryDirectory(prefix="lintro-pytest-") as name:
        folder = Path(name).resolve()
        (folder / f"{PROBE_MODULE}.py").write_text(_SOURCE, encoding="utf-8")
        yield Probe(folder)

"""Trivy tool package.

Everything the ``trivy`` tool owns lives here: the plugin and its
:class:`~lintro.plugins.protocol.ToolDefinition` in
:mod:`lintro.tools.trivy.definition`. Plugin discovery enters the package
through that module (#2311).
"""

from lintro.tools.trivy.database import DB_MISSING_HELP, is_db_error
from lintro.tools.trivy.definition import TRIVY_DEFAULT_TIMEOUT, TrivyPlugin
from lintro.tools.trivy.suppressions import suppression_rows
from lintro.tools.trivy.workspace import (
    CONFIG_NAMES,
    DEFAULT_IGNOREFILE,
    find_config,
    find_run_dir,
    resolve_ignorefile,
)

__all__ = [
    "CONFIG_NAMES",
    "DB_MISSING_HELP",
    "DEFAULT_IGNOREFILE",
    "TRIVY_DEFAULT_TIMEOUT",
    "TrivyPlugin",
    "find_config",
    "find_run_dir",
    "is_db_error",
    "resolve_ignorefile",
    "suppression_rows",
]

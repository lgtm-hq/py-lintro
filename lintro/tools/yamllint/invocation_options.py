"""Resolve the options of one yamllint run.

yamllint has no ``--relaxed`` flag. Its relaxed preset is configuration:
``-d relaxed`` (inline config data) or ``extends: relaxed`` in a config file.
yamllint also refuses ``-c`` (config file) together with ``-d`` (config data),
so lintro decides here how its ``relaxed``, ``config_file`` and ``config_data``
options combine, and rejects every combination it cannot honour before yamllint
is started:

* ``relaxed`` alone becomes ``-d relaxed``.
* ``relaxed`` with ``config_data`` merges ``extends: relaxed`` into that data.
  The data must be a YAML mapping that does not set ``extends`` itself.
* ``relaxed`` with ``config_file`` is rejected: set ``extends: relaxed`` in the
  file instead.
* ``relaxed`` while a project config (``.yamllint``, ``.yamllint.yml`` or
  ``.yamllint.yaml``) is discovered for a file is rejected for the same reason.
  This check lives in the plugin because discovery depends on the file.
* ``config_file`` with ``config_data`` is rejected: yamllint takes one of them.

``strict`` and ``no_warnings`` are separate flags and combine with all of it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

import yaml

from lintro.enums.yamllint_format import normalize_yamllint_format
from lintro.tools.core.option_validators import validate_bool, validate_str
from lintro.utils.yaml_loader import safe_load

# The name of yamllint's built-in relaxed preset.
RELAXED_PRESET: str = "relaxed"
# Wide enough that PyYAML never folds the merged inline config over lines.
_NO_FOLD_WIDTH: int = 1 << 20


def discovered_config_conflict(config_path: str) -> str:
    """Explain why ``relaxed`` cannot be used next to a discovered config.

    Args:
        config_path: The project yamllint config found for a file.

    Returns:
        The message to show the user.
    """
    return (
        f"yamllint option relaxed cannot be used while the project config "
        f"{config_path} is in effect: yamllint takes the relaxed preset only as "
        "inline config data (-d), which it does not accept together with a "
        f"config file (-c). Set 'extends: {RELAXED_PRESET}' in {config_path} and "
        "drop the relaxed option, or remove the config file."
    )


def _inline_config(relaxed: bool, config_data: str | None) -> str | None:
    """Build the inline config data yamllint receives with ``-d``.

    Args:
        relaxed: Whether the relaxed preset was requested.
        config_data: The ``config_data`` option, if any.

    Returns:
        ``config_data`` unchanged without ``relaxed``; the bare preset name for
        ``relaxed`` alone; otherwise ``config_data`` with ``extends: relaxed``
        merged in.

    Raises:
        ValueError: If ``config_data`` cannot take the preset because it is not
            a YAML mapping or already sets ``extends``.
    """
    if not relaxed:
        return config_data
    if not config_data:
        return RELAXED_PRESET
    try:
        # lintro's loader keeps the first merge source winning, which stock
        # PyYAML gets wrong; the merged data is re-dumped with merges resolved.
        parsed = safe_load(config_data)
    except yaml.YAMLError as exc:
        raise ValueError(
            "yamllint option relaxed cannot be merged into config_data, which is "
            f"not valid YAML: {exc}",
        ) from exc
    if parsed is None:
        parsed = {}
    if not isinstance(parsed, dict):
        raise ValueError(
            "yamllint option relaxed needs config_data to be a YAML mapping to "
            f"merge 'extends: {RELAXED_PRESET}' into it",
        )
    if "extends" in parsed:
        raise ValueError(
            "yamllint option relaxed cannot be combined with config_data that "
            "already sets 'extends': yamllint allows one preset. Drop relaxed "
            f"or change the config_data to 'extends: {RELAXED_PRESET}'.",
        )
    merged = {"extends": RELAXED_PRESET, **parsed}
    return yaml.safe_dump(
        merged,
        default_flow_style=True,
        sort_keys=False,
        width=_NO_FOLD_WIDTH,
    ).strip()


@dataclass(frozen=True)
class YamllintRunOptions:
    """The validated options for one yamllint run.

    Attributes:
        format: yamllint output format name.
        config_file: Explicit config file for ``-c``, or None.
        config_data: The ``config_data`` option as given, or None.
        inline_config: The data for ``-d``: ``config_data`` with the relaxed
            preset merged in when ``relaxed`` is set, or None for no ``-d``.
        strict: Whether to pass ``--strict``.
        relaxed: Whether the relaxed preset was requested.
        no_warnings: Whether to pass ``--no-warnings``.
    """

    format: str
    config_file: str | None
    config_data: str | None
    inline_config: str | None
    strict: bool
    relaxed: bool
    no_warnings: bool

    @classmethod
    def from_mapping(cls, options: Mapping[str, object]) -> YamllintRunOptions:
        """Validate options and resolve how they combine.

        Args:
            options: Options such as ``self.options`` merged with the options
                given to ``check``. Keys other than yamllint's are ignored.

        Returns:
            The resolved options.

        Raises:
            ValueError: If a value has the wrong type or the combination of
                ``relaxed``, ``config_file`` and ``config_data`` is not allowed.
        """
        config_file = options.get("config_file")
        config_data = options.get("config_data")
        strict = options.get("strict")
        relaxed = options.get("relaxed")
        no_warnings = options.get("no_warnings")
        validate_str(config_file, "config_file")
        validate_str(config_data, "config_data")
        validate_bool(strict, "strict")
        validate_bool(relaxed, "relaxed")
        validate_bool(no_warnings, "no_warnings")

        # An empty string means "not set", as it always has for these options.
        file_opt = str(config_file) if config_file else None
        data_opt = str(config_data) if config_data else None
        use_relaxed = bool(relaxed)
        if file_opt and data_opt:
            raise ValueError(
                "yamllint options config_file and config_data cannot be "
                "combined: yamllint accepts one config source (-c or -d), not "
                "both. Remove one of them.",
            )
        if file_opt and use_relaxed:
            raise ValueError(
                "yamllint options relaxed and config_file cannot be combined: "
                "yamllint takes the relaxed preset only as inline config data "
                "(-d), which it does not accept together with a config file "
                f"(-c). Set 'extends: {RELAXED_PRESET}' in {file_opt} and drop "
                "the relaxed option, or drop config_file.",
            )
        format_name = normalize_yamllint_format(
            str(options.get("format") or "parsable"),
        ).name.lower()
        return cls(
            format=format_name,
            config_file=file_opt,
            config_data=data_opt,
            inline_config=_inline_config(use_relaxed, data_opt),
            strict=bool(strict),
            relaxed=use_relaxed,
            no_warnings=bool(no_warnings),
        )

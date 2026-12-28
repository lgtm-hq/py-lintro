#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# For license details, see the repository root LICENSE file.
"""Weekly live API smoke for every funded provider (#2600).

The repo's only live provider test used to be the CLI invocation smoke, which
is session- and subscription-bound, drifts with every vendor release, and — as
a scheduled job nobody watches — failed silently every Monday since 2026-08-10
on an exhausted prepaid balance. This script replaces it with the thing that is
actually cheap to keep green: a base URL, a key, a model, one trivial prompt,
sent through *lintro's own* provider code path so a green run proves the code a
review will run on, not a hand-rolled HTTP call.

The provider list is data, not code: ``providers.json`` next to this file
declares one row per provider, and the workflow expands active rows into jobs.
An optional ``parked`` reason suspends a row until funding returns (#2837);
delete the flag to unpark. Every row is still validated, and parked rows are
listed in notices and the job summary. Adding a provider is a row plus a secret.

Two subcommands:

``--emit-matrix``
    Print (and, under Actions, publish) the GitHub matrix built from the table,
    including the ``host:port`` each row needs on the harden-runner allowlist.

``--provider NAME``
    Run the smoke for one row. The credential arrives in the environment named
    by ``--credential-env`` (default ``LINTRO_SMOKE_CREDENTIAL``), never on
    argv. It is read where it is used and is never stored on a row, held on a
    config object that is rendered, or interpolated into any message: the
    table's ``key_env`` is the *name* of that variable, never a value.
    Drop provider errors quoting the live credential, even when masked.
    Scrub other key-shaped literals before reporting the remaining text.

Outcomes are reported twice over: as an exit code (0 answered, 1 failed, with
the error text written to the job summary and to ``--error-file`` so the
failure notifier can quote it on the tracker issue) and as an ``outcome`` step
output of ``success`` / ``failure`` / ``skipped``. A row whose credential
variable is empty exits 0 but reports ``skipped`` with a workflow notice, and
the workflow turns that into a *pending* commit status — a call that was never
made must never show a green tick. Directly selecting a parked row exits 2 with
``outcome=parked``, makes no call and posts no commit status.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Final
from urllib.parse import urlparse

#: The table that drives both the matrix and this script.
TABLE_PATH: Final[Path] = Path(__file__).with_name("providers.json")

#: Wire protocols lintro implements. A gateway (kimi, z.ai) is one of these
#: plus a base URL, which is exactly why the table has no gateway column.
SUPPORTED_PROTOCOLS: Final[frozenset[str]] = frozenset({"anthropic", "openai"})

#: Row names double as job names and as the ``ai-provider-smoke/<name>`` commit
#: status context, so they are constrained to what both accept.
_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

#: What an echoed model id may look like before it is printed on a pass. The
#: value is the gateway's; anything else (a redaction notice, prose) is shown
#: as ``?``.
_MODEL_ID_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9._:/@+-]{1,100}")

#: Credential variable names are uppercase environment identifiers.
_ENV_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Z][A-Z0-9_]*$")

#: The smoke prompt. Trivially cheap, and the answer is checkable — a provider
#: that returns an empty envelope, or any answer other than the word asked
#: for, must not be counted as a pass.
SMOKE_PROMPT: Final[str] = "Reply with the single word: pong"

#: Characters kept from an unexpected answer when it is reported. Long enough
#: to recognise an error envelope, short enough not to paste a page into an
#: issue comment.
_ANSWER_EXCERPT: Final[int] = 200

#: Punctuation stripped from both ends before the answer is compared.
_ANSWER_TRIM: Final[str] = " \t\r\n.!?'\"`*"

#: Default cap on the smoke response: enough for a word, small enough that a
#: runaway generation cannot turn a smoke test into a bill. A row for a model
#: that always reasons before answering (kimi-k3, glm-5.3-flash) overrides it with its
#: own ``max_tokens``: those models spend the cap on a thinking block first, and
#: at 16 they return a 200 whose only block is the reasoning, with no text at
#: all — the ``EmptyResponse`` #2748 chased.
SMOKE_MAX_TOKENS: Final[int] = 16

#: Upper bound on a row's ``max_tokens``: room for a thinking model's reasoning
#: on a one-word prompt, not for a generation worth paying for.
SMOKE_MAX_TOKENS_CEILING: Final[int] = 4096

#: Keys a row must carry, and the optional ones it may.
_REQUIRED_KEYS: Final[frozenset[str]] = frozenset(
    {"name", "protocol", "base_url", "key_env", "model"},
)
_OPTIONAL_KEYS: Final[frozenset[str]] = frozenset({"max_tokens", "parked"})

#: Per-call timeout. A provider that cannot answer a one-word prompt inside a
#: minute is a failure worth seeing, not a job worth waiting on.
SMOKE_TIMEOUT: Final[float] = 60.0


@dataclass(frozen=True)
class ProviderRow:
    """One row of the provider smoke table.

    Attributes:
        name: Job name and commit-status suffix, e.g. ``anthropic-api``.
        protocol: Wire protocol, one of :data:`SUPPORTED_PROTOCOLS`.
        base_url: API base URL the call is pointed at.
        key_env: NAME of the environment variable (fed by the repository
            secret of the same name) the credential arrives in. Never a
            credential value — nothing on this row is sensitive.
        model: Model slug sent with the smoke prompt.
        max_tokens: Response cap for the call; a thinking model needs room for
            its reasoning before the answer (see :data:`SMOKE_MAX_TOKENS`).
        parked: Reason execution is suspended; absent for active rows.
    """

    name: str
    protocol: str
    base_url: str
    key_env: str
    model: str
    max_tokens: int = SMOKE_MAX_TOKENS
    parked: str | None = None

    @property
    def egress(self) -> str:
        """Return the ``host:port`` this row needs on the egress allowlist.

        The port is read from the base URL rather than assumed: a row pointing
        at ``https://gateway.example:8443`` connects to 8443, and an allowlist
        entry naming 443 would have harden-runner block the call with an opaque
        network error instead of the provider's own verdict. A port
        ``urlparse`` cannot use raises here, which is why :func:`_validate_row`
        rejects one before a row ever reaches the matrix.

        Returns:
            The base URL's host with its port, defaulting to the HTTPS port.
        """
        parsed = urlparse(self.base_url)
        return f"{parsed.hostname}:{parsed.port or 443}"

    def as_matrix_entry(self) -> dict[str, str]:
        """Return the row as a GitHub Actions matrix include entry.

        Returns:
            A mapping of matrix keys to values, egress included.
        """
        return {
            "name": self.name,
            "protocol": self.protocol,
            "base_url": self.base_url,
            "key_env": self.key_env,
            "model": self.model,
            "egress": self.egress,
        }


def _fail_table(message: str) -> None:
    """Raise a table validation error.

    Args:
        message: What is wrong with the table.

    Raises:
        ValueError: Always; the caller validates and this reports.
    """
    raise ValueError(f"{TABLE_PATH.name}: {message}")


def _parked_reason(*, entry: dict[str, Any], index: int) -> str | None:
    """Validate the optional parking reason without coercing malformed values.

    Args:
        entry: The raw row mapping.
        index: Row index for validation errors.

    Returns:
        The reason, or None when the flag is absent.
    """
    if "parked" not in entry:
        return None
    reason = entry["parked"]
    if not isinstance(reason, str) or not reason.strip() or not reason.isprintable():
        _fail_table(
            f"row {index} parked must be a non-empty, single-line printable reason",
        )
    return str(reason)


def _validate_row(*, entry: Any, index: int) -> ProviderRow:
    """Validate one raw table entry.

    Args:
        entry: The decoded JSON entry.
        index: Position in the table, used in error messages.

    Returns:
        The validated row.
    """
    if not isinstance(entry, dict):
        _fail_table(f"row {index} is not an object")
    missing = _REQUIRED_KEYS - set(entry)
    if missing:
        _fail_table(f"row {index} is missing {sorted(missing)}")
    unknown = set(entry) - _REQUIRED_KEYS - _OPTIONAL_KEYS
    if unknown:
        _fail_table(f"row {index} has unknown keys {sorted(unknown)}")
    max_tokens = entry.get("max_tokens", SMOKE_MAX_TOKENS)
    # bool is an int subclass, so ``true`` would otherwise pass as 1.
    if (
        isinstance(max_tokens, bool)
        or not isinstance(max_tokens, int)
        or not 1 <= max_tokens <= SMOKE_MAX_TOKENS_CEILING
    ):
        _fail_table(
            f"row {index} max_tokens {max_tokens!r} is not an integer in "
            f"1..{SMOKE_MAX_TOKENS_CEILING}",
        )
    row = ProviderRow(
        name=str(entry["name"]),
        protocol=str(entry["protocol"]),
        base_url=str(entry["base_url"]),
        key_env=str(entry["key_env"]),
        model=str(entry["model"]),
        max_tokens=max_tokens,
        parked=_parked_reason(entry=entry, index=index),
    )
    if not _NAME_RE.match(row.name):
        _fail_table(f"row {index} name {row.name!r} is not a valid job name")
    if row.protocol not in SUPPORTED_PROTOCOLS:
        _fail_table(
            f"row {row.name} protocol {row.protocol!r} is not one of "
            f"{sorted(SUPPORTED_PROTOCOLS)}",
        )
    parsed = urlparse(row.base_url)
    if parsed.scheme != "https" or not parsed.hostname:
        _fail_table(f"row {row.name} base_url {row.base_url!r} is not an https URL")
    # urlparse defers the port check to attribute access, so ``host:99999`` or
    # ``host:https`` parses here and only blows up where the allowlist entry is
    # built — in the workflow, not in this cheap validation step.
    try:
        port = parsed.port
    except ValueError:
        _fail_table(f"row {row.name} base_url {row.base_url!r} has an invalid port")
    else:
        if port is not None and not 1 <= port <= 65535:
            _fail_table(
                f"row {row.name} base_url {row.base_url!r} has an invalid port",
            )
    if not _ENV_NAME_RE.match(row.key_env):
        _fail_table(
            f"row {row.name} key_env {row.key_env!r} is not an env variable name",
        )
    if not row.model.strip():
        _fail_table(f"row {row.name} has an empty model")
    return row


def load_table(*, path: Path = TABLE_PATH) -> list[ProviderRow]:
    """Load and validate the provider smoke table.

    Args:
        path: Table location; defaults to the committed table.

    Returns:
        The validated rows, in table order.
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "providers" not in data:
        _fail_table("top level must be an object with a 'providers' key")
    raw_rows = data["providers"]
    if not isinstance(raw_rows, list) or not raw_rows:
        _fail_table("'providers' must be a non-empty list")
    rows = [_validate_row(entry=entry, index=i) for i, entry in enumerate(raw_rows)]
    names = [row.name for row in rows]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        _fail_table(f"duplicate row names {duplicates}")
    return rows


def build_matrix(*, rows: list[ProviderRow]) -> dict[str, list[dict[str, str]]]:
    """Build the GitHub Actions matrix from active rows of the validated table.

    Args:
        rows: The validated table rows.

    Returns:
        A matrix mapping with a single ``include`` list.
    """
    return {"include": [row.as_matrix_entry() for row in rows if row.parked is None]}


def _write_github_output(*, name: str, value: str) -> None:
    """Append a value to ``$GITHUB_OUTPUT`` when running under Actions.

    Args:
        name: Output name.
        value: Single-line output value.
    """
    output = os.environ.get("GITHUB_OUTPUT")
    if not output:
        return
    with Path(output).open("a", encoding="utf-8") as handle:
        handle.write(f"{name}={value}\n")


def _write_summary(text: str) -> None:
    """Append a block to the job summary when running under Actions.

    Args:
        text: Markdown to append.
    """
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary:
        return
    with Path(summary).open("a", encoding="utf-8") as handle:
        handle.write(f"{text}\n")


def _report_parked(*, rows: list[ProviderRow]) -> None:
    """Announce suspended coverage on every CLI run without a provider verdict.

    Args:
        rows: All validated rows, including parked ones.
    """
    for row in rows:
        if row.parked is None:
            continue
        notice = f"{row.name}: parked — {row.parked}; no call, no commit status"
        # Keep --emit-matrix stdout valid JSON for non-Actions consumers too.
        print(f"::notice title=Provider smoke parked::{notice}", file=sys.stderr)
        _write_summary(f"### `{row.name}` parked\n\n{notice}\n")


def row_for(*, name: str, rows: list[ProviderRow]) -> ProviderRow:
    """Return the row with the given name.

    Args:
        name: Row name from the table.
        rows: The validated table rows.

    Returns:
        The matching row.

    Raises:
        SystemExit: When no row carries that name.
    """
    for row in rows:
        if row.name == name:
            return row
    known = ", ".join(sorted(candidate.name for candidate in rows))
    print(f"::error::unknown provider row {name!r}; table has: {known}")
    raise SystemExit(2)


async def _complete(*, row: ProviderRow, credential_env: str) -> str:
    """Send the smoke prompt through lintro's own provider code path.

    Args:
        row: The provider row under test.
        credential_env: Environment variable holding the credential.

    Returns:
        The provider's response content.
    """
    from lintro.ai.config import AIConfig
    from lintro.ai.enums import AITransport
    from lintro.ai.provider_enum import AIProvider
    from lintro.ai.providers import get_provider

    config = AIConfig(
        enabled=True,
        provider=AIProvider(row.protocol),
        transport=AITransport.API,
        model=row.model,
        api_key_env=credential_env,
        api_base_url=row.base_url,
        max_tokens=row.max_tokens,
        transcript_logging=False,
    )
    provider = get_provider(config)
    try:
        response = await provider.complete(
            SMOKE_PROMPT,
            max_tokens=row.max_tokens,
            timeout=SMOKE_TIMEOUT,
        )
    finally:
        await provider.aclose()
    return response.content


def _safe_detail(text: str, *, env_name: str) -> str:
    """Return provider error text with no credential left in it.

    Check the original text first. Replacing just part of a masked key can
    hide the mask while leaving its tail visible. Drop the whole detail on
    a match, then scrub other accounts' key-shaped literals in surviving text.

    Args:
        text: The provider's error text.
        env_name: Name of the environment variable holding the credential.

    Returns:
        Text that is safe to print, summarise and write to a file.
    """
    from lintro.ai.secrets import redact_secrets

    if _credential_appears_in(text, env_name=env_name):
        return (
            "RedactedProviderError: the error may contain a full or masked "
            "credential. The detail was withheld. See the job log for the "
            "provider's HTTP status."
        )
    return redact_secrets(text)


def _credential_appears_in(text: str, *, env_name: str) -> bool:
    """Return whether the live credential occurs in the given text.

    The credential is read here and compared, never returned, stored or
    interpolated: the only thing that leaves this function is a boolean.

    Args:
        text: The text to inspect.
        env_name: Name of the environment variable holding the credential.

    Returns:
        True for a full credential or a masked prefix or suffix.
    """
    value = os.environ.get(env_name, "").strip()
    if not value:
        return False
    if value in text:
        return True
    if "***" not in text:
        return False
    # Providers may separate the last four characters from the mask with
    # punctuation or whitespace. Check shorter fragments next to a mask only.
    if value[-4:] in text:
        return True
    # Prefer losing a diagnostic to printing even one matching character.
    normalized = re.sub(r"(?<=\*)(?:…|\.{3}|\\+u2026)", "", text)
    return any(
        f"***{value[-size:]}" in normalized or f"{value[:size]}***" in normalized
        for size in range(1, len(value) + 1)
    )


def _http_capture() -> ModuleType:
    """Load the sibling ``http_capture`` module.

    The script runs as a file, not as part of a package, and the tests load it
    by path, so the sibling is loaded the same way rather than through
    ``sys.path``.

    Returns:
        The loaded ``http_capture`` module.

    Raises:
        RuntimeError: When the module cannot be loaded.
    """
    name = "ai_provider_smoke_http_capture"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name,
        Path(__file__).with_name("http_capture.py"),
    )
    if spec is None or spec.loader is None:
        msg = "unable to load http_capture.py next to run_smoke.py"
        raise RuntimeError(msg)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _normalized_answer(text: str) -> str:
    """Return the response reduced to what the expected answer is compared on.

    Providers wrap a one-word answer differently: trailing punctuation, a
    quoted word, a capital. None of that is drift worth reddening main for, so
    the comparison is case-folded and stripped of surrounding punctuation.

    Args:
        text: The provider's response content, already stripped.

    Returns:
        The comparable form of the answer.
    """
    return text.casefold().strip(_ANSWER_TRIM)


def _skip_missing_credential(*, row: ProviderRow) -> int:
    """Report an active row's missing credential without a provider verdict.

    Args:
        row: The active row without a credential.

    Returns:
        Zero, with a skipped outcome that the workflow publishes as pending.
    """
    # A missing credential is not a pass and not a failure of the provider.
    # The workflow publishes pending so no uncalled row gets a green tick.
    notice = (
        f"{row.name}: no credential in {row.key_env} — "
        "smoke skipped, no call was made"
    )
    print(f"::notice title=Provider smoke skipped::{notice}")
    _write_summary(f"### `{row.name}` skipped\n\n{notice}\n")
    _write_github_output(name="outcome", value="skipped")
    return 0


def run_smoke(*, row: ProviderRow, credential_env: str, error_file: Path | None) -> int:
    """Run the smoke for one row and report it the way CI reads it.

    Args:
        row: The provider row under test.
        credential_env: Environment variable holding the credential.
        error_file: Where to write the failure text for the issue filer.

    Returns:
        The process exit code.
    """
    if row.parked is not None:
        # main reports parking reasons after validating the entire table.
        # Refuse direct selection before inspecting credentials or importing
        # providers; the status publisher treats this as no verdict (#2837).
        _write_github_output(name="outcome", value="parked")
        return 2

    if not os.environ.get(credential_env, "").strip():
        return _skip_missing_credential(row=row)

    http_capture = _http_capture()
    content = ""
    detail: str | None = None
    started = time.monotonic()
    with http_capture.capture_http() as capture:
        try:
            content = asyncio.run(_complete(row=row, credential_env=credential_env))
        except Exception as exc:  # every failure is news here, none is fatal
            detail = _safe_detail(
                f"{type(exc).__name__}: {exc}",
                env_name=credential_env,
            )
    latency = time.monotonic() - started
    exchange = None
    try:
        exchange = capture.last()
        diagnostic = http_capture.describe_exchange(
            exchange,
            redact=lambda text: _safe_detail(text, env_name=credential_env),
            protocol=row.protocol,
        )
    except Exception as exc:  # the diagnostic must never cost the verdict
        # Class name only: the message could quote the response, and with it
        # the credential. The provider's own error, kept in ``detail``, is
        # what the outcome files must carry.
        diagnostic = f"diagnostic unavailable: {type(exc).__name__}"
    if detail is not None:
        # The SDK's exception quotes the status and body at best; the
        # headers (retry-after, rate-limit counters) that tell a quota
        # refusal from an outage are only in the exchange itself. With no
        # exchange at all (DNS, connect, a timeout before any response) the
        # diagnostic says so, which is itself the finding.
        detail = f"{detail}\n{diagnostic}"
    if detail is None:
        answer = content.strip()
        if not answer:
            # An empty envelope is a failure of the provider, not a pass: the
            # whole point of a prompt with a checkable answer. What came back
            # is described in full, so an empty 200, a reasoning-only answer
            # cut off by the token cap, and a quota page read differently.
            detail = (
                "EmptyResponse: provider returned an empty response body\n"
                f"{diagnostic}"
            )
        elif _normalized_answer(answer) != "pong":
            # A gateway that answers at all but answers something else — an
            # error envelope rendered as prose, a refusal, a model that
            # ignored the prompt — is a failure too. The prompt was chosen so
            # the answer is checkable; checking only that it is non-empty
            # would throw that away.
            #
            # The answer is quoted into the log, the summary, the error file
            # and the tracker issue, so it goes through the same redaction as
            # a provider error: a 401 body echoed back as content would
            # otherwise carry the live credential into all four.
            safe_answer = _safe_detail(answer, env_name=credential_env)
            detail = (
                "UnexpectedResponse: expected 'pong', got "
                f"{safe_answer[:_ANSWER_EXCERPT]!r}"
            )

    if detail is not None:
        # A workflow command ends at the first newline: the headline becomes
        # the annotation and any diagnostic lines follow as plain log lines.
        headline, _, diagnostic = detail.partition("\n")
        print(f"::error title={row.name} smoke failed::{headline}")
        if diagnostic:
            print(diagnostic)
        _write_summary(
            f"### `{row.name}` failed\n\n"
            f"- **Model:** `{row.model}`\n"
            f"- **Base URL:** `{row.base_url}`\n\n"
            f"```text\n{detail}\n```\n",
        )
        if error_file is not None:
            error_file.write_text(
                f"### `{row.name}`\n\n"
                f"- **Model:** `{row.model}`\n"
                f"- **Base URL:** `{row.base_url}`\n\n"
                f"```text\n{detail}\n```\n",
                encoding="utf-8",
            )
        _write_github_output(name="outcome", value="failure")
        return 1

    from lintro.ai.cost import estimate_cost

    echoed, input_tokens, output_tokens = http_capture.usage_of(exchange)
    # The model name is the gateway's text, printed and summarised like an
    # error: redact it, and keep it only if it still looks like a model id.
    echoed = _safe_detail(echoed, env_name=credential_env)
    if not _MODEL_ID_RE.fullmatch(echoed):
        echoed = "?"
    cost = estimate_cost(echoed, input_tokens, output_tokens)
    result = (
        f"model {echoed}, {latency:.1f} s, "
        f"{input_tokens} in / {output_tokens} out tokens, ~${cost:.6f}"
    )
    _write_summary(
        f"### `{row.name}` ok\n\n"
        f"Responded with {len(content)} characters ({result}).\n",
    )
    _write_github_output(name="outcome", value="success")
    print(f"{row.name}: ok ({len(content)} characters; {result})")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser.

    Returns:
        The configured parser.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--emit-matrix",
        action="store_true",
        help="print the Actions matrix built from the provider table",
    )
    parser.add_argument(
        "--provider",
        default=None,
        help="name of the table row to smoke",
    )
    parser.add_argument(
        "--credential-env",
        default="LINTRO_SMOKE_CREDENTIAL",
        help="environment variable holding the credential",
    )
    parser.add_argument(
        "--error-file",
        default=None,
        help="file to write the failure text to, for the issue filer",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the script.

    Args:
        argv: Command-line arguments, defaulting to ``sys.argv[1:]``.

    Returns:
        The process exit code.
    """
    args = _build_parser().parse_args(argv)
    rows = load_table()
    _report_parked(rows=rows)

    if args.emit_matrix:
        matrix_data = build_matrix(rows=rows)
        matrix = json.dumps(matrix_data, separators=(",", ":"))
        _write_github_output(name="matrix", value=matrix)
        _write_github_output(
            name="has_active",
            value="true" if matrix_data["include"] else "false",
        )
        print(matrix)
        return 0

    if not args.provider:
        print("::error::either --emit-matrix or --provider is required")
        return 2

    return run_smoke(
        row=row_for(name=args.provider, rows=rows),
        credential_env=args.credential_env,
        error_file=Path(args.error_file) if args.error_file else None,
    )


if __name__ == "__main__":
    sys.exit(main())

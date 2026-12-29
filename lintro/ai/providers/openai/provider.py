"""OpenAI AI provider implementation.

Uses the OpenAI Python SDK for ``transport: api`` and ``codex exec`` for
``transport: cli``.

Imported on demand by
:meth:`lintro.ai.providers.openai.plugin.OpenAIPlugin.build`; importing
:mod:`lintro.ai.providers.openai` alone does not pull the vendor SDK.
"""

from __future__ import annotations

import contextlib
import copy
import json
import os
import tempfile
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from loguru import logger

from lintro.ai.cli_bounds import (
    project_config_isolated,
    project_workspace_masked,
)
from lintro.ai.cost import estimate_cost
from lintro.ai.enums import AITransport
from lintro.ai.exceptions import (
    AIAuthenticationError,
    AINotAvailableError,
    AIProviderError,
    AIProviderTimeoutError,
    AIRateLimitError,
)
from lintro.ai.json_response import CliSchemaRequest
from lintro.ai.provider_enum import AIProvider
from lintro.ai.providers._api_common import (
    ApiStreamingProvider,
    finish_api_completion,
)
from lintro.ai.providers._cli_envelope import (
    CliEnvelopeError,
    decode_envelope_or_prose,
    decode_jsonl_events,
    decode_usage,
    truncated_tail_error,
)
from lintro.ai.providers.base import (
    AIResponse,
    AsyncAIStreamResult,
    ProviderCapabilities,
)
from lintro.ai.providers.cli_contracts import cli_contract_for
from lintro.ai.providers.cli_transport import CliTransport, OptionalArg
from lintro.ai.providers.constants import (
    DEFAULT_MAX_TOKENS,
    DEFAULT_PER_CALL_MAX_TOKENS,
    DEFAULT_TIMEOUT,
)
from lintro.ai.providers.openai.codex_auth import uses_subscription_session
from lintro.ai.providers.openai.metadata import OPENAI_CLI_BINARY, OPENAI_METADATA
from lintro.ai.providers.project_isolation import require_isolation_flags
from lintro.ai.rate_limit import retry_after_from_exception
from lintro.ai.raw_response import CLI_ENVELOPE_STAGE, describe_raw_response
from lintro.ai.transcript import TranscriptDirection, log_transcript_event

_has_openai = False
try:
    import openai

    _has_openai = True
except ImportError:
    pass

DEFAULT_MODEL = OPENAI_METADATA.default_model

#: Attributed to a response whose model lintro deliberately did not choose
#: (#2537). Not a slug: under a subscription session codex picks from its own
#: plan catalogue and reports no model back in its JSONL, so naming a real model
#: here would be a guess presented as fact — and the run is unpriceable anyway.
CODEX_SESSION_DEFAULT_MODEL = "codex-session-default"
DEFAULT_API_KEY_ENV = OPENAI_METADATA.default_api_key_env
_CODEX_BIN = OPENAI_CLI_BINARY

#: Arguments that keep ``codex exec`` from loading project configuration from
#: its working directory (#2925). ``project_doc_max_bytes=0`` stops the
#: ``AGENTS.md`` read, and is always sent on an untrusted cwd.
_PROJECT_ISOLATION_ARGS = ("-c", "project_doc_max_bytes=0")

#: Added only when the head could not be masked (#3759). codex loads the
#: project ``.codex/config.toml`` (MCP servers, hooks, instructions) when the
#: project is trusted, and resolves a linked worktree's trust to the main
#: clone's; ``--ignore-user-config`` is the only switch that stops it, at the
#: cost of the user's own ``config.toml`` (``model_provider``, profiles). A
#: masked head has no ``.codex/`` and no ``.agents/skills`` on disk
#: (:mod:`lintro.ai.review.pr_head_mask`), so those calls keep the user's
#: config. Verified against codex 0.159.2 (the pinned image) and 0.177.4 in a
#: worktree of a trusted clone with a planted head: on the full head without
#: the flag the head's ``developer_instructions`` and both planted skills
#: reached the model and its MCP server started; with the flag the skills
#: still did; on the masked head without the flag none of them did.
_UNMASKED_ISOLATION_ARGS = ("--ignore-user-config",)


def _find_codex() -> str | None:
    """Return the full path to the ``codex`` binary, or None."""
    return CliTransport.find_binary(_CODEX_BIN)


def _make_nullable(child: dict[str, Any]) -> None:
    """Add a ``null`` variant to a property schema in place.

    Handles plain ``type`` strings, ``type`` lists, and ``anyOf``/``oneOf``
    unions. Schemas with none of those are left untouched.

    Args:
        child: The property schema to make nullable.
    """
    child_type = child.get("type")
    if isinstance(child_type, str):
        child["type"] = [child_type, "null"]
        return
    if isinstance(child_type, list):
        if "null" not in child_type:
            child["type"] = [*child_type, "null"]
        return
    for combinator in ("anyOf", "oneOf"):
        variants = child.get(combinator)
        if not isinstance(variants, list):
            continue
        if not any(isinstance(v, dict) and v.get("type") == "null" for v in variants):
            variants.append({"type": "null"})
        return


def _strict_walk(node: Any) -> None:
    """Recursively apply OpenAI strict-mode rules to *node* in place.

    Args:
        node: A JSON schema fragment.
    """
    if isinstance(node, list):
        for item in node:
            _strict_walk(item)
        return
    if not isinstance(node, dict):
        return
    properties = node.get("properties")
    if isinstance(properties, dict) and properties:
        required = node.get("required")
        required_keys = set(required) if isinstance(required, list) else set()
        for key, child in properties.items():
            if key not in required_keys and isinstance(child, dict):
                _make_nullable(child)
        node["required"] = list(properties)
    for value in node.values():
        _strict_walk(value)


def _openai_strict_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Normalize *schema* for OpenAI strict structured outputs.

    OpenAI's strict mode requires every object's ``required`` list to include
    all of its ``properties`` keys; optionality is expressed by making the
    property's type nullable instead (``{"type": ["string", "null"]}``). The
    review schema uses plain JSON-Schema style — optional keys are simply
    omitted from ``required`` — which the Responses API rejects with
    ``invalid_json_schema`` (e.g. "Missing 'finding_ref'"). This returns a
    deep-copied, normalized variant: every property becomes required, and
    formerly-optional properties gain a nullable type.

    Args:
        schema: The JSON schema to normalize.

    Returns:
        A strict-mode-compliant deep copy of *schema*.
    """
    normalized = copy.deepcopy(schema)
    _strict_walk(normalized)
    return normalized


class _CodexCliTransport(CliTransport):
    """OpenAI Codex ``codex exec`` subprocess transport."""

    def __init__(
        self,
        *,
        binary_path: str,
        model: str,
    ) -> None:
        super().__init__(
            binary_path=binary_path,
            binary_name=cli_contract_for(AIProvider.OPENAI).display_name,
            install_hint="Install Codex CLI: https://developers.openai.com/codex/cli",
            api_key_env="CODEX_API_KEY",
            contract=cli_contract_for(AIProvider.OPENAI),
            provider_name=AIProvider.OPENAI.value,
        )
        self._model = model

    def parse_stdout(self, stdout: str, *, model: str) -> AIResponse:
        """Parse JSONL stdout and extract the final agent message.

        The model is passed in rather than read from the transport because it
        is resolved per call: codex reports no model of its own in its JSONL
        (only thread/turn/item events), and under a subscription session lintro
        may have deferred the choice to the binary entirely (#2537).

        Args:
            stdout: Raw stdout from the CLI.
            model: Model name to attribute the response and its cost to.

        Returns:
            AIResponse: The parsed response.

        Raises:
            AIProviderError: When codex reports an error event.
            CliEnvelopeError: When the stream is cut mid-event, or the output
                is neither JSONL nor a recoverable prose envelope (#2513).
        """
        final_text = ""
        input_tokens = 0
        output_tokens = 0

        stream = decode_jsonl_events(stdout, provider="Codex")
        for event in stream.events:
            event_type = event.get("type", "")
            if event_type == "item.completed":
                item = event.get("item")
                if isinstance(item, Mapping) and item.get("type") == "agent_message":
                    text = item.get("text")
                    if isinstance(text, str):
                        final_text = text
            elif event_type == "turn.completed":
                # A later block may carry only one counter; the other keeps
                # what an earlier block reported.
                input_tokens, output_tokens = decode_usage(
                    event.get("usage"),
                    provider="Codex",
                    defaults=(input_tokens, output_tokens),
                )
                structured = event.get("structured_output")
                if structured is not None:
                    final_text = json.dumps(structured)
            elif event_type == "error":
                raise AIProviderError(
                    f"Codex CLI reported error: "
                    f"{event.get('message', json.dumps(event))}",
                )

        if not final_text:
            # A stream that carried events but no answer, and ends in a
            # JSON-looking line that did not decode, was cut mid-event.
            tail = stream.unparsed_tail
            if stream.events and tail is not None:
                cut = truncated_tail_error(provider="Codex", tail=tail)
                if cut is not None:
                    evidence = describe_raw_response(
                        provider="Codex",
                        stage=CLI_ENVELOPE_STAGE,
                        raw=stdout,
                    )
                    raise CliEnvelopeError(
                        f"{cut}\n{evidence}",
                        kind=cut.kind,
                        fragment=cut.fragment,
                    ) from cut
            # Fallback: single JSON object envelope, or a prose answer.
            decoded = decode_envelope_or_prose(stdout, provider="Codex")
            if isinstance(decoded, str):
                # Return the prose untouched: substitute_parsed_json would swap
                # in any balanced JSON span it finds inside the answer, which
                # on a prose answer means silently dropping the surrounding
                # findings. The review layer extracts embedded JSON itself.
                return AIResponse(
                    content=decoded,
                    model=model,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cost_estimate=estimate_cost(
                        model,
                        input_tokens,
                        output_tokens,
                    ),
                    provider=AIProvider.OPENAI,
                )
            if decoded.is_error:
                cause = decoded.result or describe_raw_response(
                    provider="Codex",
                    stage=CLI_ENVELOPE_STAGE,
                    raw=stdout,
                )
                raise AIProviderError(f"Codex CLI reported error: {cause}")
            final_text = decoded.result or _output_alias(decoded.raw)
            input_tokens = decoded.input_tokens
            output_tokens = decoded.output_tokens

        normalized, fragment = self.parsed_content(final_text)
        cost = estimate_cost(model, input_tokens, output_tokens)
        return AIResponse(
            content=normalized,
            json_from_prose=fragment,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_estimate=cost,
            provider=AIProvider.OPENAI,
        )


def _output_alias(data: Mapping[str, Any]) -> str:
    """Return the ``output`` field some codex envelopes carry instead of ``result``.

    Args:
        data: The decoded single-object envelope.

    Returns:
        The text, an object or array serialised as JSON, or the empty string.
    """
    output = data.get("output")
    if isinstance(output, str):
        return output
    if isinstance(output, (Mapping, list)):
        return json.dumps(output)
    return ""


class OpenAIProvider(ApiStreamingProvider):
    """OpenAI GPT provider."""

    @staticmethod
    @contextmanager
    def _map_errors() -> Iterator[None]:
        """Map OpenAI SDK exceptions to AI exceptions.

        Safe to call only when the ``openai`` SDK is installed —
        the base class ``__init__`` raises ``AINotAvailableError``
        before any method can be called if the SDK is missing.
        """
        try:
            yield
        except openai.AuthenticationError as e:
            raise AIAuthenticationError(
                f"OpenAI authentication failed: {e}",
            ) from e
        except openai.RateLimitError as e:
            # Carry the server's own Retry-After so with_retry waits the
            # advertised window instead of guessing a backoff (#2506).
            raise AIRateLimitError(
                f"OpenAI rate limit exceeded: {e}",
                retry_after=retry_after_from_exception(e),
            ) from e
        except openai.APITimeoutError as e:
            logger.debug(f"OpenAI API error: {e}")
            raise AIProviderTimeoutError(f"OpenAI API error: {e}") from e
        except openai.OpenAIError as e:
            logger.debug(f"OpenAI API error: {e}")
            raise AIProviderError(
                f"OpenAI API error: {e}",
            ) from e

    def __init__(
        self,
        *,
        model: str | None = None,
        api_key_env: str | None = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        base_url: str | None = None,
        transport: AITransport = AITransport.API,
    ) -> None:
        """Initialize the OpenAI provider.

        Args:
            model: Model identifier. Defaults to gpt-4o.
            api_key_env: Environment variable for API key.
                Defaults to OPENAI_API_KEY.
            max_tokens: Default max tokens for completions.
            base_url: Custom API base URL for OpenAI-compatible
                endpoints (Ollama, vLLM, Azure OpenAI, etc.).
            transport: ``api`` for SDK or ``cli`` for ``codex exec``.

        Raises:
            AINotAvailableError: When CLI transport is selected but the
                ``codex`` binary is not on PATH.
        """
        self._transport = transport
        self._cli: _CodexCliTransport | None = None

        if transport == AITransport.CLI:
            codex_path = _find_codex()
            if not codex_path:
                raise AINotAvailableError(
                    "OpenAI CLI transport requires the 'codex' binary. "
                    "Install Codex CLI: https://developers.openai.com/codex/cli",
                )
            super().__init__(
                provider_name=AIProvider.OPENAI,
                has_sdk=True,
                sdk_package="codex CLI",
                default_model=DEFAULT_MODEL,
                default_api_key_env=DEFAULT_API_KEY_ENV,
                model=model,
                api_key_env=api_key_env,
                max_tokens=max_tokens,
                base_url=base_url,
                transport=transport,
            )
            self._cli = _CodexCliTransport(
                binary_path=codex_path,
                model=self._model,
            )
            # The base class folds an unset model into the API-catalogue
            # default, which is exactly the distinction the CLI needs to keep:
            # under a subscription session an unset model must defer to codex,
            # while an explicit one is always honoured (#2537).
            self._configured_model = model
            return

        super().__init__(
            provider_name=AIProvider.OPENAI,
            has_sdk=_has_openai,
            sdk_package="openai",
            default_model=DEFAULT_MODEL,
            default_api_key_env=DEFAULT_API_KEY_ENV,
            model=model,
            api_key_env=api_key_env,
            max_tokens=max_tokens,
            base_url=base_url,
            transport=transport,
            sdk_extra=OPENAI_METADATA.sdk_extra,
        )

    def _create_client(self, *, api_key: str) -> Any:
        """Create the OpenAI SDK client.

        Args:
            api_key: The resolved API key.

        Returns:
            openai.AsyncOpenAI: The async API client.
        """
        kwargs: dict[str, Any] = {"api_key": api_key}
        if self._base_url:
            kwargs["base_url"] = self._base_url
        return openai.AsyncOpenAI(**kwargs)

    def is_available(self) -> bool:
        """Return True when the configured transport is usable."""
        if self._transport == AITransport.CLI:
            return _find_codex() is not None
        return super().is_available()

    def _cli_transport(self) -> _CodexCliTransport | None:
        """Return the ``codex`` CLI transport, when one was constructed.

        Returns:
            The CLI transport, or ``None`` under API transport.
        """
        return self._cli

    @property
    def capabilities(self) -> ProviderCapabilities:
        """Declare OpenAI capabilities for the configured transport.

        Returns:
            CLI transport accepts a native output schema but exposes no
            resumable session to lintro; API transport streams natively.
        """
        if self._transport == AITransport.CLI:
            return ProviderCapabilities(
                supports_sessions=False,
                supports_structured_output=True,
                supports_streaming=False,
            )
        return ProviderCapabilities(
            supports_sessions=False,
            supports_structured_output=False,
            supports_streaming=True,
        )

    async def aclose(self) -> None:
        """Close the OpenAI SDK client and any superseded loop-stale clients.

        Idempotent. CLI transport holds no poolable HTTP client; this still
        clears any API-transport client created earlier on this instance.
        """
        await super().aclose()

    def _resolve_cli_model(self, model: str | None) -> str | None:
        """Return the model to send to ``codex``, or None to let it choose.

        An explicit model always wins — per call first, then the configured
        ``ai.model``. With neither, the credential decides: an API key reaches
        the API catalogue and keeps the historical default, while a ChatGPT-plan
        session reaches only that plan's models and would fail outright on an
        API-catalogue name, so the choice is deferred to codex unless the
        provider's metadata names a subscription default (#2537).

        Args:
            model: Per-call model override, if any.

        Returns:
            The model to pass as ``--model``, or None to omit the flag.
        """
        explicit = model or self._configured_model
        if explicit:
            return explicit
        if uses_subscription_session():
            return OPENAI_METADATA.cli_default_model
        return DEFAULT_MODEL

    async def _complete_cli(
        self,
        prompt: str,
        *,
        timeout: float,
        repo_root: str | None,
        model: str | None = None,
        cli_schema: CliSchemaRequest | None = None,
    ) -> AIResponse:
        if self._cli is None:
            raise AINotAvailableError("Codex CLI transport is not initialized")

        effective_model = self._resolve_cli_model(model)
        isolation_args: tuple[str, ...] = ()
        if project_config_isolated():
            isolation_args = _PROJECT_ISOLATION_ARGS
            if not project_workspace_masked():
                isolation_args += _UNMASKED_ISOLATION_ARGS
                await require_isolation_flags(
                    cli=self._cli,
                    flags=_UNMASKED_ISOLATION_ARGS,
                    cli_name="Codex CLI",
                )
        cmd = [
            self._cli._binary_path,
            "exec",
            "--json",
            "--sandbox",
            "read-only",
            *isolation_args,
        ]
        if effective_model is not None:
            cmd += ["--model", effective_model]
        candidates: list[OptionalArg] = []
        schema_path: str | None = None
        schema_fd = -1
        if cli_schema is not None:
            # codex's --output-schema expects a file PATH, not inline JSON:
            # passing the schema itself as the value makes codex try to open a
            # file named after the whole schema text and abort with
            # "Filename too long" (os error 36) before any request is sent.
            schema_fd, schema_path = tempfile.mkstemp(
                suffix=".json",
                prefix="lintro-review-schema-",
            )
        try:
            if cli_schema is not None and schema_path is not None:
                # Both are set together above; the second check narrows the
                # type for mypy and keeps the tempfile write inside the try.
                with os.fdopen(schema_fd, "w", encoding="utf-8") as schema_file:
                    json.dump(_openai_strict_schema(cli_schema.schema), schema_file)
                candidates.append(
                    OptionalArg(
                        flag="--output-schema",
                        values=(schema_path,),
                    ),
                )
            optional_args = await self._cli.apply_optional_args(cmd, candidates)
            # Prompt rides on stdin (#1967): a trailing positional would be a
            # single argv element and hits Linux MAX_ARG_STRLEN (128 KiB) on large
            # review diffs. The ``-`` sentinel forces stdin-as-prompt.
            cmd.append("-")

            logger.debug(
                f"Codex CLI request: model="
                f"{effective_model or CODEX_SESSION_DEFAULT_MODEL}, "
                f"prompt_len={len(prompt)}",
            )

            result = await self._cli.run_guarded(
                cmd,
                optional_args=optional_args,
                input_text=prompt,
                timeout=timeout,
                cwd=repo_root or os.getcwd(),
            )
            self._cli.check_exit_code(
                result,
                auth_patterns=("authentication", "login", "not authenticated"),
                auth_hint="Run 'codex login' or set CODEX_API_KEY.",
            )
            return self._cli.parse_stdout(
                result.stdout,
                model=effective_model or CODEX_SESSION_DEFAULT_MODEL,
            )
        finally:
            if schema_path is not None:
                with contextlib.suppress(OSError):
                    os.unlink(schema_path)

    async def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        max_tokens: int = DEFAULT_PER_CALL_MAX_TOKENS,
        timeout: float = DEFAULT_TIMEOUT,
        repo_root: str | None = None,
        use_one_shot: bool = False,
        model: str | None = None,
        cli_schema: CliSchemaRequest | None = None,
    ) -> AIResponse:
        """Generate a completion using GPT (API or Codex CLI).

        Args:
            prompt: The user prompt.
            system: Optional system prompt.
            max_tokens: Maximum tokens to generate (API only).
            timeout: Request timeout in seconds.
            repo_root: Working directory for CLI transport (git repo).
            use_one_shot: Unused for Codex; accepted for API parity.
            model: Optional per-call model override.
            cli_schema: Optional native CLI JSON schema request.

        Returns:
            AIResponse: The model's response with usage metadata.
        """
        if self._transport == AITransport.CLI:
            del max_tokens, use_one_shot
            combined = prompt
            if system:
                combined = f"{system}\n\n---\n\n{prompt}"
            return await self._complete_cli(
                combined,
                timeout=timeout,
                repo_root=repo_root,
                model=model,
                cli_schema=cli_schema,
            )

        del repo_root, use_one_shot, cli_schema
        client = self._get_client()
        effective_model = model or self._model
        # Per-call cap: the lower of the caller's request and the
        # provider-level cap set at init time.
        effective_max = min(max_tokens, self._max_tokens)

        with self._map_errors():
            messages: list[dict[str, str]] = []
            if system:
                messages.append({"role": "system", "content": system})
            messages.append({"role": "user", "content": prompt})

            log_transcript_event(
                provider=AIProvider.OPENAI.value,
                transport=AITransport.API.value,
                direction=TranscriptDirection.REQUEST,
                payload={
                    "model": effective_model,
                    "max_tokens": effective_max,
                    "messages": messages,
                    "timeout": timeout,
                },
            )

            response = await client.chat.completions.create(
                model=effective_model,
                messages=messages,
                max_tokens=effective_max,
                timeout=timeout,
            )

            content = response.choices[0].message.content or ""

            input_tokens = 0
            output_tokens = 0
            if response.usage:
                input_tokens = response.usage.prompt_tokens
                output_tokens = response.usage.completion_tokens

            cost = estimate_cost(effective_model, input_tokens, output_tokens)

            served = getattr(response, "model", None)
            return finish_api_completion(
                provider=AIProvider.OPENAI,
                model=effective_model,
                content=content,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cost=cost,
                served_model=served if isinstance(served, str) else None,
            )

    async def _stream_api(
        self,
        prompt: str,
        *,
        system: str | None,
        max_tokens: int,
        timeout: float,
        model: str | None,
    ) -> AsyncAIStreamResult:
        """Stream a completion from the OpenAI API token-by-token.

        Args:
            prompt: The user prompt.
            system: Optional system prompt.
            max_tokens: Maximum tokens to generate.
            timeout: Request timeout in seconds.
            model: Optional per-call model override.

        Returns:
            An AsyncAIStreamResult wrapping the token stream.
        """
        client = self._get_client()
        effective_max = min(max_tokens, self._max_tokens)
        effective_model = model or self._model

        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        logger.debug(
            f"OpenAI stream request: model={effective_model}, "
            f"max_tokens={effective_max}",
        )

        log_transcript_event(
            provider=AIProvider.OPENAI.value,
            transport=AITransport.API.value,
            direction=TranscriptDirection.REQUEST,
            payload={
                "model": effective_model,
                "max_tokens": effective_max,
                "messages": messages,
                "timeout": timeout,
                "stream": True,
            },
        )

        final_response: list[AIResponse] = []
        accumulated_text: list[str] = []

        async def _generate() -> AsyncIterator[str]:
            """Yield tokens from the OpenAI stream and capture usage.

            Yields:
                str: Content deltas in arrival order.
            """
            with self._map_errors():
                stream = await client.chat.completions.create(
                    model=effective_model,
                    messages=messages,
                    max_tokens=effective_max,
                    timeout=timeout,
                    stream=True,
                    stream_options={"include_usage": True},
                )

                input_tokens = 0
                output_tokens = 0

                async for chunk in stream:
                    if chunk.choices and chunk.choices[0].delta.content:
                        text = chunk.choices[0].delta.content
                        accumulated_text.append(text)
                        yield text
                    if chunk.usage:
                        input_tokens = chunk.usage.prompt_tokens
                        output_tokens = chunk.usage.completion_tokens

                cost = estimate_cost(effective_model, input_tokens, output_tokens)
                log_transcript_event(
                    provider=AIProvider.OPENAI.value,
                    transport=AITransport.API.value,
                    direction=TranscriptDirection.RESPONSE,
                    payload={
                        "model": effective_model,
                        "stream": True,
                        "content": "".join(accumulated_text),
                        "input_tokens": input_tokens,
                        "output_tokens": output_tokens,
                        "cost_estimate": cost,
                    },
                )
                final_response.append(
                    AIResponse(
                        content="".join(accumulated_text),
                        model=effective_model,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        cost_estimate=cost,
                        provider=AIProvider.OPENAI,
                    ),
                )

        def _on_done() -> AIResponse:
            if not final_response:
                raise AIProviderError(
                    "OpenAI stream was not fully consumed",
                )
            return final_response[0]

        return AsyncAIStreamResult(
            _chunks=_generate(),
            _on_done=_on_done,
        )

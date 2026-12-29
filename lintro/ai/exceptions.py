"""AI-specific exception hierarchy for Lintro.

All exceptions inherit from LintroError to maintain a consistent
exception hierarchy across the project.
"""

from __future__ import annotations

from lintro.exceptions.errors import LintroError


class AIError(LintroError):
    """Base exception for all AI-related errors."""


class AIConfigOverrideError(AIError):
    """An env-var or CLI-flag AI config override failed validation.

    Raised at config resolution so a typo'd provider or transport never
    silently falls through to the committed default. The message names the
    variable or flag and the accepted values.
    """


class AIRetiredModelError(AIError):
    """A model the selected provider has retired was about to be used.

    Raised before any request by the provider factory and by the fallback
    chain, the backstops behind config validation for a config or chain that
    was built without it (#2277). The message names the retirement date and
    the vendor's listed replacement. A configuration error, not a provider
    failure, so the fallback chain never treats it as a reason to try the next
    model.
    """


class AIProviderRequiredError(AIError):
    """AI is enabled but no provider was named.

    Raised by :func:`~lintro.ai.providers.get_provider` when ``ai.provider``
    is unset. The message names the three set paths (config, env, flag)
    and the accepted providers. This is a configuration error, not a
    malformed model response.
    """


class AICostBudgetExceededError(AIError):
    """The configured AI cost budget (``ai.max_cost_usd``) was reached.

    Raised by :class:`~lintro.ai.budget.CostBudget` when cumulative spend meets
    or exceeds the ceiling. This is an *expected* graceful stop, not a provider
    failure: the review orchestrator catches it to finalize a partial review of
    the chunks completed so far rather than surfacing it as an error.
    """


class AINotAvailableError(AIError):
    """The selected AI provider cannot serve a call in this environment.

    Raised when AI features are requested but the provider cannot run: its
    SDK package is not installed, its CLI is missing from ``PATH`` or below
    the declared version floor, or lintro refuses to launch it, as for an
    agent CLI on a ``.cmd``/``.bat`` shim whose arguments ``cmd.exe`` would
    interpret (#3494). The message says what to install or change. Every
    call to the same provider would fail the same way, so it is never
    retried. Fix generation and the lint summary let it propagate to the
    orchestrator rather than swallowing it per issue. Stages that run after
    fixes are on disk (refinement and the post-fix summary) stay
    best-effort: they log it and keep the applied fixes.
    """


class AIBatchShimRefusedError(AINotAvailableError):
    """lintro refuses to launch an agent CLI through a ``.cmd``/``.bat`` shim.

    Windows runs a batch argv0 through ``cmd.exe``, so a shim path or an
    argument holding a character ``cmd.exe`` interprets is refused before
    anything is spawned (#3494). Kept distinct so capability probes, which
    treat an unrunnable binary as "no output", can report this reason
    instead of a misleading "--help could not be read".
    """


class AIProviderError(AIError):
    """Error communicating with an AI provider.

    Raised for general API communication failures such as network
    errors, server errors, or unexpected response formats.
    """


class AIProviderTimeoutError(AIProviderError):
    """The provider SDK timed out waiting for an API response."""


class AIAuthenticationError(AIProviderError):
    """API key is invalid or missing.

    Raised when the provider rejects the API key or when no API key
    can be found in the expected environment variable.
    """


class AITurnLimitError(AIProviderError):
    """The CLI agent hit its per-call turn limit before answering (#2685).

    The same prompt would spend the same turns again, so the generic
    transient retry does not help; the chunk pass retries the call once
    unchanged, and a second limit degrades the chunk's coverage. The turns
    it spent were billed, so the error carries the envelope's usage for the
    cost budget and the chunk's usage record.

    Attributes:
        input_tokens: Prompt tokens the stopped call consumed.
        output_tokens: Completion tokens it produced.
        cost_estimate: Its reported or estimated USD cost.
        turns: Agent turns the transport reported for the stopped call, or
            ``None`` when the envelope carried no count.
    """

    input_tokens: int
    output_tokens: int
    cost_estimate: float
    turns: int | None

    def __init__(
        self,
        message: str,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cost_estimate: float = 0.0,
        turns: int | None = None,
    ) -> None:
        """Record the message and the usage the stopped call still consumed.

        Args:
            message: Human-readable description naming the limit.
            input_tokens: Prompt tokens the stopped call consumed.
            output_tokens: Completion tokens it produced.
            cost_estimate: Its reported or estimated USD cost.
            turns: Agent turns the transport reported, when it did.
        """
        super().__init__(message)
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.cost_estimate = cost_estimate
        self.turns = turns


class AIRateLimitError(AIProviderError):
    """Rate limit exceeded on the AI provider.

    Raised when the provider returns a rate limit error. Users should
    wait and retry, or switch to a different provider/model.

    Attributes:
        retry_after: Seconds the provider asked the caller to wait, taken
            from the HTTP ``Retry-After`` header when the vendor sent one.
            ``None`` when the header was absent or unparseable;
            :func:`~lintro.ai.retry.with_retry` then falls back to its
            exponential backoff.
    """

    retry_after: float | None

    def __init__(self, *args: object, retry_after: float | None = None) -> None:
        """Initialize the error.

        Args:
            *args: Standard exception arguments (typically the message).
            retry_after: Parsed ``Retry-After`` value in seconds, if any.
        """
        super().__init__(*args)
        self.retry_after = retry_after


class AIProviderRegistrationError(AIError):
    """A provider plugin could not be registered or resolved.

    Base class for the registry errors raised by
    :mod:`lintro.ai.providers.registry`. This is a wiring error in lintro or a
    plugin, distinct from a vendor call failing.
    """


class AIProviderAlreadyRegisteredError(AIProviderRegistrationError):
    """Two plugins claimed the same provider name.

    Raised by :func:`~lintro.ai.providers.registry.register_provider`. Provider
    names are unique keys, so a second registration is an import-order or
    packaging bug rather than a supported override.
    """


class AIProviderNotRegisteredError(AIProviderRegistrationError):
    """No plugin is registered for the requested provider name.

    Raised by :func:`~lintro.ai.providers.registry.get_registered` both when
    the name is not an :class:`~lintro.ai.provider_enum.AIProvider` member and
    when it is one that has not registered a plugin; the message distinguishes
    the two.
    """

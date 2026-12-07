"""The single choke point between the agents and the model.

Every agent calls `call_agent`, so the provider migration touched this file and
`core/config.py` and nothing else. Three things changed shape here when the app
moved from the OpenAI Responses API to the Claude Messages API:

1. The schema is enforced server-side. `call_agent` returns a validated Pydantic
   instance instead of a string that a hand-rolled parser had to scrape JSON out
   of. `utils/json_parser.py` lost its brace-counting extractor as a result.
2. `max_tokens` is required, and on Opus 5 it caps thinking and response text
   together. A tight budget truncates a JSON object mid-key, so a truncated
   response is raised as an error rather than parsed.
3. Retries belong to the SDK. The old hand-rolled `TRANSIENT_ERRORS` loop with
   `time.sleep(2 ** attempt)` duplicated backoff the client already does for
   429/408/409/5xx, so it is gone and `max_retries` is set on the client.

There is one retry the SDK cannot do for us. Server-side enforcement compiles
the schema into a decoding grammar first, and wide schemas exhaust the
compiler's budget: the request comes back 400 `Schema is too complex` before a
single token is sampled. The budget is undocumented and not deterministic, so
`call_agent` catches that specific 400 and re-runs the call with the schema
moved into the prompt, validating client-side. Keeping schemas narrow is the
actual fix; the retry stops a ten-step run dying at step seven while we get
there.
"""

from __future__ import annotations

from dataclasses import dataclass
from time import perf_counter
from typing import TypeVar

import json

import anthropic
import httpx
from pydantic import BaseModel, ValidationError

from core.config import FALLBACK_BETA, AppConfig, model_option
from utils.json_parser import JsonParsingError, parse_model_json


ModelT = TypeVar("ModelT", bound=BaseModel)

# The SDK already retries 429/408/409/5xx and connection errors with backoff.
SDK_MAX_RETRIES = 2

# Structured outputs compile the schema into a decoding grammar before any
# tokens are sampled, and that compiler has a budget. These are the two ways it
# reports running out of it; both arrive as a 400 on an otherwise valid request.
GRAMMAR_LIMIT_MARKERS = ("schema is too complex", "grammar compilation")

# Agent calls stream (see `_send`), so the overall timeout is a ceiling on one
# whole call, and the read timeout is the longest the stream may go silent. The
# API sends keep-alive events while the model thinks, so a stream that is silent
# this long is stuck, not slow: failing it lets the SDK retry instead of holding
# the run for the full ten minutes.
REQUEST_TIMEOUT_SECONDS = 600.0
STREAM_READ_TIMEOUT_SECONDS = 180.0
# The SDK retries the request that opens a stream, not a stream that breaks
# after it started: the connection dropping mid-answer, or going silent past
# the read timeout, arrives as the transport's own error. Three of six cases
# in one evaluation run failed that way, each losing the whole run. Such a
# stream is sent again this many times. The tokens a broken stream had sent
# are not counted in the run's cost: the API reports usage at the end.
STREAM_RETRIES = 2

# A response cut off at max_tokens is retried once with this much more room, up
# to the ceiling. Rare since calls stream with a 32K default (see
# core/config.py): at 16K, a Sonnet 5.5 full run truncated 4 of 16 calls, and
# each discarded attempt cost ~16K output tokens and ~100 s.
TRUNCATION_RETRY_MULTIPLIER = 2
TRUNCATION_RETRY_CEILING = 64_000


class AgentCallError(RuntimeError):
    """Base class for a model call that produced no usable output."""

    def __init__(self, message: str, partial_output: str = "") -> None:
        self.partial_output = partial_output
        # What the failed call cost, when a response came back (a refusal, a
        # truncation, an invalid object). Paid even though nothing is usable,
        # so callers add it to the run's spend; None when nothing was billed.
        self.usage: AgentUsage | None = None
        super().__init__(message)


class AgentRefusalError(AgentCallError):
    """The safety classifiers declined the request.

    This arrives as a successful HTTP 200 with `stop_reason: "refusal"`, so code
    that reads `content[0]` without checking the stop reason crashes on an empty
    or partial content list instead of reporting the refusal.
    """


class AgentTruncationError(AgentCallError):
    """The response hit `max_tokens` before the object was closed."""


class AgentSchemaError(AgentCallError):
    """The response parsed as JSON but did not satisfy the output contract."""


class AgentSchemaTooComplexError(AgentCallError):
    """The schema was rejected by the grammar compiler and the retry also failed.

    Raised only when the unenforced retry could not be parsed either, so the
    message points at the real fix rather than at the symptom.
    """


class AgentContextBudgetError(AgentCallError):
    """The request's estimated size leaves too little room for a response.

    Raised before the request is sent, not after a 400 comes back - the
    twelve-agent pipeline accumulates every prior output, and on a smaller
    context window (Haiku's 200K) a long brief or a large uploaded-data
    profile can exhaust it well before the run reaches its last few agents.
    See AUDIT_FINDINGS.md finding H7.
    """


class RunBudgetExceededError(AgentCallError):
    """The run's cost cap would be exceeded by this call, so it was not sent.

    Raised before the request, from the most the call could cost (estimated
    input + the full `max_tokens` of output). Every earlier step is already
    checkpointed: raise MAX_RUN_COST_USD and run again to resume. See
    HARNESS_ENGINEERING_PLAN.md finding F2.
    """

    def __init__(self, message: str, *, spent_usd: float = 0.0, cap_usd: float | None = None) -> None:
        super().__init__(message)
        self.spent_usd = spent_usd
        self.cap_usd = cap_usd


class AgentProviderError(AgentCallError):
    """The API call itself failed: auth, rate limit, network, server error.

    The SDK has already retried what is retryable (`SDK_MAX_RETRIES`) by the
    time this is raised. `kind` says what went wrong in terms a user can act
    on, and `retryable` says whether running again later can succeed without
    changing anything - an invalid key cannot, a rate limit can. See
    HARNESS_ENGINEERING_PLAN.md finding F3.
    """

    def __init__(self, message: str, *, kind: str, retryable: bool, request_id: str | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.retryable = retryable
        self.request_id = request_id


# Most specific first: APITimeoutError subclasses APIConnectionError, and every
# status error subclasses APIStatusError, which the fallback in
# `_provider_error` handles by status code.
_PROVIDER_ERROR_KINDS: tuple[tuple[type[Exception], str, bool, str], ...] = (
    (anthropic.APITimeoutError, "timeout", True, "The request to the model timed out."),
    (anthropic.APIConnectionError, "connection", True, "Could not reach the Anthropic API."),
    (anthropic.AuthenticationError, "auth", False, "The API key was rejected."),
    (anthropic.PermissionDeniedError, "permission", False, "The API key is not allowed to use this model."),
    (anthropic.NotFoundError, "not_found", False, "The model or endpoint was not found."),
    (anthropic.RateLimitError, "rate_limit", True, "The API rate limit was reached."),
    (anthropic.OverloadedError, "overloaded", True, "The API is temporarily overloaded."),
    (anthropic.InternalServerError, "server", True, "The API returned a server error."),
    (anthropic.BadRequestError, "bad_request", False, "The API rejected the request as invalid."),
    (anthropic.APIResponseValidationError, "invalid_response", True, "The API returned a response the SDK could not read."),
)


def _provider_error(exc: anthropic.APIError, output_model: type[BaseModel]) -> AgentProviderError:
    kind, retryable, summary = "api_error", False, "The API call failed."
    for error_type, error_kind, error_retryable, error_summary in _PROVIDER_ERROR_KINDS:
        if isinstance(exc, error_type):
            kind, retryable, summary = error_kind, error_retryable, error_summary
            break
    else:
        status = getattr(exc, "status_code", None)
        if isinstance(status, int) and status >= 500:
            kind, retryable, summary = "server", True, "The API returned a server error."

    detail = getattr(exc, "message", "") or str(exc)
    return AgentProviderError(
        f"{summary} ({output_model.__name__} step): {detail}",
        kind=kind,
        retryable=retryable,
        request_id=getattr(exc, "request_id", None),
    )


# Characters per token is a rough, model-agnostic approximation (no offline
# tokenizer for Claude's vocabulary is bundled here, and calling the API's own
# token-counting endpoint for every step would mean an extra live request per
# agent). It is deliberately conservative - real token counts for English
# prose are usually a little higher than chars/4, so this estimate runs a bit
# hot rather than a bit optimistic, which is the safer direction for a
# pre-flight check meant to catch overflow before it happens.
_CHARS_PER_TOKEN_ESTIMATE = 4.0

# Leave this fraction of the context window for the response (max_tokens) and
# for the tokenizer running a little different from the chars/4 estimate.
_CONTEXT_BUDGET_HEADROOM = 0.85


def estimate_tokens(text: str) -> int:
    """A rough, model-agnostic token estimate - see `_CHARS_PER_TOKEN_ESTIMATE`.
    Good enough to log for observability and to catch a request that is
    obviously going to overflow the context window; not a substitute for the
    API's own token accounting, which `AgentUsage` already reports exactly."""
    return int(len(text) / _CHARS_PER_TOKEN_ESTIMATE)


@dataclass(frozen=True)
class AgentUsage:
    """Per-call accounting. The portfolio's cost numbers come from these."""

    model: str
    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int
    cache_read_input_tokens: int
    latency_seconds: float
    # Set by `combine_usage`: several calls priced one by one, because tiered
    # pricing is decided per request, not on the summed tokens.
    cost_override_usd: float | None = None

    @property
    def total_input_tokens(self) -> int:
        return self.input_tokens + self.cache_creation_input_tokens + self.cache_read_input_tokens

    @property
    def cache_hit_rate(self) -> float:
        """Share of input tokens served from cache rather than paid in full."""
        total = self.total_input_tokens
        return self.cache_read_input_tokens / total if total else 0.0

    @property
    def cost_usd(self) -> float:
        if self.cost_override_usd is not None:
            return self.cost_override_usd
        option = model_option(self.model)
        if option is None:
            return 0.0
        input_rate, output_rate = option.rates(prompt_tokens=self.total_input_tokens)
        # Cache writes cost ~1.25x the base input rate, cache reads ~0.1x.
        billed_input = (
            self.input_tokens
            + (self.cache_creation_input_tokens * 1.25)
            + (self.cache_read_input_tokens * 0.1)
        )
        return (billed_input * input_rate + self.output_tokens * output_rate) / 1_000_000


def combine_usage(*usages: AgentUsage) -> AgentUsage:
    """One step that made several calls (e.g. choose then interpret) is
    reported as one usage line. Calls run back to back, so latencies add."""
    return AgentUsage(
        model=usages[-1].model if usages else "",
        input_tokens=sum(u.input_tokens for u in usages),
        output_tokens=sum(u.output_tokens for u in usages),
        cache_creation_input_tokens=sum(u.cache_creation_input_tokens for u in usages),
        cache_read_input_tokens=sum(u.cache_read_input_tokens for u in usages),
        latency_seconds=round(sum(u.latency_seconds for u in usages), 3),
        cost_override_usd=sum(u.cost_usd for u in usages),
    )


def build_client(config: AppConfig) -> anthropic.Anthropic:
    return anthropic.Anthropic(
        api_key=config.api_key,
        max_retries=SDK_MAX_RETRIES,
        timeout=anthropic.Timeout(REQUEST_TIMEOUT_SECONDS, read=STREAM_READ_TIMEOUT_SECONDS, connect=10.0),
    )


def call_agent(
    system_prompt: str,
    cached_blocks: list[str],
    agent_instructions: str,
    output_model: type[ModelT],
    *,
    config: AppConfig | None = None,
    client: anthropic.Anthropic | None = None,
) -> tuple[ModelT, AgentUsage]:
    """Run one agent and return its validated output.

    The prompt is deliberately split in two. `cached_blocks` is a sequence of
    blocks that are each byte-identical for every agent from this point in the
    run onward (the business brief, then every prior agent's output, in order);
    the cache breakpoint sits on the last of them. `agent_instructions` is this
    agent's own template and is different every call, so it goes last, after
    the breakpoint, where it cannot invalidate anything.

    Splitting the stable context into separate blocks - rather than one string
    that grows every step - matters because Anthropic's cache matches whole
    blocks: a block whose text changed between calls (because it grew) never
    hits, no matter how much of it is an unchanged prefix of the old text. See
    `utils/prompt_loader.py` and AUDIT_FINDINGS.md finding C1.

    A truncated response is retried once with a larger `max_tokens` (see
    TRUNCATION_RETRY_CEILING); the retry is charged against the same run budget
    and the reported usage includes both attempts when the first one's usage
    is known.
    """
    app_config = config or AppConfig.from_env()
    if not app_config.has_api_key:
        raise ValueError(app_config.missing_api_key_message)
    active_client = client or build_client(app_config)

    try:
        return _call_agent_once(system_prompt, cached_blocks, agent_instructions, output_model, app_config, active_client)
    except AgentTruncationError as exc:
        option = app_config.option
        ceiling = min(TRUNCATION_RETRY_CEILING, option.max_output_tokens if option else TRUNCATION_RETRY_CEILING)
        bigger = min(app_config.max_tokens * TRUNCATION_RETRY_MULTIPLIER, ceiling)
        if bigger <= app_config.max_tokens:
            raise
        from dataclasses import replace

        from utils.app_logging import get_app_logger

        get_app_logger().warning(
            "truncation_retry schema=%s max_tokens=%s retry_max_tokens=%s",
            output_model.__name__, app_config.max_tokens, bigger,
        )
        retry_config = app_config
        first_usage = getattr(exc, "usage", None)
        if first_usage is not None and app_config.run_budget_remaining_usd is not None:
            retry_config = replace(
                app_config, run_budget_remaining_usd=app_config.run_budget_remaining_usd - first_usage.cost_usd
            )
        try:
            parsed, usage = _call_agent_once(
                system_prompt, cached_blocks, agent_instructions, output_model,
                replace(retry_config, max_tokens=bigger), active_client,
            )
        except AgentCallError as retry_exc:
            # The first attempt was paid for too; the step's failure carries both.
            if first_usage is not None:
                retry_exc.usage = combine_usage(first_usage, retry_exc.usage) if retry_exc.usage else first_usage
            raise
        return parsed, (combine_usage(first_usage, usage) if first_usage is not None else usage)


def _call_agent_once(
    system_prompt: str,
    cached_blocks: list[str],
    agent_instructions: str,
    output_model: type[ModelT],
    app_config: AppConfig,
    active_client: anthropic.Anthropic,
) -> tuple[ModelT, AgentUsage]:
    estimated_input_tokens = _check_context_budget(system_prompt, cached_blocks, agent_instructions, app_config)
    _check_run_budget(estimated_input_tokens, app_config, output_model)

    content_blocks = [{"type": "text", "text": block} for block in cached_blocks if block.strip()]
    if content_blocks and app_config.cache_context:
        # One breakpoint, on the last stable block. Off by default: each agent
        # has its own output schema, and the schema is part of the cache key,
        # so no other agent can read this entry (AUDIT_FINDINGS.md C1). Logged
        # runs paid the 1.25x write on every call and read almost nothing back.
        content_blocks[-1] = {**content_blocks[-1], "cache_control": {"type": "ephemeral"}}
    content_blocks.append({"type": "text", "text": agent_instructions + steering_block(app_config.steering)})

    request = {
        "model": app_config.model,
        "max_tokens": app_config.max_tokens,
        "system": system_prompt,
        "messages": [
            {
                "role": "user",
                "content": content_blocks,
            }
        ],
        # The Pydantic model; `_send` turns it into `output_config.format`.
        # The response is validated below, after the stop reason is checked,
        # not inside the SDK: a cut-off object then arrives as a truncation
        # with its usage attached, instead of a bare ValidationError with no
        # record of what the attempt cost. Constraints the API cannot express,
        # such as CriticOutput's 1-5 bound, are enforced by that validation.
        "output_format": output_model,
    }

    started = perf_counter()
    try:
        response = _send(active_client, request, app_config)
    except anthropic.BadRequestError as exc:
        if not _is_grammar_limit(exc):
            raise _provider_error(exc, output_model) from exc
        return _call_without_grammar(
            active_client, request, app_config, output_model, started, exc
        )
    except anthropic.APIError as exc:
        raise _provider_error(exc, output_model) from exc
    latency = perf_counter() - started
    usage = _usage_from(response, latency)

    _raise_for_stop_reason(response, output_model, usage)

    text = _response_text(response)
    if not text.strip():
        exc = AgentSchemaError(
            f"The model returned no output matching `{output_model.__name__}`.",
            partial_output=text,
        )
        exc.usage = usage
        raise exc
    try:
        parsed = output_model.model_validate_json(text)
    except ValidationError as validation_error:
        exc = _validation_failure(validation_error, output_model)
        exc.usage = usage
        raise exc from validation_error

    return parsed, usage


def _check_context_budget(
    system_prompt: str,
    cached_blocks: list[str],
    agent_instructions: str,
    app_config: AppConfig,
) -> int:
    """Estimate the request size, log it, and fail fast with an actionable
    message if it clearly will not fit - rather than spending a request on a
    400 the model never got to respond to. Returns the estimate, which the
    run-budget check reuses."""
    from utils.app_logging import get_app_logger

    total_text = system_prompt + "".join(cached_blocks) + agent_instructions
    estimated_input_tokens = estimate_tokens(total_text)
    option = app_config.option
    context_window = option.context_window if option else None

    logger = get_app_logger()
    logger.info(
        "context_budget_check model=%s estimated_input_tokens=%s context_window=%s max_tokens=%s",
        app_config.model,
        estimated_input_tokens,
        context_window,
        app_config.max_tokens,
    )

    if context_window is None:
        return estimated_input_tokens

    budget = int(context_window * _CONTEXT_BUDGET_HEADROOM) - app_config.max_tokens
    if estimated_input_tokens > budget:
        raise AgentContextBudgetError(
            f"This request is estimated at ~{estimated_input_tokens:,} input tokens against "
            f"`{app_config.model}`'s {context_window:,}-token context window, which leaves too "
            f"little room for a {app_config.max_tokens:,}-token response. Switch to a model with "
            "a larger context window (Opus 5 or Sonnet 5, both 1M tokens, rather than Haiku 4.5's "
            "200K), or reduce the size of the uploaded dataset profile or the business brief."
        )
    return estimated_input_tokens


def max_call_cost_usd(estimated_input_tokens: int, app_config: AppConfig) -> float | None:
    """The most this call can cost: the estimated input at the full input rate
    (no cache discount assumed) plus every allowed output token. None when the
    model has no price in MODEL_OPTIONS."""
    option = app_config.option
    if option is None:
        return None
    input_rate, output_rate = option.rates(prompt_tokens=estimated_input_tokens)
    return (estimated_input_tokens * input_rate + app_config.max_tokens * output_rate) / 1_000_000


def _check_run_budget(estimated_input_tokens: int, app_config: AppConfig, output_model: type[BaseModel]) -> None:
    remaining = app_config.run_budget_remaining_usd
    if remaining is None:
        return
    worst_case = max_call_cost_usd(estimated_input_tokens, app_config)
    if worst_case is None:
        from utils.app_logging import get_app_logger

        get_app_logger().warning("run_budget_unchecked model=%s reason=no_price_in_model_options", app_config.model)
        return
    if worst_case > remaining:
        cap = app_config.max_run_cost_usd
        spent = (cap - remaining) if cap is not None else 0.0
        cap_text = f"${cap:.2f}" if cap is not None else "unset"
        raise RunBudgetExceededError(
            f"Stopped before the {output_model.__name__} step: it could cost up to "
            f"${worst_case:.2f}, and this run has ${max(remaining, 0.0):.2f} left of its "
            f"{cap_text} cap (${spent:.2f} spent). Completed steps are checkpointed - raise "
            "MAX_RUN_COST_USD and run again to resume.",
            spent_usd=spent,
            cap_usd=cap,
        )


def steering_block(messages: tuple[str, ...]) -> str:
    """The user's mid-run direction, after this agent's own instructions.
    Their own words, so trusted like the brief; it adds to the task and never
    replaces the output format or the rules in the system prompt."""
    if not messages:
        return ""
    lines = "\n".join(f"- {message}" for message in messages)
    return (
        "\n\n## Direction from the client during this run\n"
        "The client added this while the analysis was running. Apply it wherever it bears on your task; "
        "where it conflicts with the original brief, it wins. Keep to your output format.\n"
        f"{lines}"
    )


def _send(client: anthropic.Anthropic, request: dict, app_config: AppConfig):
    """Stream the request and return the final message, unparsed.

    Streaming lets one call run long (a 32K-64K `max_tokens` is outside the
    SDK's non-streaming envelope) and fails a stuck connection on the read
    timeout instead of after ten minutes. The schema goes over as a plain
    `output_config.format`, so the SDK does not parse the text itself.
    """
    request = dict(request)
    output_model = request.pop("output_format", None)
    if output_model is not None:
        request["output_config"] = {"format": _output_format(output_model)}
    if app_config.uses_fallbacks:
        return _final_message(lambda: client.beta.messages.stream(**request, betas=[FALLBACK_BETA],
                                                                  fallbacks="default"))
    return _final_message(lambda: client.messages.stream(**request))


def _final_message(open_stream):
    """The stream's final message, sending it again when it breaks after it
    started (STREAM_RETRIES). A stream that keeps breaking is raised as the
    SDK's own connection or timeout error, so it is classified like one."""
    for attempt in range(STREAM_RETRIES + 1):
        try:
            with open_stream() as events:
                return events.get_final_message()
        except httpx.TransportError as exc:
            if attempt < STREAM_RETRIES:
                continue
            request = _request_of(exc)
            if isinstance(exc, httpx.TimeoutException):
                raise anthropic.APITimeoutError(request=request) from exc
            raise anthropic.APIConnectionError(message=f"The stream broke: {exc}", request=request) from exc
    raise AssertionError("unreachable")


def _request_of(exc: httpx.TransportError) -> httpx.Request:
    try:
        return exc.request
    except RuntimeError:  # an error raised without its request attached
        return httpx.Request("POST", "https://api.anthropic.com/v1/messages")


def _output_format(output_model: type[BaseModel]) -> dict:
    """The JSON schema the API compiles into a grammar, transformed the same
    way the SDK transforms `output_format=Model`."""
    from anthropic.lib._parse._transform import transform_schema

    return {"type": "json_schema", "schema": transform_schema(output_model.model_json_schema())}


def _is_grammar_limit(exc: anthropic.BadRequestError) -> bool:
    message = (getattr(exc, "message", "") or str(exc)).lower()
    return any(marker in message for marker in GRAMMAR_LIMIT_MARKERS)


def _call_without_grammar(
    client: anthropic.Anthropic,
    request: dict,
    app_config: AppConfig,
    output_model: type[ModelT],
    started: float,
    cause: anthropic.BadRequestError,
) -> tuple[ModelT, AgentUsage]:
    """Re-run the request with the schema in the prompt instead of the grammar.

    Server-side enforcement is the design here and this is strictly worse: the
    schema becomes an instruction the model can miss rather than a constraint it
    cannot. It exists because the alternative is a dead run — the grammar budget
    is undocumented and not deterministic, so a schema that compiled yesterday
    can be rejected today. Prefer shrinking the schema; this keeps the run alive
    until someone does.
    """
    retry = dict(request)
    retry.pop("output_format", None)

    # Appended to the last content block, which sits after the cache breakpoint,
    # so the cached prefix every later agent reads from is left intact.
    blocks = [dict(block) for block in retry["messages"][0]["content"]]
    blocks[-1] = {
        **blocks[-1],
        "text": blocks[-1]["text"] + _schema_instruction(output_model),
    }
    retry["messages"] = [{**retry["messages"][0], "content": blocks}]

    try:
        response = _send(client, retry, app_config)
    except anthropic.APIError as exc:
        raise _provider_error(exc, output_model) from exc
    latency = perf_counter() - started
    usage = _usage_from(response, latency)

    _raise_for_stop_reason(response, output_model, usage)

    text = _response_text(response)
    try:
        parsed = parse_model_json(text, output_model)
    except JsonParsingError as exc:
        error = AgentSchemaTooComplexError(
            f"`{output_model.__name__}` was rejected by the structured-outputs grammar "
            f"compiler ({cause.message}), and the unenforced retry did not return a "
            "usable object either. Reduce the number of list-valued fields on the "
            "widest object in this schema, or nest them in a sub-object.",
            partial_output=text,
        )
        error.usage = usage
        raise error from exc

    return parsed, usage


def _schema_instruction(output_model: type[BaseModel]) -> str:
    schema = json.dumps(output_model.model_json_schema(), indent=2)
    return (
        "\n\nReturn your answer as a single JSON object and nothing else - no "
        "prose before or after it. It must validate against this JSON Schema:\n\n"
        f"{schema}\n"
    )


def _validation_failure(exc: ValidationError, output_model: type[BaseModel]) -> AgentCallError:
    errors = exc.errors()
    first = errors[0] if errors else {}
    raw = str(first.get("input", ""))
    if first.get("type") == "json_invalid" and "EOF" in str(first.get("msg", "")):
        return AgentTruncationError(
            f"The `{output_model.__name__}` response was cut off before the object was complete. "
            "Raise ANTHROPIC_MAX_TOKENS and run again.",
            partial_output=raw,
        )
    return AgentSchemaError(
        f"The `{output_model.__name__}` response did not satisfy its contract: {first.get('msg', exc)}",
        partial_output=raw,
    )


def _raise_for_stop_reason(response, output_model: type[BaseModel], usage: AgentUsage | None = None) -> None:
    """Check why generation stopped before trusting anything in `content`."""
    stop_reason = getattr(response, "stop_reason", None)

    if stop_reason == "refusal":
        details = getattr(response, "stop_details", None)
        category = getattr(details, "category", None) or "unspecified"
        exc = AgentRefusalError(
            f"The request for `{output_model.__name__}` was declined by the safety "
            f"classifiers (category: {category}).",
            partial_output=_response_text(response),
        )
        exc.usage = usage
        raise exc

    if stop_reason == "max_tokens":
        exc = AgentTruncationError(
            f"The `{output_model.__name__}` response hit the max_tokens ceiling before "
            "the object was complete. Raise ANTHROPIC_MAX_TOKENS and run again.",
            partial_output=_response_text(response),
        )
        exc.usage = usage
        raise exc


def _response_text(response) -> str:
    """Whatever text made it back, for the failed-output log."""
    blocks = getattr(response, "content", None) or []
    return "".join(
        getattr(block, "text", "") for block in blocks if getattr(block, "type", None) == "text"
    )


def _usage_from(response, latency_seconds: float) -> AgentUsage:
    usage = getattr(response, "usage", None)
    return AgentUsage(
        model=getattr(response, "model", "") or "",
        input_tokens=_usage_field(usage, "input_tokens"),
        output_tokens=_usage_field(usage, "output_tokens"),
        cache_creation_input_tokens=_usage_field(usage, "cache_creation_input_tokens"),
        cache_read_input_tokens=_usage_field(usage, "cache_read_input_tokens"),
        latency_seconds=round(latency_seconds, 3),
    )


def _usage_field(usage, name: str) -> int:
    value = getattr(usage, name, 0) if usage is not None else 0
    return int(value or 0)


# --- Web research (server-side web search and fetch) ------------------------------
#
# Structured outputs cannot be combined with citations (the API returns a 400),
# and web search answers come with citations. So research is its own call: the
# model searches and writes cited prose here, and the agent turns that into a
# structured brief with `call_agent` afterwards. Sources are collected in code
# from the API's search results, never from model text.

# List price: $10 per 1,000 searches, on top of tokens. Fetches cost tokens only.
WEB_SEARCH_PRICE_USD = 0.01
MAX_WEB_SEARCHES = 5
MAX_WEB_FETCHES = 3
# Most of a page a fetch may put into context. A logged research call read ~94K
# input tokens for 3 fetches; the brief needs facts with sources, not whole
# pages, and every fetched token is untrusted text the model has to read past.
MAX_WEB_FETCH_CONTENT_TOKENS = 8_000
# A server-tool loop that hits its iteration limit stops with `pause_turn`;
# resend to continue, at most this many times.
MAX_PAUSE_RESUMES = 2
# Models whose web tools support dynamic filtering (the 20260209 versions).
_DYNAMIC_WEB_TOOL_MODELS = ("claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-sonnet-5")


class WebResearchCall(BaseModel):
    """Names the step in error messages; the call itself returns prose."""


@dataclass(frozen=True)
class WebResearchResult:
    text: str
    sources: list[dict]
    searches: int
    fetches: int


def web_tools(model: str) -> list[dict]:
    dynamic = any(model == m or model.startswith(f"{m}-") for m in _DYNAMIC_WEB_TOOL_MODELS)
    if dynamic:
        return [
            {"type": "web_search_20260209", "name": "web_search", "max_uses": MAX_WEB_SEARCHES},
            {"type": "web_fetch_20260209", "name": "web_fetch", "max_uses": MAX_WEB_FETCHES,
             "max_content_tokens": MAX_WEB_FETCH_CONTENT_TOKENS},
        ]
    return [
        {"type": "web_search_20250305", "name": "web_search", "max_uses": MAX_WEB_SEARCHES},
        {"type": "web_fetch_20250910", "name": "web_fetch", "max_uses": MAX_WEB_FETCHES,
         "max_content_tokens": MAX_WEB_FETCH_CONTENT_TOKENS},
    ]


def call_web_research(
    system_prompt: str,
    cached_blocks: list[str],
    agent_instructions: str,
    config: AppConfig | None = None,
    client: anthropic.Anthropic | None = None,
) -> tuple[WebResearchResult, AgentUsage]:
    """One research turn with Anthropic's server-side web tools. Same guards
    as `call_agent`: context and run budget before the call, named errors,
    stop reasons checked. The run budget reserves the worst case of searches."""
    app_config = config or AppConfig.from_env()
    active_client = client or build_client(app_config)
    estimated_input_tokens = _check_context_budget(system_prompt, cached_blocks, agent_instructions, app_config)
    search_reserve = MAX_WEB_SEARCHES * WEB_SEARCH_PRICE_USD
    budget_config = app_config
    if app_config.run_budget_remaining_usd is not None:
        from dataclasses import replace

        budget_config = replace(app_config, run_budget_remaining_usd=app_config.run_budget_remaining_usd - search_reserve)
    _check_run_budget(estimated_input_tokens, budget_config, WebResearchCall)

    content = [{"type": "text", "text": block} for block in cached_blocks if block.strip()]
    content.append({"type": "text", "text": agent_instructions})
    messages: list[dict] = [{"role": "user", "content": content}]
    request = {
        "model": app_config.model,
        "max_tokens": app_config.max_tokens,
        "system": system_prompt,
        "tools": web_tools(app_config.model),
    }

    usages: list[AgentUsage] = []
    responses = []
    searches = fetches = 0
    for _attempt in range(MAX_PAUSE_RESUMES + 1):
        started = perf_counter()
        try:
            # Streamed like every agent call: the client's read timeout is
            # the longest a stream may stay silent, which a non-streaming
            # call waiting on a long answer would exceed.
            response = _final_message(lambda: active_client.messages.stream(**request, messages=messages))
        except anthropic.APIError as exc:
            raise _provider_error(exc, WebResearchCall) from exc
        usage = _usage_from(response, perf_counter() - started)
        tool_use = getattr(getattr(response, "usage", None), "server_tool_use", None)
        call_searches = _usage_field(tool_use, "web_search_requests")
        searches += call_searches
        fetches += _usage_field(tool_use, "web_fetch_requests")
        usages.append(AgentUsage(
            model=usage.model, input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
            cache_creation_input_tokens=usage.cache_creation_input_tokens,
            cache_read_input_tokens=usage.cache_read_input_tokens, latency_seconds=usage.latency_seconds,
            cost_override_usd=usage.cost_usd + call_searches * WEB_SEARCH_PRICE_USD,
        ))
        responses.append(response)
        if getattr(response, "stop_reason", None) != "pause_turn":
            break
        messages = [*messages, {"role": "assistant", "content": response.content}]

    total = combine_usage(*usages)
    final = responses[-1]
    _raise_for_stop_reason(final, WebResearchCall, total)
    blocks = [block for response in responses for block in (getattr(response, "content", None) or [])]
    text = "".join(getattr(b, "text", "") for b in blocks if getattr(b, "type", None) == "text").strip()
    return WebResearchResult(text=text, sources=web_sources(blocks), searches=searches, fetches=fetches), total


def web_sources(blocks) -> list[dict]:
    """Every page the API returned, in first-seen order, marking the ones the
    answer cites. Only these URLs may appear in the brief."""
    found: dict[str, dict] = {}

    def add(url: str | None, title: str | None, page_age: str | None = None, cited: bool = False) -> None:
        if not url:
            return
        entry = found.setdefault(url, {"url": url, "title": title or "", "page_age": page_age or "", "cited": False})
        entry["title"] = entry["title"] or (title or "")
        entry["cited"] = entry["cited"] or cited

    for block in blocks:
        kind = getattr(block, "type", None)
        if kind == "web_search_tool_result":
            results = getattr(block, "content", None)
            if isinstance(results, list):
                for item in results:
                    add(getattr(item, "url", None), getattr(item, "title", None), getattr(item, "page_age", None))
        elif kind == "web_fetch_tool_result":
            fetched = getattr(block, "content", None)
            add(getattr(fetched, "url", None), getattr(getattr(fetched, "content", None), "title", None))
        elif kind == "text":
            for citation in getattr(block, "citations", None) or []:
                add(getattr(citation, "url", None), getattr(citation, "title", None), cited=True)
    return list(found.values())

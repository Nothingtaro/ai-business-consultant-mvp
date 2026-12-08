"""Tests around the new client: the paths that changed shape in the migration.

Deliberately narrow. These cover the three things that can go wrong now that the
API enforces the schema (refusal, truncation, no parsed output) plus the prompt
ordering the whole caching design rests on. A full per-agent eval harness is a
separate piece of work and is not pretended at here.
"""

from __future__ import annotations

import anthropic
import httpx
import pytest
from pydantic import BaseModel

from core.config import AppConfig
from utils.llm_client import (
    AgentCallError,
    AgentContextBudgetError,
    AgentProviderError,
    AgentRefusalError,
    AgentSchemaError,
    AgentSchemaTooComplexError,
    STREAM_RETRIES,
    AgentTruncationError,
    AgentUsage,
    RunBudgetExceededError,
    call_agent,
    estimate_tokens,
)


class Sample(BaseModel):
    answer: str


class FakeUsage:
    def __init__(self, **fields) -> None:
        self.input_tokens = fields.get("input_tokens", 0)
        self.output_tokens = fields.get("output_tokens", 0)
        self.cache_creation_input_tokens = fields.get("cache_creation_input_tokens", 0)
        self.cache_read_input_tokens = fields.get("cache_read_input_tokens", 0)


class FakeTextBlock:
    type = "text"

    def __init__(self, text: str) -> None:
        self.text = text


class FakeStopDetails:
    def __init__(self, category: str) -> None:
        self.category = category


class FakeResponse:
    """A final message as the stream returns it. `parsed_output` is shorthand
    for a response whose text is that object as JSON."""

    def __init__(self, *, stop_reason="end_turn", parsed_output=None, content=None,
                 usage=None, stop_details=None, model="claude-opus-5") -> None:
        self.stop_reason = stop_reason
        if content is None and parsed_output is not None:
            content = [FakeTextBlock(parsed_output.model_dump_json())]
        self.content = content or []
        self.usage = usage or FakeUsage()
        self.stop_details = stop_details
        self.model = model


class FakeMessages:
    """Captures requests so the tests can assert on prompt structure.

    Takes a queue of outcomes; an exception in the queue is raised rather than
    returned, which is how the grammar-limit retry is exercised.
    """

    def __init__(self, *outcomes) -> None:
        self.outcomes = list(outcomes)
        self.requests: list[dict] = []

    @property
    def last_request(self) -> dict | None:
        return self.requests[-1] if self.requests else None

    def stream(self, **kwargs):
        self.requests.append(kwargs)
        outcome = self.outcomes[0] if len(self.outcomes) == 1 else self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return FakeStream(outcome)


class FakeStream:
    """The SDK's stream manager: entered, then asked for the final message."""

    def __init__(self, message) -> None:
        self.message = message

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> bool:
        return False

    def get_final_message(self):
        return self.message


class FakeClient:
    def __init__(self, *outcomes) -> None:
        self.messages = FakeMessages(*outcomes)
        self.beta = type("Beta", (), {"messages": self.messages})()


def bad_request(message: str) -> anthropic.BadRequestError:
    return anthropic.BadRequestError(
        message,
        response=httpx.Response(400, request=httpx.Request("POST", "https://api.anthropic.com")),
        body={"type": "error", "error": {"type": "invalid_request_error", "message": message}},
    )


def config(**overrides) -> AppConfig:
    base = {"api_key": "sk-ant-test", "max_tokens": 4096, "enable_fallbacks": False}
    base.update(overrides)
    return AppConfig(**base)


def test_returns_validated_output_and_usage():
    client = FakeClient(
        FakeResponse(
            parsed_output=Sample(answer="framed"),
            usage=FakeUsage(input_tokens=100, output_tokens=40, cache_read_input_tokens=900),
        )
    )
    parsed, usage = call_agent("sys", ["context"], "instructions", Sample, config=config(), client=client)

    assert parsed.answer == "framed"
    assert isinstance(usage, AgentUsage)
    assert usage.total_input_tokens == 1000
    assert usage.cache_hit_rate == pytest.approx(0.9)
    assert usage.latency_seconds >= 0


def test_refusal_is_raised_rather_than_read_as_content():
    """A refusal arrives as a successful HTTP 200 with an empty content list.

    Code that reads content[0] unconditionally crashes on an IndexError and
    reports a bug instead of a declined request.
    """
    client = FakeClient(
        FakeResponse(stop_reason="refusal", stop_details=FakeStopDetails("cyber"), content=[])
    )
    with pytest.raises(AgentRefusalError) as excinfo:
        call_agent("sys", ["context"], "instructions", Sample, config=config(), client=client)
    assert "cyber" in str(excinfo.value)


def test_truncated_response_is_raised_with_its_partial_output():
    client = FakeClient(
        FakeResponse(stop_reason="max_tokens", content=[FakeTextBlock('{"answer": "half a')])
    )
    with pytest.raises(AgentTruncationError) as excinfo:
        call_agent("sys", ["context"], "instructions", Sample, config=config(), client=client)
    # The partial text is what gets written to the failed-output log.
    assert excinfo.value.partial_output.startswith('{"answer"')
    assert "ANTHROPIC_MAX_TOKENS" in str(excinfo.value)


def test_missing_parsed_output_is_a_schema_error():
    client = FakeClient(FakeResponse(parsed_output=None, content=[FakeTextBlock("not json")]))
    with pytest.raises(AgentSchemaError):
        call_agent("sys", ["context"], "instructions", Sample, config=config(), client=client)


def test_missing_api_key_is_rejected_before_any_request():
    client = FakeClient(FakeResponse(parsed_output=Sample(answer="x")))
    with pytest.raises(ValueError):
        call_agent("sys", ["c"], "i", Sample, config=config(api_key=""), client=client)
    assert client.messages.last_request is None


def test_cache_breakpoint_sits_on_the_stable_block_only():
    """The whole caching design is this assertion.

    The stable context carries the breakpoint; the per-agent instructions come
    after it and carry none, so they cannot invalidate the cached prefix.
    """
    client = FakeClient(FakeResponse(parsed_output=Sample(answer="x")))
    call_agent("sys", ["stable context"], "volatile instructions", Sample,
               config=config(cache_context=True), client=client)

    blocks = client.messages.last_request["messages"][0]["content"]
    assert [block["text"] for block in blocks] == ["stable context", "volatile instructions"]
    assert blocks[0]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in blocks[1]


def test_multiple_stable_blocks_each_stay_separate_and_only_the_last_is_marked():
    """C1: the fix for zero cache reads in production.

    Each prior agent's output must arrive as its own block, byte-identical
    across calls - a single block that keeps growing never hits the cache. The
    breakpoint sits only on the last stable block; agent_instructions is a
    separate block after it.
    """
    client = FakeClient(FakeResponse(parsed_output=Sample(answer="x")))
    call_agent(
        "sys",
        ["business brief", "agent 1 output", "agent 2 output"],
        "agent 3 instructions",
        Sample,
        config=config(cache_context=True),
        client=client,
    )

    blocks = client.messages.last_request["messages"][0]["content"]
    assert [block["text"] for block in blocks] == [
        "business brief",
        "agent 1 output",
        "agent 2 output",
        "agent 3 instructions",
    ]
    assert blocks[0].get("cache_control") is None
    assert blocks[1].get("cache_control") is None
    assert blocks[2]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in blocks[3]


def test_no_cache_breakpoint_by_default():
    """Each agent has its own output schema, part of the cache key, so no other
    agent can read the entry: by default no call pays the 1.25x cache write."""
    client = FakeClient(FakeResponse(parsed_output=Sample(answer="x")))
    call_agent("sys", ["brief", "agent 1 output"], "instructions", Sample, config=config(), client=client)
    blocks = client.messages.last_request["messages"][0]["content"]
    assert all("cache_control" not in block for block in blocks)


def test_the_schema_is_sent_as_output_config_and_validated_client_side():
    client = FakeClient(FakeResponse(parsed_output=Sample(answer="x")))
    parsed, _ = call_agent("sys", ["c"], "i", Sample, config=config(), client=client)
    request = client.messages.last_request
    assert "output_format" not in request
    assert request["output_config"]["format"]["type"] == "json_schema"
    assert request["output_config"]["format"]["schema"]["properties"]["answer"]["type"] == "string"
    assert parsed == Sample(answer="x")


def test_a_later_agents_stable_blocks_are_a_prefix_of_the_next_agents():
    """The property the whole cache design depends on: agent N+1's stable
    blocks are exactly agent N's stable blocks, unchanged, plus one more."""
    client = FakeClient(FakeResponse(parsed_output=Sample(answer="x")), FakeResponse(parsed_output=Sample(answer="y")))

    call_agent("sys", ["brief", "agent 1 output"], "agent 2 instructions", Sample, config=config(), client=client)
    first_blocks = [block["text"] for block in client.messages.last_request["messages"][0]["content"]]

    call_agent(
        "sys", ["brief", "agent 1 output", "agent 2 output"], "agent 3 instructions", Sample,
        config=config(), client=client,
    )
    second_blocks = [block["text"] for block in client.messages.last_request["messages"][0]["content"]]

    # Every stable block from the first call reappears, unchanged, at the same
    # position in the second call - that prefix is what the API can serve from
    # cache rather than re-billing.
    assert second_blocks[: len(first_blocks) - 1] == first_blocks[:-1]


def test_max_tokens_is_always_sent():
    """The Messages API requires it, and the OpenAI path never set it."""
    client = FakeClient(FakeResponse(parsed_output=Sample(answer="x")))
    call_agent("sys", ["c"], "i", Sample, config=config(max_tokens=12345), client=client)
    assert client.messages.last_request["max_tokens"] == 12345


def test_no_sampling_parameters_are_sent():
    """temperature, top_p and top_k are rejected with a 400 on Opus 5."""
    client = FakeClient(FakeResponse(parsed_output=Sample(answer="x")))
    call_agent("sys", ["c"], "i", Sample, config=config(), client=client)
    request = client.messages.last_request
    assert not {"temperature", "top_p", "top_k"} & set(request)


def test_fallbacks_are_requested_on_opus_5_when_enabled():
    client = FakeClient(FakeResponse(parsed_output=Sample(answer="x")))
    call_agent(
        "sys", ["c"], "i", Sample,
        config=config(model="claude-opus-5", enable_fallbacks=True),
        client=client,
    )
    request = client.messages.last_request
    assert request["fallbacks"] == "default"
    assert request["betas"] == ["server-side-fallback-2026-07-01"]


def test_schema_too_complex_retries_without_the_grammar():
    """The grammar compiler rejects wide schemas before sampling any tokens.

    The budget is undocumented and not deterministic - the same schema has been
    seen failing on one request and compiling on the next - so this 400 is
    retried with the schema in the prompt rather than surfaced as a dead run.
    """
    client = FakeClient(
        bad_request("Schema is too complex."),
        FakeResponse(content=[FakeTextBlock('Here you go:\n```json\n{"answer": "recovered"}\n```')]),
    )
    parsed, usage = call_agent("sys", ["context"], "instructions", Sample, config=config(), client=client)

    assert parsed.answer == "recovered"
    assert isinstance(usage, AgentUsage)

    first, retry = client.messages.requests
    assert first["output_config"]["format"]["type"] == "json_schema"
    assert "output_config" not in retry


def test_grammar_limit_retry_keeps_the_cache_breakpoint_intact():
    """The schema is appended to the volatile block, never the cached prefix."""
    client = FakeClient(
        bad_request("Grammar compilation timed out."),
        FakeResponse(content=[FakeTextBlock('{"answer": "ok"}')]),
    )
    call_agent("sys", ["stable context"], "volatile instructions", Sample,
               config=config(cache_context=True), client=client)

    blocks = client.messages.last_request["messages"][0]["content"]
    assert blocks[0]["text"] == "stable context"
    assert blocks[0]["cache_control"] == {"type": "ephemeral"}
    assert blocks[1]["text"].startswith("volatile instructions")
    assert "JSON Schema" in blocks[1]["text"]
    assert "cache_control" not in blocks[1]


def test_other_bad_requests_are_not_retried():
    client = FakeClient(bad_request("max_tokens: must be greater than 0"))
    with pytest.raises(AgentProviderError) as excinfo:
        call_agent("sys", ["c"], "i", Sample, config=config(), client=client)
    assert len(client.messages.requests) == 1
    # Classified at the boundary, with the SDK error kept as the cause.
    assert excinfo.value.kind == "bad_request"
    assert excinfo.value.retryable is False
    assert isinstance(excinfo.value.__cause__, anthropic.BadRequestError)


def test_unparseable_retry_reports_the_schema_as_the_cause():
    client = FakeClient(
        bad_request("Schema is too complex."),
        FakeResponse(content=[FakeTextBlock("I cannot produce that.")]),
    )
    with pytest.raises(AgentSchemaTooComplexError) as excinfo:
        call_agent("sys", ["c"], "i", Sample, config=config(), client=client)
    assert "list-valued fields" in str(excinfo.value)
    assert excinfo.value.partial_output == "I cannot produce that."


def test_cost_uses_cache_aware_rates():
    """Cache reads bill at ~0.1x input and writes at ~1.25x, so cost cannot be
    derived from raw token counts."""
    usage = AgentUsage(
        model="claude-opus-5",
        input_tokens=1_000_000,
        output_tokens=0,
        cache_creation_input_tokens=0,
        cache_read_input_tokens=0,
        latency_seconds=1.0,
    )
    assert usage.cost_usd == pytest.approx(5.0)

    cached = AgentUsage(
        model="claude-opus-5",
        input_tokens=0,
        output_tokens=0,
        cache_creation_input_tokens=0,
        cache_read_input_tokens=1_000_000,
        latency_seconds=1.0,
    )
    assert cached.cost_usd == pytest.approx(0.5)


def test_estimate_tokens_is_roughly_chars_over_four():
    assert estimate_tokens("a" * 400) == 100
    assert estimate_tokens("") == 0


def test_context_budget_rejects_a_request_that_will_not_fit_before_sending():
    """H7: a request estimated to overflow the model's context window should
    fail fast with an actionable message, not spend a request on a 400 the
    model never got to respond to."""
    client = FakeClient(FakeResponse(parsed_output=Sample(answer="x")))
    # Haiku 4.5's context window is 200K tokens; ~4M characters of stable
    # context alone (~1M estimated tokens) cannot fit regardless of instructions.
    huge_block = "x" * 4_000_000
    with pytest.raises(AgentContextBudgetError) as excinfo:
        call_agent(
            "sys", [huge_block], "instructions", Sample,
            config=config(model="claude-haiku-4-5"), client=client,
        )
    assert "context window" in str(excinfo.value)
    assert client.messages.last_request is None


def test_context_budget_allows_a_normally_sized_request_through():
    client = FakeClient(FakeResponse(parsed_output=Sample(answer="x")))
    parsed, _usage = call_agent(
        "sys", ["a reasonably sized business brief and prior agent output"], "instructions", Sample,
        config=config(model="claude-haiku-4-5"), client=client,
    )
    assert parsed.answer == "x"
    assert client.messages.last_request is not None


def test_context_budget_check_is_skipped_for_an_unrecognized_model():
    """A model_option lookup miss must not block the request - the budget
    check is a helpful pre-flight, not a gate on which models can be used."""
    client = FakeClient(FakeResponse(parsed_output=Sample(answer="x")))
    parsed, _usage = call_agent(
        "sys", ["context"], "instructions", Sample,
        config=config(model="some-future-model-not-in-MODEL_OPTIONS"), client=client,
    )
    assert parsed.answer == "x"


# --- Provider errors are classified at the boundary (HARNESS_ENGINEERING_PLAN.md F3) ---

_REQUEST = httpx.Request("POST", "https://api.anthropic.com/v1/messages")


def status_error(error_type, status: int, message: str = "nope"):
    return error_type(
        message,
        response=httpx.Response(status, request=_REQUEST, headers={"request-id": "req_test123"}),
        body={"type": "error", "error": {"type": "x", "message": message}},
    )


@pytest.mark.parametrize(
    ("exc", "kind", "retryable"),
    [
        (lambda: status_error(anthropic.AuthenticationError, 401), "auth", False),
        (lambda: status_error(anthropic.PermissionDeniedError, 403), "permission", False),
        (lambda: status_error(anthropic.NotFoundError, 404), "not_found", False),
        (lambda: status_error(anthropic.RateLimitError, 429), "rate_limit", True),
        (lambda: status_error(anthropic.InternalServerError, 500), "server", True),
        (lambda: status_error(anthropic.OverloadedError, 529), "overloaded", True),
        (lambda: anthropic.APIConnectionError(request=_REQUEST), "connection", True),
        (lambda: anthropic.APITimeoutError(request=_REQUEST), "timeout", True),
    ],
)
def test_sdk_errors_become_classified_provider_errors(exc, kind, retryable):
    client = FakeClient(exc())
    with pytest.raises(AgentProviderError) as excinfo:
        call_agent("sys", ["c"], "i", Sample, config=config(), client=client)
    assert excinfo.value.kind == kind
    assert excinfo.value.retryable is retryable
    # Still an AgentCallError, so the workflow's checkpoint/logging path and
    # the API's error handler both see it without a new except clause.
    assert isinstance(excinfo.value, AgentCallError)


class BrokenStream(FakeStream):
    """A stream that opened, then broke: the transport's error, not the SDK's."""

    def __init__(self, error: Exception) -> None:
        super().__init__(None)
        self.error = error

    def get_final_message(self):
        raise self.error


def test_a_stream_that_breaks_after_it_started_is_sent_again():
    """The SDK retries only the request that opens a stream; a stream cut
    mid-answer used to end the whole run with a bare httpx error."""
    done = FakeResponse(parsed_output=Sample(answer="framed"))
    client = FakeClient(done)
    outcomes = iter([BrokenStream(httpx.RemoteProtocolError("peer closed connection")), FakeStream(done)])
    client.messages.stream = lambda **kwargs: next(outcomes)
    parsed, _ = call_agent("sys", ["c"], "i", Sample, config=config(), client=client)
    assert parsed.answer == "framed"


@pytest.mark.parametrize("error, kind", [(httpx.RemoteProtocolError("peer closed connection"), "connection"),
                                         (httpx.ReadTimeout("The read operation timed out"), "timeout")])
def test_a_stream_that_keeps_breaking_is_a_retryable_provider_error(error, kind):
    client = FakeClient(FakeResponse(parsed_output=Sample(answer="framed")))
    calls = []
    client.messages.stream = lambda **kwargs: calls.append(1) or BrokenStream(error)
    with pytest.raises(AgentProviderError) as excinfo:
        call_agent("sys", ["c"], "i", Sample, config=config(), client=client)
    assert (excinfo.value.kind, excinfo.value.retryable) == (kind, True)
    assert len(calls) == 1 + STREAM_RETRIES


def test_provider_error_keeps_the_request_id_for_support():
    client = FakeClient(status_error(anthropic.RateLimitError, 429))
    with pytest.raises(AgentProviderError) as excinfo:
        call_agent("sys", ["c"], "i", Sample, config=config(), client=client)
    assert excinfo.value.request_id == "req_test123"


def test_a_provider_error_on_the_grammar_retry_is_classified_too():
    client = FakeClient(bad_request("Schema is too complex."), status_error(anthropic.RateLimitError, 429))
    with pytest.raises(AgentProviderError) as excinfo:
        call_agent("sys", ["c"], "i", Sample, config=config(), client=client)
    assert excinfo.value.kind == "rate_limit"


# --- Run budget (HARNESS_ENGINEERING_PLAN.md F2) ---


def test_call_over_the_remaining_run_budget_is_not_sent():
    client = FakeClient(FakeResponse(parsed_output=Sample(answer="x")))
    # Opus 5 output is $25/MTok, so 4,096 max_tokens alone can cost ~$0.10.
    tight = config(model="claude-opus-5", max_run_cost_usd=10.0, run_budget_remaining_usd=0.05)
    with pytest.raises(RunBudgetExceededError) as excinfo:
        call_agent("sys", ["c"], "i", Sample, config=tight, client=client)
    assert client.messages.requests == []
    assert excinfo.value.cap_usd == 10.0
    assert excinfo.value.spent_usd == pytest.approx(9.95)
    assert "MAX_RUN_COST_USD" in str(excinfo.value)


def test_call_within_the_remaining_run_budget_is_sent():
    client = FakeClient(FakeResponse(parsed_output=Sample(answer="x")))
    roomy = config(model="claude-opus-5", max_run_cost_usd=10.0, run_budget_remaining_usd=5.0)
    parsed, _ = call_agent("sys", ["c"], "i", Sample, config=roomy, client=client)
    assert parsed.answer == "x"
    assert len(client.messages.requests) == 1


def test_no_remaining_budget_set_means_no_check():
    """Outside a workflow run (e.g. the eval judge's single call) there is no
    run to charge against."""
    client = FakeClient(FakeResponse(parsed_output=Sample(answer="x")))
    call_agent("sys", ["c"], "i", Sample, config=config(run_budget_remaining_usd=None), client=client)
    assert len(client.messages.requests) == 1


# --- Model table (HARNESS_ENGINEERING_PLAN.md F10) ---


def test_haiku_5_5_is_billed_at_the_long_prompt_rate_above_100k_tokens():
    short = AgentUsage(model="claude-haiku-5-5", input_tokens=100_000, output_tokens=1_000_000,
                       cache_creation_input_tokens=0, cache_read_input_tokens=0, latency_seconds=0)
    long = AgentUsage(model="claude-haiku-5-5", input_tokens=100_001, output_tokens=1_000_000,
                      cache_creation_input_tokens=0, cache_read_input_tokens=0, latency_seconds=0)
    assert short.cost_usd == pytest.approx(0.01 + 0.50)
    assert long.cost_usd == pytest.approx(100_001 * 0.50 / 1_000_000 + 2.50)


def test_a_dated_snapshot_id_is_priced_as_its_model():
    from core.config import model_option

    assert model_option("claude-haiku-5-5-20261001").model_id == "claude-haiku-5-5"
    assert model_option("claude-opus-5-5").model_id == "claude-opus-5-5"
    assert model_option("claude-opus-5-20260101").model_id == "claude-opus-5"
    assert model_option("gpt-unknown") is None


# --- Truncation: classified at the boundary and retried once with more room ---


def test_a_truncated_response_is_retried_once_with_double_max_tokens():
    client = FakeClient(
        FakeResponse(stop_reason="max_tokens", content=[FakeTextBlock('{"answer": "ha')],
                     usage=FakeUsage(input_tokens=100, output_tokens=4096)),
        FakeResponse(parsed_output=Sample(answer="whole"), usage=FakeUsage(input_tokens=100, output_tokens=5000)),
    )
    parsed, usage = call_agent("sys", ["c"], "i", Sample, config=config(), client=client)
    assert parsed.answer == "whole"
    assert [r["max_tokens"] for r in client.messages.requests] == [4096, 8192]
    assert usage.output_tokens == 4096 + 5000  # both attempts are reported


def test_json_cut_off_is_a_truncation_not_a_raw_validation_error():
    client = FakeClient(FakeResponse(content=[FakeTextBlock('{"answer": "cut off mid')]))
    with pytest.raises(AgentTruncationError) as excinfo:
        call_agent("sys", ["c"], "i", Sample, config=config(max_tokens=64000), client=client)
    assert "cut off" in str(excinfo.value)
    assert len(client.messages.requests) == 1  # already at the ceiling: no retry


def test_other_client_side_validation_failures_are_schema_errors_with_their_cost():
    client = FakeClient(FakeResponse(content=[FakeTextBlock('{"wrong": 1}')],
                                     usage=FakeUsage(input_tokens=100, output_tokens=50)))
    with pytest.raises(AgentSchemaError) as excinfo:
        call_agent("sys", ["c"], "i", Sample, config=config(), client=client)
    assert excinfo.value.usage.output_tokens == 50


def test_a_refusal_carries_what_the_call_cost():
    client = FakeClient(FakeResponse(stop_reason="refusal", stop_details=FakeStopDetails("cyber"),
                                     usage=FakeUsage(input_tokens=1000, output_tokens=10)))
    with pytest.raises(AgentRefusalError) as excinfo:
        call_agent("sys", ["c"], "i", Sample, config=config(), client=client)
    assert excinfo.value.usage.input_tokens == 1000


def test_a_failed_truncation_retry_carries_both_attempts_cost():
    """The first, discarded attempt was paid for: before this, its tokens were
    missing from the run's spend and from the budget caps."""
    client = FakeClient(
        FakeResponse(stop_reason="max_tokens", content=[FakeTextBlock('{"answer": "ha')],
                     usage=FakeUsage(input_tokens=100, output_tokens=4096)),
        FakeResponse(stop_reason="max_tokens", content=[FakeTextBlock('{"answer": "hal')],
                     usage=FakeUsage(input_tokens=100, output_tokens=8192)),
    )
    with pytest.raises(AgentTruncationError) as excinfo:
        call_agent("sys", ["c"], "i", Sample, config=config(), client=client)
    assert excinfo.value.usage.output_tokens == 4096 + 8192


def test_default_max_tokens_leaves_room_for_thinking():
    from core.config import DEFAULT_MAX_TOKENS
    from utils.llm_client import TRUNCATION_RETRY_CEILING

    assert DEFAULT_MAX_TOKENS >= 32000
    assert TRUNCATION_RETRY_CEILING >= 2 * DEFAULT_MAX_TOKENS


def test_fallbacks_are_requested_on_the_current_opus_and_sonnet():
    for model in ("claude-opus-5-5", "claude-sonnet-5-5"):
        client = FakeClient(FakeResponse(parsed_output=Sample(answer="x")))
        call_agent("sys", ["c"], "i", Sample, config=config(model=model, enable_fallbacks=True), client=client)
        assert client.messages.last_request["fallbacks"] == "default"

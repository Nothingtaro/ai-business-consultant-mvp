from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path

from dotenv import load_dotenv


DEFAULT_MODEL = "claude-opus-5"
DEFAULT_PROMPTS_DIR = Path("prompts")
DEFAULT_KNOWLEDGE_DIR = Path("knowledge")
ENV_FILE = Path(".env")

# max_tokens is required by the Messages API and caps thinking and response
# text *together*. Sized generously: a truncated response is a truncated JSON
# object, which is a failed agent, not a shorter one, and its retry pays for the
# discarded attempt. At 16K a Sonnet 5.5 full run truncated 4 of its 16 calls.
# Agent calls stream (utils/llm_client.py::_send), so this is not bound by the
# SDK's non-streaming envelope. Only tokens generated are billed; the run-budget
# check does price the full ceiling as the worst case.
DEFAULT_MAX_TOKENS = 32000

# Server-side refusal fallbacks. Opus 5's safety classifiers can decline a
# request with a plain HTTP 200 and stop_reason "refusal"; with this on, the API
# re-serves the request on the recommended fallback model inside the same call
# instead of handing back a dead run. Business-consulting prompts are unlikely
# to trip the classifiers, but the guard costs one parameter.
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# "default" routes by refusal category, so no fallback model list is kept here.
FALLBACK_MODELS = frozenset({"claude-opus-5", "claude-opus-5-5", "claude-sonnet-5-5"})

# Hard ceiling on what one run may spend, in US dollars, checked before every
# model call (HARNESS_ENGINEERING_PLAN.md finding F2). The number of calls per
# run is already bounded by the pipeline's shape (12 steps + at most 2
# revisions); what was unbounded is the size of each call. Sized above a
# normal run on the most expensive model in MODEL_OPTIONS (~$4 on Opus 5,
# uncached) so it only stops runs that have gone wrong. A run stopped by the
# cap keeps its checkpoint: raise MAX_RUN_COST_USD and run again to resume.
# Set MAX_RUN_COST_USD=0 to turn the cap off.
DEFAULT_MAX_RUN_COST_USD = 10.0


@dataclass(frozen=True)
class ModelOption:
    """One entry in the UI model picker.

    Prices are US dollars per million tokens. `intro_*` is a promotional rate
    that lapses on `intro_until`, so the cost readout stays correct on its own
    rather than quietly overstating spend after the promo ends.
    """

    model_id: str
    label: str
    input_per_mtok: float
    output_per_mtok: float
    context_window: int
    max_output_tokens: int
    intro_input_per_mtok: float | None = None
    intro_output_per_mtok: float | None = None
    intro_until: date | None = None
    # Tiered pricing: a request whose prompt exceeds `long_prompt_threshold`
    # input tokens is billed at the long-prompt rates for the whole request.
    long_prompt_threshold: int | None = None
    long_input_per_mtok: float | None = None
    long_output_per_mtok: float | None = None

    def rates(self, on: date | None = None, prompt_tokens: int = 0) -> tuple[float, float]:
        if (
            self.long_prompt_threshold is not None
            and prompt_tokens > self.long_prompt_threshold
            and self.long_input_per_mtok is not None
            and self.long_output_per_mtok is not None
        ):
            return self.long_input_per_mtok, self.long_output_per_mtok
        today = on or date.today()
        if self.intro_until and today <= self.intro_until and self.intro_input_per_mtok is not None:
            return self.intro_input_per_mtok, self.intro_output_per_mtok or self.output_per_mtok
        return self.input_per_mtok, self.output_per_mtok


# One model per run, never one per agent: prompt caches are model-scoped, so
# routing the cheap formatting steps to a cheaper model would look like a saving
# and silently destroy the cache every other agent reads from. See README.
# Prices as listed in Anthropic's model reference (cached 2026-11-03); check
# https://www.anthropic.com/pricing before relying on a cost readout.
MODEL_OPTIONS: tuple[ModelOption, ...] = (
    ModelOption(
        model_id="claude-haiku-5-5",
        label="Claude Haiku 5.5",
        input_per_mtok=0.10,
        output_per_mtok=0.50,
        context_window=1_000_000,
        max_output_tokens=128_000,
        long_prompt_threshold=100_000,
        long_input_per_mtok=0.50,
        long_output_per_mtok=2.50,
    ),
    ModelOption(
        model_id="claude-sonnet-5-5",
        label="Claude Sonnet 5.5",
        input_per_mtok=2.0,
        output_per_mtok=10.0,
        context_window=1_000_000,
        max_output_tokens=128_000,
    ),
    ModelOption(
        model_id="claude-opus-5-5",
        label="Claude Opus 5.5",
        input_per_mtok=4.0,
        output_per_mtok=20.0,
        context_window=1_000_000,
        max_output_tokens=128_000,
    ),
    ModelOption(
        model_id="claude-opus-5",
        label="Claude Opus 5",
        input_per_mtok=5.0,
        output_per_mtok=25.0,
        context_window=1_000_000,
        max_output_tokens=128_000,
    ),
    ModelOption(
        model_id="claude-sonnet-5",
        label="Claude Sonnet 5",
        input_per_mtok=2.0,
        output_per_mtok=10.0,
        context_window=1_000_000,
        max_output_tokens=128_000,
    ),
    ModelOption(
        model_id="claude-haiku-4-5",
        label="Claude Haiku 4.5",
        input_per_mtok=1.0,
        output_per_mtok=5.0,
        # The reason the UI warns when Haiku is selected: a ten-agent run
        # accumulates every prior output, and 200K is a fifth of the room the
        # other two have.
        context_window=200_000,
        max_output_tokens=64_000,
    ),
)

MODEL_OPTIONS_BY_ID = {option.model_id: option for option in MODEL_OPTIONS}


def model_option(model_id: str) -> ModelOption | None:
    """The priced option for `model_id`. Also matches a dated snapshot id the
    API may report back (`claude-haiku-5-5-20261001` -> `claude-haiku-5-5`), so
    a response's own `model` field never silently prices a call at $0."""
    clean = model_id.strip()
    exact = MODEL_OPTIONS_BY_ID.get(clean)
    if exact is not None:
        return exact
    prefixed = [option for option in MODEL_OPTIONS if clean.startswith(option.model_id + "-")]
    return max(prefixed, key=lambda option: len(option.model_id), default=None)


@dataclass(frozen=True)
class AppConfig:
    # Out of repr, so a config that reaches a log line or a traceback's
    # locals does not carry the key.
    api_key: str = field(repr=False)
    model: str = DEFAULT_MODEL
    prompts_dir: Path = DEFAULT_PROMPTS_DIR
    max_tokens: int = DEFAULT_MAX_TOKENS
    enable_fallbacks: bool = True
    # None means no cap.
    max_run_cost_usd: float | None = DEFAULT_MAX_RUN_COST_USD
    # Set per step by core/workflow.py (cap minus what the run already spent);
    # read by utils/llm_client.py::call_agent before it sends a request. None
    # outside a workflow run, e.g. the eval judge's single call.
    run_budget_remaining_usd: float | None = None
    # Methodology knowledge base (knowledge/): standards go to every agent;
    # `playbook` names the archetype playbook for this run, set by
    # core/orchestrator.py from the routing decision. Reference text only -
    # it never changes a limit or a guard.
    knowledge_dir: Path = DEFAULT_KNOWLEDGE_DIR
    playbook: str | None = None
    # Prompt-cache breakpoint on the shared context. Off: every agent has its
    # own output schema, which is part of the cache key, so no other agent reads
    # the entry and each call paid the 1.25x write for nothing (AUDIT_FINDINGS.md
    # C1). ANTHROPIC_CACHE_CONTEXT=1 turns it back on for experiments.
    cache_context: bool = False
    # Direction the user added while the run was going (api/main.py steer
    # endpoint). Set per layer by the orchestrator, appended to each agent's
    # instructions by utils/llm_client.py. Not part of the manifest: it adds
    # to the brief for steps not yet run, it does not change finished ones.
    steering: tuple[str, ...] = ()

    @classmethod
    def from_env(cls) -> "AppConfig":
        load_dotenv(dotenv_path=ENV_FILE)
        return cls(
            api_key=os.getenv("ANTHROPIC_API_KEY", "").strip(),
            model=os.getenv("ANTHROPIC_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL,
            prompts_dir=Path(os.getenv("PROMPTS_DIR", str(DEFAULT_PROMPTS_DIR)).strip() or DEFAULT_PROMPTS_DIR),
            knowledge_dir=Path(os.getenv("KNOWLEDGE_DIR", str(DEFAULT_KNOWLEDGE_DIR)).strip() or DEFAULT_KNOWLEDGE_DIR),
            max_tokens=_int_from_env("ANTHROPIC_MAX_TOKENS", DEFAULT_MAX_TOKENS),
            enable_fallbacks=_bool_from_env("ANTHROPIC_FALLBACKS", True),
            max_run_cost_usd=_budget_from_env("MAX_RUN_COST_USD", DEFAULT_MAX_RUN_COST_USD),
            cache_context=_bool_from_env("ANTHROPIC_CACHE_CONTEXT", False),
        )

    @property
    def has_api_key(self) -> bool:
        return bool(self.api_key)

    @property
    def missing_api_key_message(self) -> str:
        return (
            "Missing Anthropic API key. Create a `.env` file from `.env.example`, "
            "then set `ANTHROPIC_API_KEY` before running a live analysis. "
            "Demo mode replays stored runs and needs no key."
        )

    @property
    def uses_fallbacks(self) -> bool:
        return self.enable_fallbacks and self.model in FALLBACK_MODELS

    @property
    def option(self) -> ModelOption | None:
        return model_option(self.model)

    def with_model(self, model: str) -> "AppConfig":
        return replace(self, model=model.strip() or self.model)

    def with_api_key(self, api_key: str) -> "AppConfig":
        """Used by the deployed app, where a visitor can paste their own key."""
        return replace(self, api_key=api_key.strip())

    def with_run_budget_remaining(self, spent_usd: float) -> "AppConfig":
        """The config one workflow step runs with: same settings, plus how much
        of the run's cap is left for this step's call."""
        if self.max_run_cost_usd is None:
            return self
        return replace(self, run_budget_remaining_usd=self.max_run_cost_usd - spent_usd)


def _int_from_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _bool_from_env(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw not in {"0", "false", "no", "off"}


def budget_from_env(name: str, default: float | None) -> float | None:
    """A USD cap from the environment: unset keeps `default`, 0 disables it,
    a negative or unreadable value keeps `default`."""
    return _budget_from_env(name, default)


def _budget_from_env(name: str, default: float | None) -> float | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    if value == 0:
        return None
    return value if value > 0 else default

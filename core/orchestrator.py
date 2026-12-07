"""Architecture v2: route a request, plan the agents it needs, run them as a
dependency graph.

Three parts, only the first of which involves a model:

    route      core/router.py: the model proposes a RoutingDecision.
    plan       `plan_execution`: deterministic. Per-intent whitelists, rule-based
               additions (diagnostic -> root cause, economics -> engines, data ->
               data analyst), confidence escalation, transitive `requires`, and
               topological layers. Same inputs, same plan, testable offline.
    execute    `run_orchestrated`: runs each layer's steps in parallel threads,
               checkpoints after every layer, enforces the run's cost cap, and
               runs the critic's bounded memo revision before the deck is
               written, so the deck is built once, from the final memo.

The v1 fixed chain (`core/workflow.py::run_consulting_workflow`) is untouched
and remains the A/B reference. Every agent here is read-only, so a routing
mistake costs quality or money, never a side effect; that is why the model may
choose the path without an approval gate.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace

import pandas as pd

from agents import (
    advisor,
    analysis_planner,
    analytics_planner,
    capacity_modeler,
    conversationalist,
    critic,
    data_analyst,
    deck_outline_writer,
    experiment_designer,
    financial_analyst,
    hypothesis_generator,
    insight_synthesizer,
    issue_tree_builder,
    memo_writer,
    options_evaluator,
    problem_framer,
    root_cause_analyst,
    web_researcher,
)
from core import workflow as v1
from core.config import AppConfig
from core.manifest import build_manifest, resume_mismatches
from core.numeric_audit import audit_prose_numbers
from core.step_summary import step_summary
from core.router import route_request
from core.run_state import RunState, delete_run_state, load_run_state, new_run_id, save_run_state
from core.schemas import (
    AdvisorAnswer,
    AgentResult,
    AnalysisResult,
    ClarifyingQuestion,
    BusinessProblemInput,
    ConversationReply,
    CriticOutput,
    DataInsightOutput,
    DataProfile,
    ExecutionMode,
    ExecutionPlan,
    ExecutiveMemoOutput,
    FinalConsultingReport,
    OptionsEvaluationOutput,
    RootCauseOutput,
    RoutingDecision,
    RunUsage,
    StepUsage,
    WebResearchOutput,
)
from utils.app_logging import get_app_logger
from utils.llm_client import AgentCallError, AgentUsage, RunBudgetExceededError


class RunNeedsInputError(Exception):
    """The run paused after routing to ask the user first (the pre-flight).

    Raised before any agent runs, so only the routing call has been paid for.
    `questions` are the router's clarifying questions (possibly none);
    `needs_approval` is set for a full engagement, the expensive route, so the
    user sees the plan and its estimate before paying for it. The caller
    continues with `run_orchestrated(decision=..., preflight=False)` and the
    answers added to the brief, so the router is not called again.
    """

    def __init__(self, plan: ExecutionPlan, questions: list[ClarifyingQuestion], needs_approval: bool):
        self.plan = plan
        self.questions = questions
        self.needs_approval = needs_approval
        super().__init__("The run is waiting for the user before it starts.")


# Questions are worth a pause only before an analysis; a direct answer or a
# chat reply is faster to correct after the fact than to ask about first.
_ASKING_INTENTS = frozenset({"problem_solving", "complex_problem"})
MAX_QUESTIONS = 3
MAX_OPTIONS = 4


def preflight(plan: ExecutionPlan, *, allow_questions: bool) -> tuple[list[ClarifyingQuestion], bool]:
    """What to ask before a routed run starts: the router's questions, capped
    and cleaned in code, and whether the plan is a full engagement that needs
    the user's go-ahead. Deterministic; the router only proposes questions."""
    decision = plan.decision
    questions: list[ClarifyingQuestion] = []
    if allow_questions and decision is not None and decision.intent in _ASKING_INTENTS and plan.mode != "single":
        for item in decision.clarification.questions:
            text = " ".join(item.question.split())
            options = list(dict.fromkeys(" ".join(o.split()) for o in item.options if o.strip()))[:MAX_OPTIONS]
            if text:
                questions.append(item.model_copy(update={"question": text, "options": options}))
            if len(questions) == MAX_QUESTIONS:
                break
    return questions, plan.mode == "full"


class RunCancelledError(Exception):
    """The person who started the run asked it to stop.

    Raised at a safe point (before routing, before a layer, before a step
    starts, before the revision), never mid-call: the model call in flight
    finishes and its result is checkpointed, so the same run_id resumes from
    where it stopped and nothing paid for is lost.
    """

    def __init__(self, run_id: str, completed: list[str]):
        self.run_id = run_id
        self.completed = completed
        super().__init__(f"Run {run_id} was stopped after {len(completed)} step(s).")


@dataclass(frozen=True)
class StepSpec:
    key: str
    title: str
    runner: Callable
    # Hard dependencies: the step cannot produce a meaningful result without
    # these, so planning adds them transitively.
    requires: tuple[str, ...] = ()
    # Context: which earlier results the step's prompt sees, if they ran.
    # None means every completed result. A step also waits for any planned
    # step it reads.
    reads: tuple[str, ...] | None = ()
    needs_dataframe: bool = False
    prompt_files: tuple[str, ...] = ()


_ENGINES = ("financial_assumptions", "capacity_model", "experiment_design")

# What the advisor sees when the request follows earlier analysis in a chat
# thread: the argument (framing, diagnosis, synthesis, options, memo) and the
# engine-computed numbers. On a fresh question none of these exist, so the
# advisor's context is unchanged.
FOLLOW_UP_CONTEXT: tuple[str, ...] = (
    "web_research", "problem_framing", "root_cause", "data_analyst", "insight_synthesis",
    "financial_assumptions", "options_evaluation", "executive_memo",
)

STEP_REGISTRY: dict[str, StepSpec] = {
    spec.key: spec
    for spec in (
        # In a chat follow-up the advisor answers from the thread's earlier
        # analysis, so it reads the results that carry the argument and numbers.
        # Not consulting at all: greetings, thanks, questions about the
        # assistant, off-topic requests. A plain reply, no analysis context.
        StepSpec("conversation", "Reply", conversationalist.run, prompt_files=("conversation",)),
        StepSpec("advisor", "Direct Answer", advisor.run, reads=FOLLOW_UP_CONTEXT, prompt_files=("advisor",)),
        StepSpec(
            "data_analyst", "Data Analysis", data_analyst.run, needs_dataframe=True,
            prompt_files=("data_analyst_choice", "data_analyst"),
        ),
        # Opt-in per run (public web, extra cost): never chosen by the router.
        StepSpec("web_research", "Web Research", web_researcher.run, prompt_files=("web_research", "web_research_brief")),
        StepSpec("problem_framing", "Decision Question", problem_framer.run, prompt_files=("problem_framing",)),
        StepSpec(
            "root_cause", "Root Cause Analysis", root_cause_analyst.run,
            requires=("problem_framing",), reads=("problem_framing", "data_analyst", "web_research"),
            prompt_files=("root_cause",),
        ),
        StepSpec(
            "issue_tree", "MECE Issue Tree", issue_tree_builder.run,
            requires=("problem_framing",), reads=("problem_framing", "root_cause"),
            prompt_files=("issue_tree",),
        ),
        StepSpec(
            "hypotheses", "Key Hypotheses", hypothesis_generator.run,
            requires=("problem_framing",), reads=("problem_framing", "issue_tree", "root_cause", "data_analyst"),
            prompt_files=("hypotheses",),
        ),
        StepSpec(
            "analytics_plan", "Analytics Plan", analytics_planner.run,
            requires=("hypotheses",), reads=("problem_framing", "hypotheses"),
            prompt_files=("analytics_planner",),
        ),
        StepSpec(
            "analysis_plan", "Analysis Plan", analysis_planner.run,
            requires=("hypotheses",), reads=("problem_framing", "issue_tree", "hypotheses"),
            prompt_files=("analysis_plan",),
        ),
        StepSpec(
            "financial_assumptions", "Financial Assumption Table", financial_analyst.run,
            requires=("problem_framing",), reads=("problem_framing", "web_research"),
            prompt_files=("financial_assumptions",),
        ),
        StepSpec(
            "capacity_model", "Support Capacity Model", capacity_modeler.run,
            requires=("problem_framing",), reads=("problem_framing", "financial_assumptions"),
            prompt_files=("capacity_model",),
        ),
        StepSpec(
            # experiment_designer reads capacity_model's computed ceiling in code.
            "experiment_design", "Pilot Design", experiment_designer.run,
            requires=("capacity_model",), reads=("problem_framing", "financial_assumptions", "capacity_model"),
            prompt_files=("experiment_design",),
        ),
        StepSpec(
            "insight_synthesis", "Insight Synthesis", insight_synthesizer.run,
            requires=("problem_framing",),
            reads=("problem_framing", "root_cause", "hypotheses", "analytics_plan", "analysis_plan",
                   *_ENGINES, "data_analyst", "web_research"),
            prompt_files=("insight_synthesizer",),
        ),
        StepSpec(
            "options_evaluation", "Options Evaluation", options_evaluator.run,
            requires=("problem_framing",),
            reads=("problem_framing", "root_cause", "insight_synthesis", *_ENGINES, "web_research"),
            prompt_files=("options_evaluation",),
        ),
        StepSpec(
            "executive_memo", "Executive Memo", memo_writer.run,
            requires=("problem_framing",),
            reads=("problem_framing", "issue_tree", "hypotheses", "root_cause", "insight_synthesis",
                   "options_evaluation", *_ENGINES, "data_analyst", "web_research"),
            prompt_files=("executive_memo",),
        ),
        StepSpec(
            # Written once, after the critic and its memo revision: from the
            # final memo and with the review, so the deck resolves or names the
            # critic's gaps instead of restating figures it flagged. A deck
            # written before the review was thrown away on every run.
            "deck_outline", "Executive Deck Storyline", deck_outline_writer.run,
            requires=("executive_memo",),
            reads=("problem_framing", "issue_tree", "hypotheses", "root_cause", "insight_synthesis",
                   "options_evaluation", *_ENGINES, "data_analyst", "executive_memo", "critic"),
            prompt_files=("deck_outline",),
        ),
        StepSpec(
            # Reviews the analysis and the memo: everything but the deck.
            "critic", "Critic Review", critic.run, requires=("executive_memo",),
            reads=("web_research", "data_analyst", "problem_framing", "root_cause", "issue_tree", "hypotheses",
                   "analytics_plan", "analysis_plan", *_ENGINES, "insight_synthesis", "options_evaluation",
                   "executive_memo"),
            prompt_files=("critic",),
        ),
    )
}

# Canonical order: the tie-break inside a layer and the order results are
# stored in, so the same plan always produces the same report layout.
CANONICAL_ORDER: tuple[str, ...] = tuple(STEP_REGISTRY)

V2_PROMPT_FILES: tuple[str, ...] = (
    "router",
    "router_task",
    *sorted({name for spec in STEP_REGISTRY.values() for name in spec.prompt_files}),
)

FULL_STEPS: tuple[str, ...] = (
    "problem_framing", "issue_tree", "hypotheses", "analytics_plan", "analysis_plan",
    *_ENGINES, "insight_synthesis", "options_evaluation", "executive_memo", "deck_outline", "critic",
)

# What the router may ask for, per intent. Anything else it names is dropped.
_NOT_ANALYSIS = {"conversation", "advisor"}

INTENT_WHITELIST: dict[str, frozenset[str]] = {
    "conversation": frozenset({"conversation"}),
    "general_question": frozenset({"advisor"}),
    "data_analysis": frozenset({"data_analyst", "problem_framing", "insight_synthesis"}),
    "report_design": frozenset({"problem_framing", "options_evaluation", "executive_memo", "deck_outline", "critic"}),
    "problem_solving": frozenset(set(CANONICAL_ORDER) - _NOT_ANALYSIS),
    "complex_problem": frozenset(set(CANONICAL_ORDER) - _NOT_ANALYSIS),
}

# What each intent runs before the router's extra capabilities are added.
INTENT_DEFAULTS: dict[str, tuple[str, ...]] = {
    "conversation": ("conversation",),
    "general_question": ("advisor",),
    "data_analysis": ("data_analyst",),
    "report_design": ("executive_memo", "deck_outline"),  # the deck only when slides are asked for (below)
    "problem_solving": ("problem_framing", "issue_tree", "hypotheses", "insight_synthesis",
                        "options_evaluation", "executive_memo"),
    "complex_problem": FULL_STEPS,
}

INTENT_MODE: dict[str, ExecutionMode] = {
    "conversation": "single",
    "general_question": "single",
    "data_analysis": "single",
    "report_design": "selective",
    "problem_solving": "selective",
    "complex_problem": "full",
}

# Low confidence moves one level up: running too much costs money, running too
# little costs the answer. A conversation never escalates: "hi" is short and
# often rated low confidence, and must not start an analysis.
_ESCALATE = {"general_question": "problem_solving", "data_analysis": "problem_solving",
             "report_design": "problem_solving", "problem_solving": "complex_problem"}

USER_MODES = ("auto", "quick", "focused", "full")


def plan_execution(
    decision: RoutingDecision | None,
    *,
    has_data: bool,
    existing_keys: set[str] | frozenset[str] = frozenset(),
    user_mode: str = "auto",
    web_research: bool = False,
) -> ExecutionPlan:
    """Turn a routing decision (or a user-chosen mode) into the steps to run.

    Deterministic and offline: every rule here is covered by
    tests/test_orchestrator.py. `existing_keys` are results already available
    (an earlier report in the session), which satisfy dependencies without
    re-running them.
    """
    notes: list[str] = []
    source = "router"

    if user_mode != "auto" or decision is None:
        source = "user" if user_mode != "auto" else "fallback"
        intent = {"quick": "general_question", "focused": "problem_solving", "full": "complex_problem"}.get(
            user_mode, "complex_problem"
        )
        if decision is None and user_mode == "auto":
            notes.append("No routing decision was available; ran the full workflow.")
        if user_mode == "quick" and has_data:
            intent = "data_analysis"
        is_diagnostic = bool(decision and decision.is_diagnostic)
        needs_economics = bool(decision and decision.needs_economics)
        requested: list[str] = []
    else:
        intent = decision.intent
        is_diagnostic = decision.is_diagnostic
        needs_economics = decision.needs_economics
        requested = list(decision.capabilities)
        if decision.confidence == "low" and intent in _ESCALATE:
            notes.append(f"Router confidence was low; escalated '{intent}' to '{_ESCALATE[intent]}'.")
            intent = _ESCALATE[intent]

    if intent == "data_analysis" and not has_data:
        notes.append("Data analysis was requested but no dataset is uploaded; answered directly instead.")
        intent = "general_question"

    whitelist = INTENT_WHITELIST[intent]
    selected = set(INTENT_DEFAULTS[intent])
    for capability in requested:
        if capability in whitelist:
            selected.add(capability)
        else:
            notes.append(f"Dropped '{capability}': not available for a {intent.replace('_', ' ')} request.")

    if intent in ("problem_solving", "complex_problem"):
        if is_diagnostic:
            selected.add("root_cause")
        if needs_economics and "financial_assumptions" in whitelist:
            selected.add("financial_assumptions")
        if has_data:
            selected.add("data_analyst")
    if not has_data and "data_analyst" in selected:
        selected.discard("data_analyst")
        notes.append("Dropped 'data_analyst': no dataset is uploaded.")

    # A company in distress decides on liquidity and solvency, once, on a
    # creditor and court timetable. The engines answer a launch question (a
    # price per customer per month, support tickets, a pilot's sample size);
    # on a rehabilitation case they printed a payback and a smoke test nobody
    # could use. The memo sizes the cash need from the brief's own figures as
    # labelled estimates instead, as the restructuring playbook says. Only a
    # routed plan: Full mode, the user's choice, still runs every agent.
    if source == "router" and decision.archetype == "restructuring":
        skipped = [key for key in _ENGINES if key in selected]
        selected -= set(_ENGINES)
        if skipped:
            notes.append(
                "Skipped the unit-economics, capacity and pilot models: a restructuring turns on liquidity "
                "and solvency, so the cash need is sized from the brief's own figures."
            )

    # The slide storyline is a deliverable, not analysis: it is written only
    # when the user asks for slides (the router's `wants_slides`) or picks the
    # Full mode, which promises a deck. A deck asked for later in the thread
    # is built from the analysis already there, without re-running it.
    wants_deck = user_mode == "full" or bool(user_mode == "auto" and decision is not None and decision.wants_slides)
    if "deck_outline" in selected and not wants_deck:
        selected.discard("deck_outline")
        notes.append("No slides were asked for, so no deck was written. Ask for a deck to build one from this analysis.")

    if web_research and intent == "conversation":
        notes.append("Web research was skipped: this message is not a consulting request.")
    elif web_research and "web_research" not in existing_keys:
        selected.add("web_research")
        notes.append("Web research was turned on for this run: public sources feed the agents that read them.")

    selected = _with_dependencies(selected, existing_keys)
    steps = [key for key in CANONICAL_ORDER if key in selected and key not in existing_keys]
    if not steps and existing_keys:
        # A follow-up whose analysis already exists in the thread ("why this
        # option?", "what are the risks?") still gets an answer: the advisor
        # answers from the earlier results instead of the run doing nothing.
        steps = ["advisor"]
        notes.append("Answered from this conversation's earlier analysis; nothing needed to be re-run.")
    return ExecutionPlan(
        mode=INTENT_MODE[intent],
        steps=steps,
        layers=_layers(steps),
        source=source,
        decision=decision,
        notes=notes,
    )


def _with_dependencies(selected: set[str], existing_keys: set[str] | frozenset[str]) -> set[str]:
    closed = set(selected)
    frontier = list(selected)
    while frontier:
        key = frontier.pop()
        for dependency in STEP_REGISTRY[key].requires:
            if dependency not in closed and dependency not in existing_keys:
                closed.add(dependency)
                frontier.append(dependency)
    return closed


def _layers(steps: list[str]) -> list[list[str]]:
    """Topological layers: a step waits for every planned step it requires or
    reads. Steps in one layer are independent and may run in parallel. The
    critic's memo revision runs between the critic's layer and the next, so a
    step that reads the critic also sees the revised memo."""
    planned = set(steps)
    def reads_of(key: str) -> set[str]:
        reads = STEP_REGISTRY[key].reads
        return set(planned) if reads is None else set(reads)

    waits_for = {
        key: ((set(STEP_REGISTRY[key].requires) | reads_of(key)) & planned) - {key}
        for key in steps
    }
    layers: list[list[str]] = []
    done: set[str] = set()
    remaining = list(steps)
    while remaining:
        layer = [key for key in remaining if waits_for[key] <= done]
        if not layer:  # cannot happen with the registry above; guard against a bad edit
            raise ValueError(f"Dependency cycle among: {remaining}")
        layers.append(layer)
        done.update(layer)
        remaining = [key for key in remaining if key not in done]
    return layers


ProgressCallback = Callable[[str, str, AgentResult, int, int], None]


def run_orchestrated(
    input_data: BusinessProblemInput,
    config: AppConfig | None = None,
    *,
    data_profile: DataProfile | None = None,
    analysis_results: list[AnalysisResult] | None = None,
    dataframe: pd.DataFrame | None = None,
    prior_results: list[AgentResult] | None = None,
    mode: str = "auto",
    run_id: str | None = None,
    resume: bool = True,
    progress_callback: ProgressCallback | None = None,
    plan_callback: Callable[[ExecutionPlan], None] | None = None,
    max_parallel: int = 3,
    web_research: bool = False,
    should_stop: Callable[[], bool] | None = None,
    decision: RoutingDecision | None = None,
    preflight_check: bool = False,
    allow_questions: bool = True,
    on_event: Callable[[dict], None] | None = None,
    steering: Callable[[], list[str]] | None = None,
) -> FinalConsultingReport:
    """Route, plan and run one request. Returns a report whose sections that
    did not run are None, plus `execution_plan` saying what ran and why.

    `should_stop` is polled at safe points; when it returns True the run
    raises `RunCancelledError` after checkpointing. Any exception leaving
    this function carries `cost_usd`, what the run had spent by then, so the
    caller can account for runs that did not finish.

    `decision` skips the router (a run continuing after its pre-flight).
    `preflight_check` pauses a freshly routed run with `RunNeedsInputError`
    when the router has questions or the plan is a full engagement.
    `on_event` receives step_started / step_finished / step_failed events for
    the activity timeline. `steering` returns the user's mid-run direction;
    it is read before each layer and added to the steps that start after it.
    """
    if mode not in USER_MODES:
        raise ValueError(f"mode must be one of {USER_MODES}, not {mode!r}")
    app_config = config or AppConfig.from_env()
    run_id = run_id or new_run_id()
    manifest = build_manifest(app_config, input_data, data_profile, analysis_results)

    state = load_run_state(run_id) if resume else None
    if state is not None:
        mismatches = resume_mismatches(state.manifest, manifest)
        if mismatches:
            raise v1.ResumeMismatchError(run_id, mismatches)

    results: list[AgentResult] = list(state.completed) if state else _seed_results(
        data_profile, analysis_results or [], prior_results or []
    )
    usage = state.usage if state else RunUsage()
    try:
        return _run_planned(
            input_data, app_config, state, results, usage, manifest, run_id,
            data_profile=data_profile, analysis_results=analysis_results, dataframe=dataframe,
            prior_results=prior_results, mode=mode, progress_callback=progress_callback,
            plan_callback=plan_callback, max_parallel=max_parallel, web_research=web_research,
            should_stop=should_stop or (lambda: False), decision=decision,
            preflight_check=preflight_check, allow_questions=allow_questions,
            on_event=on_event or (lambda event: None), steering=steering or (lambda: []),
        )
    except BaseException as exc:
        # Completed steps, plus calls that were paid for but failed (a
        # refusal, a truncation, an invalid object): those never reach
        # `usage`, and leaving them out undercounted the daily caps.
        setattr(exc, "cost_usd", usage.cost_usd + _failed_cost(exc))
        setattr(exc, "run_id", getattr(exc, "run_id", None) or run_id)
        raise


def _failed_cost(exc: BaseException) -> float:
    explicit = getattr(exc, "failed_cost_usd", None)
    if explicit is not None:
        return float(explicit)
    failed_usage = getattr(exc, "usage", None)
    return float(failed_usage.cost_usd) if failed_usage is not None else 0.0


def _run_planned(
    input_data: BusinessProblemInput,
    app_config: AppConfig,
    state: RunState | None,
    results: list[AgentResult],
    usage: RunUsage,
    manifest,
    run_id: str,
    *,
    data_profile: DataProfile | None,
    analysis_results: list[AnalysisResult] | None,
    dataframe: pd.DataFrame | None,
    prior_results: list[AgentResult] | None,
    mode: str,
    progress_callback: ProgressCallback | None,
    plan_callback: Callable[[ExecutionPlan], None] | None,
    max_parallel: int,
    web_research: bool,
    should_stop: Callable[[], bool],
    decision: RoutingDecision | None = None,
    preflight_check: bool = False,
    allow_questions: bool = True,
    on_event: Callable[[dict], None] = lambda event: None,
    steering: Callable[[], list[str]] = lambda: [],
) -> FinalConsultingReport:
    logger = get_app_logger()
    existing_keys = {result.key for result in results}

    def stop_if_asked() -> None:
        if should_stop():
            logger.info("orchestration_cancelled run_id=%s completed=%s", run_id, len(results))
            raise RunCancelledError(run_id, [result.key for result in results])

    stop_if_asked()
    if state is not None and state.plan is not None:
        plan = state.plan.model_copy(update={"source": "resume"})
    else:
        if mode == "auto" and decision is None:
            decision = _route(input_data, app_config, usage, data_profile, prior_results or [], run_id)
        elif mode != "auto":
            decision = None
        plan = plan_execution(
            decision,
            has_data=dataframe is not None,
            existing_keys=frozenset(existing_keys),
            user_mode=mode,
            web_research=web_research,
        )
    logger.info(
        "orchestration_plan run_id=%s mode=%s source=%s intent=%s steps=%s layers=%s notes=%s",
        run_id, plan.mode, plan.source, plan.decision.intent if plan.decision else "", ",".join(plan.steps),
        "|".join(",".join(layer) for layer in plan.layers), " / ".join(plan.notes),
    )
    if plan_callback:
        plan_callback(plan)
    if preflight_check and plan.source == "router":
        questions, needs_approval = preflight(plan, allow_questions=allow_questions)
        if questions or needs_approval:
            logger.info("orchestration_preflight run_id=%s questions=%s approval=%s", run_id, len(questions), needs_approval)
            raise RunNeedsInputError(plan, questions, needs_approval)

    step_config = app_config
    if plan.decision is not None and plan.decision.archetype != "other":
        step_config = replace(app_config, playbook=plan.decision.archetype)

    def checkpoint() -> None:
        save_run_state(RunState(
            run_id=run_id, business_input=input_data, data_profile=data_profile,
            analysis_results=analysis_results or [], completed=results, usage=usage,
            manifest=manifest, plan=plan,
        ))

    reviewed = "critic" in plan.steps

    def revise_after_review() -> None:
        # The critic's revision runs as soon as the critic has finished, before
        # the next layer (the deck) starts. Before that, and once the revision
        # has run, this does nothing; it also picks up a resumed run.
        if reviewed and any(result.key == "critic" for result in results):
            _revise_memo(results, usage, input_data, replace(step_config, steering=tuple(steering())),
                         run_id, on_event, checkpoint, stop_if_asked)

    checkpoint()
    total = len(plan.steps)
    for layer in plan.layers:
        revise_after_review()
        pending = [key for key in layer if key not in {result.key for result in results}]
        if not pending:
            continue
        stop_if_asked()
        direction = tuple(steering())
        # The memo is cached only when a critic may ask for its revision: the
        # revision starts with the memo's exact context, so it reads it back.
        configs = {key: replace(cfg, steering=direction,
                                cache_context=cfg.cache_context or (reviewed and key == "executive_memo"))
                   for key, cfg in _layer_configs(step_config, usage, pending, run_id).items()}
        outcomes = _run_layer(pending, configs, input_data, results, dataframe, run_id, max_parallel, should_stop,
                              on_event)
        first_error: BaseException | None = None
        failed_cost = 0.0
        for key in pending:  # canonical order, whatever order the threads finished in
            outcome = outcomes[key]
            if isinstance(outcome, BaseException):
                # A step skipped because of a stop request is not a failure;
                # a real error in a sibling step still wins.
                if not isinstance(outcome, RunCancelledError):
                    first_error = first_error or outcome
                    failed_cost += _failed_cost(outcome)
                    on_event({"type": "step_failed", "key": key, "title": STEP_REGISTRY[key].title,
                              "error": type(outcome).__name__})
                continue
            result, step_usage = outcome
            results.append(result)
            usage.steps.append(_step_usage(key, STEP_REGISTRY[key].title, step_usage))
            on_event(_finished_event(key, STEP_REGISTRY[key].title, result, step_usage))
            if progress_callback:
                progress_callback(key, STEP_REGISTRY[key].title, result,
                                  sum(1 for r in results if r.key in plan.steps), total)
        checkpoint()  # successes in a failed layer are kept and paid for once
        if first_error is not None:
            setattr(first_error, "run_id", run_id)
            setattr(first_error, "failed_cost_usd", failed_cost)  # every failed sibling, not just this one
            raise first_error
        stop_if_asked()

    revise_after_review()  # a plan with no deck ends with the critic
    report = assemble_report(input_data, results, usage, plan)
    delete_run_state(run_id)
    return report


MEMO_REVISION_KEY = "executive_memo_revision"
# The memo the critic reviewed, kept beside the revised one in the checkpoint
# and moved to `FinalConsultingReport.memo_before_revision` by
# `assemble_report`. Not a step: no plan, context or thread ever sees it.
MEMO_DRAFT_KEY = "executive_memo_draft"


def _revise_memo(
    results: list[AgentResult],
    usage: RunUsage,
    input_data: BusinessProblemInput,
    config: AppConfig,
    run_id: str,
    on_event: Callable[[dict], None],
    checkpoint: Callable[[], None],
    stop_if_asked: Callable[[], None],
) -> None:
    """The critic's bounded revision, v2 form. Changes `results` in place.

    The same trigger as v1 (`v1._revision_needed`: a score below 4 or any
    critical gap) and the same limit of one attempt per run, also across a
    resume, but only the memo is revised: the deck has not been written yet
    and is written once, from the revised memo. v1's
    `_maybe_revise` is unchanged, as the A/B reference.

    The revision sees the memo's own context in the order the memo saw it,
    then its draft and the review. Its request therefore starts with the
    exact blocks the memo request sent, which the memo call cached, instead
    of every result in the run.
    """
    critic_result = next((result for result in results if result.key == "critic"), None)
    memo = next((result for result in results if result.key == "executive_memo"), None)
    if critic_result is None or memo is None:
        return
    if any(step.step_key == MEMO_REVISION_KEY for step in usage.steps):
        return
    if not v1._revision_needed(CriticOutput.model_validate(critic_result.data)):
        return

    stop_if_asked()
    spec = STEP_REGISTRY["executive_memo"]
    title = "Executive Memo (revised)"
    step = v1.WorkflowStep("executive_memo", title, spec.runner, reads=(*spec.reads, "executive_memo", "critic"))
    step_config = replace(v1._config_for_next_step(config, usage, step, run_id), cache_context=True)
    on_event({"type": "step_started", "key": MEMO_REVISION_KEY, "title": title, "steered": len(step_config.steering)})
    try:
        revised, step_usage = v1._run_step_with_logging(
            step, input_data, v1._context_for_step(step, results), step_config, run_id
        )
    except Exception as exc:
        on_event({"type": "step_failed", "key": MEMO_REVISION_KEY, "title": title, "error": type(exc).__name__})
        raise
    results[results.index(memo)] = revised
    results.append(memo.model_copy(update={"key": MEMO_DRAFT_KEY, "title": "Executive Memo (before revision)"}))
    usage.steps.append(_step_usage(MEMO_REVISION_KEY, title, step_usage))
    on_event(_finished_event(MEMO_REVISION_KEY, title, revised, step_usage))
    checkpoint()


def _route(
    input_data: BusinessProblemInput,
    config: AppConfig,
    usage: RunUsage,
    data_profile: DataProfile | None,
    prior_results: list[AgentResult],
    run_id: str,
) -> RoutingDecision | None:
    """One routing call. Failure is a fallback to the full workflow, not a
    failed request - except a budget stop, which must stop everything."""
    try:
        decision, router_usage = route_request(
            input_data, config.with_run_budget_remaining(usage.cost_usd),
            data_profile=data_profile, prior_results=prior_results,
        )
    except RunBudgetExceededError:
        raise
    except AgentCallError as exc:
        get_app_logger().warning(
            "routing_failed run_id=%s error_type=%s fallback=full", run_id, type(exc).__name__
        )
        return None
    usage.steps.append(_step_usage("router", "Request Routing", router_usage))
    return decision


def _seed_results(
    data_profile: DataProfile | None,
    analysis_results: list[AnalysisResult],
    prior_results: list[AgentResult],
) -> list[AgentResult]:
    seeded: list[AgentResult] = []
    if data_profile:
        seeded.append(v1._data_profile_result(data_profile))
    seeded.extend(v1._analysis_result_context(result) for result in analysis_results)
    seen = {result.key for result in seeded}
    seeded.extend(result for result in prior_results if result.key not in seen and result.key in STEP_REGISTRY)
    return seeded


def _layer_configs(config: AppConfig, usage: RunUsage, pending: list[str], run_id: str) -> dict[str, AppConfig]:
    """Steps in one layer run concurrently, so each gets an equal share of
    what is left of the cap; together they cannot overspend it."""
    cap = config.max_run_cost_usd
    spent = usage.cost_usd
    if cap is None:
        return {key: config for key in pending}
    if spent >= cap:
        exc = RunBudgetExceededError(
            f"Stopped before {', '.join(pending)}: this run has spent ${spent:.2f} of its ${cap:.2f} cap. "
            "Completed steps are checkpointed - raise MAX_RUN_COST_USD and run again to resume.",
            spent_usd=spent,
            cap_usd=cap,
        )
        setattr(exc, "run_id", run_id)
        raise exc
    share = (cap - spent) / len(pending)
    return {key: replace(config, run_budget_remaining_usd=share) for key in pending}


def _run_layer(
    pending: list[str],
    configs: dict[str, AppConfig],
    input_data: BusinessProblemInput,
    results: list[AgentResult],
    dataframe: pd.DataFrame | None,
    run_id: str,
    max_parallel: int,
    should_stop: Callable[[], bool] = lambda: False,
    on_event: Callable[[dict], None] = lambda event: None,
) -> dict[str, tuple[AgentResult, AgentUsage] | BaseException]:
    def run_one(key: str):
        # Checked again here because a queued step in a wide layer can start
        # long after the layer began.
        if should_stop():
            return RunCancelledError(run_id, [result.key for result in results])
        spec = STEP_REGISTRY[key]
        runner = functools.partial(spec.runner, dataframe=dataframe) if spec.needs_dataframe else spec.runner
        step = v1.WorkflowStep(key, spec.title, runner, reads=spec.reads)
        context = v1._context_for_step(step, results)
        on_event({"type": "step_started", "key": key, "title": spec.title, "steered": len(configs[key].steering)})
        try:
            return v1._run_step_with_logging(step, input_data, context, configs[key], run_id)
        except Exception as exc:  # returned, not raised: sibling steps still finish and are kept
            return exc

    if len(pending) == 1 or max_parallel <= 1:
        return {key: run_one(key) for key in pending}
    with ThreadPoolExecutor(max_workers=min(max_parallel, len(pending))) as pool:
        futures = {key: pool.submit(run_one, key) for key in pending}
        return {key: future.result() for key, future in futures.items()}


def _finished_event(key: str, title: str, result: AgentResult, usage: AgentUsage) -> dict:
    return {"type": "step_finished", "key": key, "title": title, "seconds": round(usage.latency_seconds, 2),
            "cost_usd": round(usage.cost_usd, 6), "summary": step_summary(result)}


def _step_usage(key: str, title: str, usage: AgentUsage) -> StepUsage:
    return v1._step_usage(v1.WorkflowStep(key, title, lambda *_: None), usage)


def assemble_report(
    input_data: BusinessProblemInput,
    results: list[AgentResult],
    usage: RunUsage,
    plan: ExecutionPlan,
) -> FinalConsultingReport:
    draft = next((result for result in results if result.key == MEMO_DRAFT_KEY), None)
    ordered = sorted(
        (result for result in results if result.key != MEMO_DRAFT_KEY),
        key=lambda r: CANONICAL_ORDER.index(r.key) if r.key in CANONICAL_ORDER else -1,
    )
    report = v1._build_final_report(input_data, ordered, usage)
    by_key = {result.key: result for result in ordered}

    def parsed(key: str, model):
        result = by_key.get(key)
        return model.model_validate(result.data) if result else None

    updates = {
        "execution_plan": plan,
        "conversation_reply": parsed("conversation", ConversationReply),
        "advisor_answer": parsed("advisor", AdvisorAnswer),
        "data_insight": parsed("data_analyst", DataInsightOutput),
        "root_cause": parsed("root_cause", RootCauseOutput),
        "options_evaluation": parsed("options_evaluation", OptionsEvaluationOutput),
        "web_research": parsed("web_research", WebResearchOutput),
        "memo_before_revision": ExecutiveMemoOutput.model_validate(draft.data) if draft else None,
    }
    analyst = by_key.get("data_analyst")
    if analyst and analyst.data.get("analysis_result"):
        updates["data_analysis_results"] = [
            *report.data_analysis_results,
            AnalysisResult.model_validate(analyst.data["analysis_result"]),
        ]
    report = report.model_copy(update=updates)
    return report.model_copy(update={"unsupported_figures": audit_prose_numbers(report)})

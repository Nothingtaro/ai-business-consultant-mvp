from __future__ import annotations

from collections.abc import Callable, Generator
from dataclasses import dataclass
from datetime import datetime
from time import perf_counter

from agents import (
    analysis_planner,
    analytics_planner,
    capacity_modeler,
    critic,
    deck_outline_writer,
    experiment_designer,
    financial_analyst,
    hypothesis_generator,
    insight_synthesizer,
    issue_tree_builder,
    memo_writer,
    problem_framer,
)
from utils.app_logging import get_app_logger, save_failed_llm_output
from utils.llm_client import AgentCallError, AgentUsage, RunBudgetExceededError
from utils.untrusted import UPLOADED_DATA, fence
from core.config import AppConfig
from core.manifest import RunManifest, build_manifest, resume_mismatches
from core.run_state import RunState, delete_run_state, load_run_state, new_run_id, save_run_state
from core.schemas import (
    ActionPlanOutput,
    AgentResult,
    AnalysisResult,
    AnalysisPlanOutput,
    AnalyticsPlannerOutput,
    AssumptionRegisterItem,
    BusinessProblemInput,
    CapacityModel,
    CriticOutput,
    DataRequestItem,
    DataProfile,
    DeckOutlineOutput,
    EvidenceItem,
    ExecutiveMemoOutput,
    ExperimentDesignOutput,
    FinalConsultingReport,
    FinancialAssumptionOutput,
    HypothesisOutput,
    InsightSynthesisOutput,
    IssueTreeOutput,
    KPIDriverItem,
    ProblemFramingOutput,
    RunUsage,
    StepUsage,
    StrategicOption,
)


AgentRunner = Callable[
    [BusinessProblemInput, list[AgentResult], AppConfig],
    tuple[AgentResult, AgentUsage],
]


@dataclass(frozen=True)
class WorkflowStep:
    key: str
    title: str
    runner: AgentRunner
    # Declared dependencies (AUDIT_FINDINGS.md item 16): which prior steps'
    # AgentResults this step's prompt actually needs, by key. `None` (the
    # default) means "everything accumulated so far," which is today's
    # behavior for every step whose prompt has not been individually verified
    # against a narrower context - curating an already-working prompt's
    # context without a live quality check is a real regression risk, not a
    # free win, so it is deliberately not done here for the other steps.
    # `problem_framing` is the one case that needs no verification: it is
    # always the first step, so it structurally has no prior agent output to
    # depend on regardless of what any later step's prompt might reference.
    reads: tuple[str, ...] | None = None


WORKFLOW_STEPS = [
    WorkflowStep("problem_framing", "Decision Question", problem_framer.run, reads=()),
    WorkflowStep("issue_tree", "MECE Issue Tree", issue_tree_builder.run),
    WorkflowStep("hypotheses", "Key Hypotheses", hypothesis_generator.run),
    WorkflowStep("analytics_plan", "Analytics Plan", analytics_planner.run),
    WorkflowStep("analysis_plan", "Analysis Plan", analysis_planner.run),
    WorkflowStep("financial_assumptions", "Financial Assumption Table", financial_analyst.run),
    WorkflowStep("capacity_model", "Support Capacity Model", capacity_modeler.run),
    # experiment_designer reads the capacity_model result out of prior_results
    # to bound the product-beta cohort, so it must run after it.
    WorkflowStep("experiment_design", "Pilot Design", experiment_designer.run),
    # insight_synthesis runs after the three deterministic engines above (it
    # used to run before them) so that "executive-ready insights" and the
    # hypothesis-support verdicts can actually see break-even, capacity
    # ceilings, and pilot feasibility instead of being reconciled against
    # numbers that do not exist yet at synthesis time. See AUDIT_FINDINGS.md
    # finding H4.
    WorkflowStep("insight_synthesis", "Insight Synthesis", insight_synthesizer.run),
    WorkflowStep("executive_memo", "Executive Memo", memo_writer.run),
    WorkflowStep("deck_outline", "Executive Deck Storyline", deck_outline_writer.run),
    WorkflowStep("critic", "Critic Review", critic.run),
]

# The prompt filename (without .md) each step's agent actually loads via
# `load_prompt_template`. Not always identical to the step key - the
# analytics_plan step loads "analytics_planner.md" and insight_synthesis loads
# "insight_synthesizer.md" - so `utils/startup_validation.py` reads this
# mapping instead of a hand-maintained, independently-drifting list. Every
# agent also loads "system.md" first; that entry is added by the caller.
# See AUDIT_FINDINGS.md finding M3.
STEP_PROMPT_FILES: dict[str, str] = {
    "problem_framing": "problem_framing",
    "issue_tree": "issue_tree",
    "hypotheses": "hypotheses",
    "analytics_plan": "analytics_planner",
    "analysis_plan": "analysis_plan",
    "insight_synthesis": "insight_synthesizer",
    "financial_assumptions": "financial_assumptions",
    "capacity_model": "capacity_model",
    "experiment_design": "experiment_design",
    "executive_memo": "executive_memo",
    "deck_outline": "deck_outline",
    "critic": "critic",
}


class ResumeMismatchError(RuntimeError):
    """A checkpoint exists for this run_id but was made from different inputs,
    a different model, or different prompts/schemas than this call.

    Resuming it would build one report out of two runs (HARNESS_ENGINEERING_PLAN.md
    finding F1), so the workflow refuses. The caller decides what to do - the
    app discards the checkpoint and starts a fresh run_id. `mismatches` names
    the manifest fields that differ (see core/manifest.py).
    """

    def __init__(self, run_id: str, mismatches: list[str]) -> None:
        super().__init__(
            f"Checkpoint {run_id} cannot be resumed by this run: {', '.join(mismatches)} changed."
        )
        self.run_id = run_id
        self.mismatches = mismatches


def checkpoint_mismatches(
    run_id: str,
    input_data: BusinessProblemInput,
    config: AppConfig,
    data_profile: DataProfile | None = None,
    analysis_results: list[AnalysisResult] | None = None,
) -> list[str] | None:
    """What would stop `run_id`'s checkpoint from being resumed with these
    arguments. None when there is no checkpoint; an empty list when resuming
    is safe. Lets the caller decide before calling `run_consulting_workflow`."""
    state = load_run_state(run_id)
    if state is None:
        return None
    current = build_manifest(config, input_data, data_profile, analysis_results)
    return resume_mismatches(state.manifest, current)


def run_consulting_workflow(
    input_data: BusinessProblemInput,
    config: AppConfig | None = None,
    data_profile: DataProfile | None = None,
    analysis_results: list[AnalysisResult] | None = None,
    progress_callback: Callable[[int, WorkflowStep, AgentResult], None] | None = None,
    run_id: str | None = None,
    resume: bool = True,
    stop_after: str | None = None,
) -> FinalConsultingReport:
    """Run the full consulting workflow and return a structured final report.

    Each agent receives all prior AgentResult objects. This gives later steps useful context
    such as the framed decision question, issue tree, hypotheses, and recommendation draft.
    The returned report also keeps those intermediate results for Streamlit display/export.

    Every completed step is checkpointed to `core/run_state.py` under `run_id` as soon
    as it finishes. If a later step raises, the checkpoint on disk still has every step
    that already succeeded - and money was already spent on. Calling this again with the
    same `run_id` (the default: `resume=True`) picks up after the last completed step
    instead of re-running (and re-billing) everything from the top. A caller that wants a
    guaranteed fresh run should pass `resume=False` or a new `run_id`.

    `stop_after` is the human-in-the-loop gate (AUDIT_FINDINGS.md item 17): pass a step
    key (e.g. `"problem_framing"`) to return a report as soon as that step completes,
    without deleting the checkpoint. `_build_final_report` already treats every section
    as optional, so the returned report is a valid, partial `FinalConsultingReport` - the
    caller can show the framed decision question for approval, then call this again with
    the same `run_id` and no `stop_after` to resume the remaining steps. The checkpoint
    is only deleted when the workflow actually reaches its last step.
    """
    app_config = config or AppConfig.from_env()
    run_id = run_id or new_run_id()
    manifest = build_manifest(app_config, input_data, data_profile, analysis_results)

    existing_state = load_run_state(run_id) if resume else None
    if existing_state is not None:
        mismatches = resume_mismatches(existing_state.manifest, manifest)
        if mismatches:
            get_app_logger().warning(
                "resume_refused run_id=%s mismatches=%s", run_id, ",".join(mismatches)
            )
            raise ResumeMismatchError(run_id, mismatches)
        intermediate_results: list[AgentResult] = list(existing_state.completed)
        run_usage = existing_state.usage
    else:
        intermediate_results = []
        run_usage = RunUsage()
        if data_profile:
            intermediate_results.append(_data_profile_result(data_profile))
        for analysis_result in analysis_results or []:
            intermediate_results.append(_analysis_result_context(analysis_result))

    completed_keys = {result.key for result in intermediate_results}
    reached_end = True

    for index, step in enumerate(WORKFLOW_STEPS, start=1):
        if step.key in completed_keys:
            # Already checkpointed on a prior attempt - and already paid for.
            cached_result = next(result for result in intermediate_results if result.key == step.key)
            if progress_callback:
                progress_callback(index, step, cached_result)
            if step.key == stop_after:
                reached_end = False
                break
            continue

        # Prior outputs are intentionally passed forward so every step can build on the work
        # already completed instead of re-solving the original business problem in isolation.
        # `_context_for_step` narrows this to `step.reads` when declared - see AUDIT_FINDINGS.md
        # item 16 - and passes everything through unchanged otherwise.
        step_context = _context_for_step(step, intermediate_results)
        step_config = _config_for_next_step(app_config, run_usage, step, run_id)
        result, usage = _run_step_with_logging(step, input_data, step_context, step_config, run_id)
        intermediate_results.append(result)
        run_usage.steps.append(_step_usage(step, usage))

        save_run_state(
            RunState(
                run_id=run_id,
                business_input=input_data,
                data_profile=data_profile,
                analysis_results=analysis_results or [],
                completed=intermediate_results,
                usage=run_usage,
                manifest=manifest,
            )
        )

        if progress_callback:
            progress_callback(index, step, result)

        if step.key == stop_after:
            reached_end = False
            break

    if not reached_end:
        # A human-in-the-loop gate, not a failure: the checkpoint stays on
        # disk (never deleted) and the caller resumes with the same run_id
        # once the user approves. The partial report is valid - every section
        # `_build_final_report` builds already tolerates a missing step.
        return _build_final_report(input_data, intermediate_results, run_usage)

    intermediate_results, run_usage = _maybe_revise(
        intermediate_results, run_usage, input_data, data_profile, analysis_results or [], app_config, run_id,
        manifest,
    )

    report = _build_final_report(input_data, intermediate_results, run_usage)
    delete_run_state(run_id)
    return report


# A critic score below this triggers one bounded revision pass. Below the
# critic's own 1-5 scale midpoint - "not decision-ready" territory - or any
# critical_gaps at all, even at a passing score.
_REVISION_TRIGGER_SCORE = 4

# (step key, revised title, runner) - the two agents whose output the critic
# is actually reviewing content-wise. Revised in this order because the deck
# outline should build on the *revised* memo, not the original.
_REVISION_TARGETS: tuple[tuple[str, str, AgentRunner], ...] = (
    ("executive_memo", "Executive Memo (revised)", memo_writer.run),
    ("deck_outline", "Executive Deck Storyline (revised)", deck_outline_writer.run),
)


def _revision_needed(critic_output: CriticOutput) -> bool:
    return critic_output.overall_score < _REVISION_TRIGGER_SCORE or bool(critic_output.critical_gaps)


def _maybe_revise(
    intermediate_results: list[AgentResult],
    run_usage: RunUsage,
    input_data: BusinessProblemInput,
    data_profile: DataProfile | None,
    analysis_results: list[AnalysisResult],
    app_config: AppConfig,
    run_id: str,
    manifest: RunManifest | None = None,
    plan=None,
    on_event=None,
) -> tuple[list[AgentResult], RunUsage]:
    """Evaluator-optimizer: one bounded revision pass of the memo and deck
    when the critic flags real issues, instead of shipping an output the
    system's own review process says isn't ready - the critic previously fed
    display only, with no edge back into generation. Capped at exactly one
    attempt per step, tracked via a `_revision`-suffixed entry in
    `run_usage.steps` rather than re-run unconditionally, so a `core/run_state.py`
    resume after a mid-revision failure redoes only the step that didn't
    finish rather than re-revising a step that already succeeded, and a run
    whose critic score is still low after one revision is never revised
    again. See AUDIT_FINDINGS.md finding H3.
    """
    critic_result = next((result for result in intermediate_results if result.key == "critic"), None)
    if critic_result is None:
        return intermediate_results, run_usage

    critic_output = CriticOutput.model_validate(critic_result.data)
    if not _revision_needed(critic_output):
        return intermediate_results, run_usage

    already_revised = {step.step_key for step in run_usage.steps if step.step_key.endswith("_revision")}
    logger = get_app_logger()
    revised_results = list(intermediate_results)
    produced = {result.key for result in intermediate_results}

    for step_key, title, runner in _REVISION_TARGETS:
        revision_step_key = f"{step_key}_revision"
        if revision_step_key in already_revised:
            continue
        if step_key not in produced:
            continue  # revise what this run wrote; a deck nobody asked for is not written now

        logger.info(
            "revision_pass_step run_id=%s step_key=%s critic_score=%s critical_gaps=%s",
            run_id,
            step_key,
            critic_output.overall_score,
            len(critic_output.critical_gaps),
        )
        # revised_results still holds this step's own pre-revision output
        # when the call below runs, so the agent sees its own prior draft
        # alongside the critic's review and can make targeted edits rather
        # than starting over - see prompts/executive_memo.md and
        # prompts/deck_outline.md for the instruction that tells it to.
        revision_step = WorkflowStep(step_key, title, runner)
        step_config = _config_for_next_step(app_config, run_usage, revision_step, run_id)
        if on_event:
            on_event({"type": "step_started", "key": revision_step_key, "title": title,
                      "steered": len(step_config.steering)})
        result, usage = _run_step_with_logging(revision_step, input_data, revised_results, step_config, run_id)
        revised_results = [item for item in revised_results if item.key != step_key] + [result]
        run_usage.steps.append(_step_usage(WorkflowStep(revision_step_key, title, runner), usage))
        if on_event:
            from core.step_summary import step_summary

            on_event({"type": "step_finished", "key": revision_step_key, "title": title,
                      "seconds": round(usage.latency_seconds, 2), "cost_usd": round(usage.cost_usd, 6),
                      "summary": step_summary(result)})

        save_run_state(
            RunState(
                run_id=run_id,
                business_input=input_data,
                data_profile=data_profile,
                analysis_results=analysis_results,
                completed=revised_results,
                usage=run_usage,
                manifest=manifest,
                plan=plan,
            )
        )

    return revised_results, run_usage


def _config_for_next_step(
    app_config: AppConfig,
    run_usage: RunUsage,
    step: WorkflowStep,
    run_id: str,
) -> AppConfig:
    """The config `step` runs with: the run's settings plus what is left of
    its cost cap (HARNESS_ENGINEERING_PLAN.md finding F2).

    `call_agent` refuses a call whose worst-case cost exceeds what is left;
    this refuses earlier, without building a prompt, once the cap is already
    used up. `run_usage` includes steps paid for before a resume, so a resumed
    run cannot spend a second full cap.
    """
    cap = app_config.max_run_cost_usd
    spent = run_usage.cost_usd
    if cap is not None and spent >= cap:
        exc = RunBudgetExceededError(
            f"Stopped before the {step.title} step: this run has spent ${spent:.2f} of its "
            f"${cap:.2f} cap. Completed steps are checkpointed - raise MAX_RUN_COST_USD and "
            "run again to resume.",
            spent_usd=spent,
            cap_usd=cap,
        )
        setattr(exc, "run_id", run_id)
        get_app_logger().warning(
            "workflow_step_end step_key=%s status=budget_exceeded spent_usd=%.4f cap_usd=%.2f run_id=%s",
            step.key,
            spent,
            cap,
            run_id,
        )
        raise exc
    return app_config.with_run_budget_remaining(spent)


# Context that is always available to every step regardless of its declared
# `reads` - it is input the user or the app provided, not another agent's
# work product, so a step declaring a narrow `reads` still needs it exactly
# the way it still needs `input_data` itself.
_ALWAYS_INCLUDED_CONTEXT_KEYS = frozenset({"data_profile", "data_analysis_result"})


def _context_for_step(step: WorkflowStep, intermediate_results: list[AgentResult]) -> list[AgentResult]:
    """What `step`'s prompt actually sees, per its declared `reads`.

    `step.reads is None` (every step except `problem_framing` today) passes
    `intermediate_results` through unchanged - the current, unverified-to-be-
    safe-to-narrow behavior. See AUDIT_FINDINGS.md item 16.
    """
    if step.reads is None:
        return intermediate_results
    allowed = set(step.reads) | _ALWAYS_INCLUDED_CONTEXT_KEYS
    return [result for result in intermediate_results if result.key in allowed]


def _step_usage(step: WorkflowStep, usage: AgentUsage) -> StepUsage:
    return StepUsage(
        step_key=step.key,
        step_title=step.title,
        model=usage.model,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_creation_input_tokens=usage.cache_creation_input_tokens,
        cache_read_input_tokens=usage.cache_read_input_tokens,
        latency_seconds=usage.latency_seconds,
        cost_usd=round(usage.cost_usd, 6),
    )


class ConsultingWorkflow:
    """Compatibility wrapper around the main workflow function."""

    steps = WORKFLOW_STEPS

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def run_iter(self, business_input: BusinessProblemInput) -> Generator[AgentResult, None, None]:
        results: list[AgentResult] = []
        run_id = new_run_id()

        for step in self.steps:
            result, _usage = _run_step_with_logging(step, business_input, results, self.config, run_id)
            results.append(result)
            yield result

    def run(self, business_input: BusinessProblemInput) -> FinalConsultingReport:
        return run_consulting_workflow(business_input, self.config)


def _build_final_report(
    business_input: BusinessProblemInput,
    results: list[AgentResult],
    run_usage: RunUsage | None = None,
) -> FinalConsultingReport:
    result_map = {result.key: result for result in results}
    data_profile = _as_model(result_map, "data_profile", DataProfile)
    data_analysis_results = [
        AnalysisResult.model_validate(result.data)
        for result in results
        if result.key == "data_analysis_result"
    ]
    problem_framing = _as_model(result_map, "problem_framing", ProblemFramingOutput)
    issue_tree = _as_model(result_map, "issue_tree", IssueTreeOutput)
    hypotheses = _as_model(result_map, "hypotheses", HypothesisOutput)
    analytics_plan = _as_model(result_map, "analytics_plan", AnalyticsPlannerOutput)
    analysis_plan = _as_model(result_map, "analysis_plan", AnalysisPlanOutput)
    insight_synthesis = _as_model(result_map, "insight_synthesis", InsightSynthesisOutput)
    financial_assumptions = _as_model(result_map, "financial_assumptions", FinancialAssumptionOutput)
    capacity_model = _as_model(result_map, "capacity_model", CapacityModel)
    experiment_design = _as_model(result_map, "experiment_design", ExperimentDesignOutput)
    executive_memo = _as_model(result_map, "executive_memo", ExecutiveMemoOutput)
    deck_outline = _as_model(result_map, "deck_outline", DeckOutlineOutput)
    critic = _as_model(result_map, "critic", CriticOutput)

    return FinalConsultingReport(
        business_input=business_input,
        data_profile=data_profile,
        data_analysis_results=data_analysis_results,
        situation_context=_build_situation_context(business_input, problem_framing),
        key_business_objective=_build_key_business_objective(business_input, problem_framing),
        market_customer_competitor_considerations=_build_market_considerations(
            business_input,
            issue_tree,
            executive_memo,
        ),
        strategic_options=_build_strategic_options(executive_memo),
        expected_impact=_build_expected_impact(executive_memo, financial_assumptions),
        assumption_register=_build_assumption_register(financial_assumptions, hypotheses),
        evidence_register=_build_evidence_register(analytics_plan, analysis_plan, hypotheses, financial_assumptions),
        data_request_list=_build_data_request_list(analytics_plan, analysis_plan),
        kpi_driver_tree=_build_kpi_driver_tree(financial_assumptions),
        data_gaps=_build_data_gaps(problem_framing, analytics_plan, analysis_plan, critic),
        action_plan=_build_action_plan(executive_memo, analysis_plan),
        decision_roadmap=_build_decision_roadmap(executive_memo, analysis_plan),
        stakeholder_lens=_build_stakeholder_lens(executive_memo),
        consulting_work_automated=_build_consulting_work_automated(),
        human_judgment_needed=_build_human_judgment_needed(),
        problem_framing=problem_framing,
        issue_tree=issue_tree,
        hypotheses=hypotheses,
        analytics_plan=analytics_plan,
        analysis_plan=analysis_plan,
        insight_synthesis=insight_synthesis,
        financial_assumptions=financial_assumptions,
        financial_model=financial_assumptions.financial_model if financial_assumptions else None,
        capacity_model=capacity_model,
        experiment_design=experiment_design,
        executive_memo=executive_memo,
        deck_outline=deck_outline,
        critic=critic,
        intermediate_results=results,
        usage=run_usage or RunUsage(),
    )


def _build_situation_context(
    business_input: BusinessProblemInput,
    problem_framing: ProblemFramingOutput | None,
) -> list[str]:
    context = [
        f"Business problem: {business_input.problem}",
        f"Geography: {business_input.geography}",
        f"Target customers: {business_input.target_customers}",
        f"Budget: {business_input.budget}",
        f"Constraints: {business_input.constraints}",
    ]
    if problem_framing:
        context.extend(problem_framing.context_summary)
    return _unique(context)


def _fence_untrusted(content: str) -> str:
    """Wrap content that ultimately comes from a user-uploaded file - column
    names, cell values, category labels - so every agent's system prompt
    instruction about `<untrusted_uploaded_data>` has something to match.
    Nothing in this content should ever be read as an instruction, no matter
    what it says. See AUDIT_FINDINGS.md finding H6."""
    return fence(UPLOADED_DATA, content)


def _data_profile_result(data_profile: DataProfile) -> AgentResult:
    return AgentResult(
        key="data_profile",
        title="Uploaded Data Profile",
        content=_fence_untrusted(data_profile.to_markdown()),
        data=data_profile.model_dump(),
    )


def _analysis_result_context(result: AnalysisResult) -> AgentResult:
    content = (
        f"## Saved Data Analysis Result\n\n"
        f"**Analysis:** {result.title}\n\n"
        f"**Summary:** {result.summary}\n\n"
        f"**Columns used:** {', '.join(result.input_columns_used) or 'Manual inputs / not applicable'}\n\n"
        f"**Key metrics:** {result.key_metrics}\n\n"
        f"**Warnings:** {'; '.join(result.warnings) or 'None'}\n\n"
        f"**Limitations:** {'; '.join(result.limitations) or 'None'}"
    )
    return AgentResult(
        key="data_analysis_result",
        title=f"Data Analysis Result - {result.title}",
        content=_fence_untrusted(content),
        data=result.model_dump(),
    )


def _build_key_business_objective(
    business_input: BusinessProblemInput,
    problem_framing: ProblemFramingOutput | None,
) -> str:
    if business_input.expected_output and business_input.expected_output != "Not specified":
        return business_input.expected_output
    if problem_framing and problem_framing.success_criteria:
        return problem_framing.success_criteria[0]
    return "Clarify the decision and identify the highest-value path forward."


def _build_market_considerations(
    business_input: BusinessProblemInput,
    issue_tree: IssueTreeOutput | None,
    executive_memo: ExecutiveMemoOutput | None,
) -> list[str]:
    considerations = []
    if executive_memo and executive_memo.market_customer_competitor_considerations:
        considerations.extend(executive_memo.market_customer_competitor_considerations)
    considerations.extend(
        [
            f"Market / geography: {business_input.geography}",
            f"Customer segment: {business_input.target_customers}",
        ]
    )
    if issue_tree:
        market_branches = [
            branch.name
            for branch in issue_tree.branches
            if any(keyword in branch.name.lower() for keyword in ("market", "customer", "competitor", "demand"))
        ]
        considerations.extend(f"High-priority market/customer branch: {branch}" for branch in market_branches)
    return _unique(considerations)


def _build_strategic_options(executive_memo: ExecutiveMemoOutput | None) -> list[StrategicOption]:
    if executive_memo and executive_memo.strategic_options:
        return executive_memo.strategic_options
    if not executive_memo:
        return []
    return [
        StrategicOption(
            option="Proceed with recommended path",
            description=executive_memo.recommendation,
            upside="Captures the opportunity identified in the analysis.",
            downside="Depends on validating the core assumptions before scaling.",
            decision_implication="Use the recommendation as the base case for management decision-making.",
        ),
        StrategicOption(
            option="Run a constrained pilot first",
            description="Validate demand, economics, and operational feasibility before committing full resources.",
            upside="Reduces downside risk and improves evidence quality.",
            downside="Delays full-scale impact and may understate long-term potential.",
            decision_implication="Best fit if confidence is moderate or data gaps remain material.",
        ),
        StrategicOption(
            option="Defer major investment",
            description="Pause significant spend until critical data gaps are closed.",
            upside="Avoids committing capital against weak evidence.",
            downside="May miss timing advantages or competitor movement.",
            decision_implication="Best fit if the critic review or financial assumptions show low confidence.",
        ),
    ]


def _build_expected_impact(
    executive_memo: ExecutiveMemoOutput | None,
    financial_assumptions: FinancialAssumptionOutput | None,
) -> list[str]:
    impact: list[str] = []
    if executive_memo:
        impact.extend(executive_memo.expected_impact)
        if executive_memo.financial_implications:
            impact.append(f"Financial implication: {executive_memo.financial_implications}")
    if financial_assumptions:
        impact.extend(financial_assumptions.simple_financial_logic[:3])
    return _unique(impact) or ["Expected impact is assumption-led until operating, customer, and financial data are uploaded."]


def _build_assumption_register(
    financial_assumptions: FinancialAssumptionOutput | None,
    hypotheses: HypothesisOutput | None,
) -> list[AssumptionRegisterItem]:
    register: list[AssumptionRegisterItem] = []
    if financial_assumptions:
        register.extend(
            AssumptionRegisterItem(
                assumption=item.assumption,
                source="Financial assumptions",
                importance=item.rationale,
                validation_needed=item.validation_source,
                status="Assumption - no uploaded data provided.",
            )
            for item in financial_assumptions.assumptions
        )
        register.extend(
            AssumptionRegisterItem(
                assumption=f"{item.category}: {item.driver}",
                source="Financial driver assumptions",
                importance=item.rationale,
                validation_needed=item.validation_source,
                status="Assumption - no uploaded data provided.",
            )
            for item in financial_assumptions.driver_assumptions
        )
    if hypotheses:
        register.extend(
            AssumptionRegisterItem(
                assumption=item.hypothesis,
                source="Key hypotheses",
                importance=item.why_it_matters,
                validation_needed=item.evidence_needed,
                status="Assumption - no uploaded data provided.",
            )
            for item in hypotheses.hypotheses
        )
    return register


def _build_evidence_register(
    analytics_plan: AnalyticsPlannerOutput | None,
    analysis_plan: AnalysisPlanOutput | None,
    hypotheses: HypothesisOutput | None,
    financial_assumptions: FinancialAssumptionOutput | None,
) -> list[EvidenceItem]:
    evidence: list[EvidenceItem] = []
    if analysis_plan and analysis_plan.evidence_register:
        evidence.extend(analysis_plan.evidence_register)
    if analytics_plan:
        evidence.extend(
            EvidenceItem(
                claim=item.hypothesis,
                evidence=f"Planned analysis: {item.recommended_analysis_method}",
                source="Analytics planner - no uploaded data provided.",
                strength="Analysis planned",
                data_backed=False,
                implication=item.decision_relevance,
            )
            for item in analytics_plan.plan
        )
    if hypotheses:
        evidence.extend(
            EvidenceItem(
                claim=item.hypothesis,
                evidence="Assumption - no uploaded data provided.",
                source="Generated from business context and prior workflow outputs.",
                strength="Assumption",
                data_backed=False,
                implication=item.potential_decision_impact,
            )
            for item in hypotheses.hypotheses
        )
    if financial_assumptions:
        evidence.extend(
            EvidenceItem(
                claim=item.assumption,
                evidence=item.base_case_value,
                source=f"Assumption requiring validation: {item.validation_source}",
                strength="Assumption",
                data_backed=False,
                implication=item.rationale,
            )
            for item in financial_assumptions.assumptions
        )
    return evidence


def _build_data_request_list(
    analytics_plan: AnalyticsPlannerOutput | None,
    analysis_plan: AnalysisPlanOutput | None,
) -> list[DataRequestItem]:
    requests: list[DataRequestItem] = []
    if analytics_plan:
        requests.extend(
            DataRequestItem(
                data_name=item.business_metric_needed,
                purpose=f"Answer analytics question: {item.analytical_question}",
                owner="Data Team",
                priority=item.priority.title(),
                required_fields=item.data_fields_needed,
                assumption_if_missing=item.limitations_or_assumptions,
            )
            for item in analytics_plan.plan
        )
    if not analysis_plan:
        return requests
    if analysis_plan.data_request_list:
        requests.extend(analysis_plan.data_request_list)
        return _dedupe_data_requests(requests)
    requests.extend(
        [
            DataRequestItem(
                data_name=item.data_needed,
                purpose=f"Test workstream '{item.workstream}' and answer: {item.question}",
                owner=item.owner,
                priority="High",
                required_fields=[item.data_needed],
                assumption_if_missing="Keep related findings labeled as assumptions until this data is available.",
            )
            for item in analysis_plan.plan
        ]
    )
    return _dedupe_data_requests(requests)


def _dedupe_data_requests(items: list[DataRequestItem]) -> list[DataRequestItem]:
    seen = set()
    unique_items = []
    for item in items:
        key = (item.data_name.strip().lower(), item.purpose.strip().lower())
        if key in seen:
            continue
        seen.add(key)
        unique_items.append(item)
    return unique_items


def _build_kpi_driver_tree(financial_assumptions: FinancialAssumptionOutput | None) -> list[KPIDriverItem]:
    if not financial_assumptions:
        return []
    if financial_assumptions.kpi_driver_tree:
        return financial_assumptions.kpi_driver_tree
    return [
        KPIDriverItem(
            kpi=item.category,
            driver=item.driver,
            formula_or_logic=item.rationale,
            data_needed=item.validation_source,
        )
        for item in financial_assumptions.driver_assumptions
    ]


def _build_data_gaps(
    problem_framing: ProblemFramingOutput | None,
    analytics_plan: AnalyticsPlannerOutput | None,
    analysis_plan: AnalysisPlanOutput | None,
    critic: CriticOutput | None,
) -> list[str]:
    gaps: list[str] = []
    if problem_framing:
        gaps.extend(problem_framing.key_unknowns)
    if analytics_plan:
        gaps.extend(field for item in analytics_plan.plan for field in item.data_fields_needed)
    if analysis_plan:
        gaps.extend(item.data_needed for item in analysis_plan.plan)
    if critic:
        gaps.extend(critic.critical_gaps)
    return _unique(gaps)


def _build_action_plan(
    executive_memo: ExecutiveMemoOutput | None,
    analysis_plan: AnalysisPlanOutput | None,
) -> ActionPlanOutput:
    next_30_days = executive_memo.next_30_days if executive_memo else []
    next_60_days = executive_memo.next_60_days if executive_memo else []
    next_90_days = executive_memo.next_90_days if executive_memo else []

    if analysis_plan and not next_60_days:
        next_60_days = [
            f"Complete {item.workstream}: {item.analysis}"
            for item in analysis_plan.plan[:3]
        ]
    if analysis_plan and not next_90_days:
        next_90_days = [
            f"Use evidence from {item.workstream} to refine the recommendation."
            for item in analysis_plan.plan[:3]
        ]
    return ActionPlanOutput(
        next_30_days=next_30_days,
        next_60_days=next_60_days,
        next_90_days=next_90_days,
        priority_actions=executive_memo.priority_actions if executive_memo else [],
    )


def _build_decision_roadmap(
    executive_memo: ExecutiveMemoOutput | None,
    analysis_plan: AnalysisPlanOutput | None,
) -> list[str]:
    if executive_memo and executive_memo.decision_roadmap:
        return executive_memo.decision_roadmap
    roadmap = [
        "Align on the decision question, success criteria, and non-negotiable constraints.",
        "Validate the highest-risk assumptions with the requested data and targeted analysis.",
        "Compare strategic options using expected impact, investment, risk, and confidence.",
        "Make a stage-gate decision: proceed, pilot, defer, or stop.",
    ]
    if analysis_plan and analysis_plan.mvp_evidence_standard:
        roadmap.append(f"Minimum evidence standard: {analysis_plan.mvp_evidence_standard}")
    return roadmap


def _build_stakeholder_lens(executive_memo: ExecutiveMemoOutput | None) -> dict[str, list[str]]:
    default_lens = {
        "CEO": ["Strategic fit, growth upside, competitive timing, and decision clarity."],
        "CFO": ["Investment required, downside exposure, payback logic, and assumption sensitivity."],
        "COO": ["Operational feasibility, execution capacity, process change, and near-term risks."],
        "Data Team": ["Data availability, metric definitions, instrumentation gaps, and validation plan."],
    }
    if not executive_memo or not executive_memo.stakeholder_lens:
        return default_lens
    # The memo now carries a list of typed items rather than an open map, because
    # structured outputs cannot express `additionalProperties: true`. Fold it back
    # into the dict shape the report, the UI, and the exporters consume.
    from_memo = {
        item.stakeholder: item.considerations
        for item in executive_memo.stakeholder_lens
        if item.stakeholder.strip()
    }
    merged = default_lens | from_memo
    return {key: value if value else default_lens.get(key, []) for key, value in merged.items()}


def _build_consulting_work_automated() -> list[str]:
    return [
        "Problem framing and decision-question sharpening",
        "Issue tree and hypothesis tree generation",
        "Analytics plan and data request drafting",
        "Assumption-led KPI, driver, scenario, and sensitivity structure",
        "Strategic option comparison and recommendation drafting",
        "Executive memo, slide storyline, and partner-style critique",
    ]


def _build_human_judgment_needed() -> list[str]:
    return [
        "Validate market, customer, operational, and financial facts with real data.",
        "Challenge assumptions, confidence levels, and risks before committing resources.",
        "Apply executive judgment on timing, organizational appetite, politics, and tradeoffs.",
        "Approve the final recommendation and accountability for execution.",
    ]


def _unique(items: list[str]) -> list[str]:
    seen = set()
    unique_items = []
    for item in items:
        clean_item = str(item).strip()
        if not clean_item or clean_item in seen:
            continue
        seen.add(clean_item)
        unique_items.append(clean_item)
    return unique_items


def _run_step_with_logging(
    step: WorkflowStep,
    input_data: BusinessProblemInput,
    prior_results: list[AgentResult],
    config: AppConfig,
    run_id: str,
) -> tuple[AgentResult, AgentUsage]:
    logger = get_app_logger()
    start_time = datetime.now()
    timer = perf_counter()

    logger.info(
        "workflow_step_start step_key=%s step_title=%r start_time=%s prior_results=%s model=%s run_id=%s",
        step.key,
        step.title,
        start_time.isoformat(timespec="seconds"),
        len(prior_results),
        config.model,
        run_id,
    )

    try:
        result, usage = step.runner(input_data, prior_results, config)
    except AgentCallError as exc:
        # A refusal or a truncated response. Whatever partial text came back is
        # written out, the same way an unparseable JSON body used to be, because
        # a run that stopped is only debuggable if you can see where. Every step
        # before this one is already checkpointed under run_id, so the caller can
        # retry with the same run_id and resume instead of re-running (and
        # re-billing) the steps that already succeeded.
        end_time = datetime.now()
        duration_seconds = round(perf_counter() - timer, 2)
        raw_output_path = save_failed_llm_output(step.key, exc.partial_output)
        setattr(exc, "raw_output_path", str(raw_output_path))
        setattr(exc, "run_id", run_id)
        failed_usage = getattr(exc, "usage", None)
        logger.error(
            "workflow_step_end step_key=%s step_title=%r status=agent_call_failed start_time=%s end_time=%s duration_seconds=%s raw_output_path=%s error_type=%s error_kind=%s output_tokens=%s cost_usd=%.5f run_id=%s",
            step.key,
            step.title,
            start_time.isoformat(timespec="seconds"),
            end_time.isoformat(timespec="seconds"),
            duration_seconds,
            raw_output_path,
            type(exc).__name__,
            getattr(exc, "kind", ""),
            failed_usage.output_tokens if failed_usage else 0,
            failed_usage.cost_usd if failed_usage else 0.0,
            run_id,
        )
        raise
    except Exception as exc:
        end_time = datetime.now()
        duration_seconds = round(perf_counter() - timer, 2)
        setattr(exc, "run_id", run_id)
        logger.exception(
            "workflow_step_end step_key=%s step_title=%r status=failed start_time=%s end_time=%s duration_seconds=%s error_type=%s run_id=%s",
            step.key,
            step.title,
            start_time.isoformat(timespec="seconds"),
            end_time.isoformat(timespec="seconds"),
            duration_seconds,
            type(exc).__name__,
            run_id,
        )
        raise

    end_time = datetime.now()
    duration_seconds = round(perf_counter() - timer, 2)
    # cache_read_input_tokens is the number to watch: if it stays zero past the
    # third step, something in the prefix is changing between calls and the
    # caching work is not actually doing anything.
    logger.info(
        "workflow_step_end step_key=%s step_title=%r status=success start_time=%s end_time=%s "
        "duration_seconds=%s model=%s input_tokens=%s output_tokens=%s "
        "cache_creation_input_tokens=%s cache_read_input_tokens=%s cache_hit_rate=%.3f cost_usd=%.5f",
        step.key,
        step.title,
        start_time.isoformat(timespec="seconds"),
        end_time.isoformat(timespec="seconds"),
        duration_seconds,
        usage.model,
        usage.input_tokens,
        usage.output_tokens,
        usage.cache_creation_input_tokens,
        usage.cache_read_input_tokens,
        usage.cache_hit_rate,
        usage.cost_usd,
    )
    return result, usage


def _as_model(
    result_map: dict[str, AgentResult],
    key: str,
    model_type: type[
        ProblemFramingOutput
        | DataProfile
        | IssueTreeOutput
        | HypothesisOutput
        | AnalyticsPlannerOutput
        | AnalysisPlanOutput
        | InsightSynthesisOutput
        | FinancialAssumptionOutput
        | CapacityModel
        | ExperimentDesignOutput
        | ExecutiveMemoOutput
        | DeckOutlineOutput
        | CriticOutput
    ],
):
    result = result_map.get(key)
    if result is None:
        return None
    return model_type.model_validate(result.data)

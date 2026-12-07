from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

import streamlit as st

from core.config import MODEL_OPTIONS, AppConfig, model_option
from core.demo_runs import load_demo_runs
from core.run_state import delete_run_state, new_run_id, purge_stale_run_states
from core.schemas import AnalysisResult, BusinessProblemInput, DataProfile, EconomicsInput, RunUsage
from core.workflow import WORKFLOW_STEPS, ResumeMismatchError, checkpoint_mismatches, run_consulting_workflow
from tools.analysis_tools import (
    get_categorical_columns,
    get_numeric_columns,
    run_eda,
    run_segmentation_analysis,
)
from tools.data_profiler import profile_uploaded_dataset
from utils.app_logging import get_app_logger
from utils.llm_client import (
    AgentCallError,
    AgentContextBudgetError,
    AgentProviderError,
    AgentRefusalError,
    AgentTruncationError,
    RunBudgetExceededError,
)
from utils.startup_validation import StartupValidationResult, validate_startup
from utils.ui_components import (
    apply_design_system,
    render_action_plan,
    render_assumption_table,
    render_confidence_badge,
    render_concise_bullets,
    render_critic_review,
    render_decision_callout,
    render_empty_state,
    render_export_center,
    render_hero,
    render_issue_tree_cards,
    render_metric_card,
    render_option_card,
    render_risk_table,
    render_section_header,
    render_status_badge,
    render_summary_card,
)


TAB_LABELS = {
    "problem_framing": "Problem Framing",
    "issue_tree": "Issue Tree",
    "hypotheses": "Hypotheses",
    "analytics_plan": "Analytics Plan",
    "analysis_plan": "Analysis Plan",
    "insight_synthesis": "Insight Synthesis",
    "financial_assumptions": "Financial Assumptions",
    "capacity_model": "Support Capacity Model",
    "experiment_design": "Pilot Design",
    "executive_memo": "Executive Memo",
    "deck_outline": "Deck Storyline",
    "critic": "Critic Review",
}

SAMPLE_CASES_PATH = Path("examples/sample_cases.json")
EVALUATIONS_PATH = Path("eval_outputs/evaluations.json")
FORM_FIELD_KEYS = {
    "business_problem",
    "geography",
    "budget",
    "target_customers",
    "constraints",
    "expected_output",
}

# Optional structured economics (Phase 0 of ENHANCEMENT_PLAN.md). Every field
# is optional; whatever the user fills in is locked as management-provided by
# core/economics_intake.py and never overwritten by the financial engine.
ECONOMICS_NUMBER_KEYS = {
    "econ_baseline_price_per_month",
    "econ_new_price_per_month",
    "econ_addressable_customers",
    "econ_gross_margin_pct",
    "econ_one_off_investment",
    "econ_monthly_fixed_cost",
    "econ_marketing_spend_total",
    "econ_budget_ceiling",
    "econ_monthly_churn_pct",
    "econ_expected_conversion_pct",
    "econ_ramp_months",
    "econ_tickets_per_customer_per_month",
    "econ_monthly_ticket_buffer",
    "econ_experiment_alpha",
    "econ_experiment_power",
    "econ_experiment_mde_pp",
}
ECONOMICS_TEXT_KEYS = {"econ_currency"}
ECONOMICS_SELECT_KEYS = {"econ_revenue_basis"}
ECONOMICS_FIELD_KEYS = ECONOMICS_NUMBER_KEYS | ECONOMICS_TEXT_KEYS | ECONOMICS_SELECT_KEYS

_ECONOMICS_SAMPLE_CASE_MAP = {
    "econ_currency": "currency",
    "econ_revenue_basis": "revenue_basis",
    "econ_baseline_price_per_month": "baseline_price_per_month",
    "econ_new_price_per_month": "new_price_per_month",
    "econ_addressable_customers": "addressable_customers",
    "econ_gross_margin_pct": "gross_margin_pct",
    "econ_one_off_investment": "one_off_investment",
    "econ_monthly_fixed_cost": "monthly_fixed_cost",
    "econ_marketing_spend_total": "marketing_spend_total",
    "econ_budget_ceiling": "budget_ceiling",
    "econ_horizon_months": "horizon_months",
    "econ_monthly_churn_pct": "monthly_churn_pct",
    "econ_expected_conversion_pct": "expected_conversion_pct",
    "econ_ramp_months": "ramp_months",
    "econ_tickets_per_customer_per_month": "tickets_per_customer_per_month",
    "econ_monthly_ticket_buffer": "monthly_ticket_buffer",
    "econ_experiment_alpha": "experiment_alpha",
    "econ_experiment_power": "experiment_power",
    "econ_experiment_mde_pp": "experiment_mde_pp",
}


st.set_page_config(
    page_title="AI Consulting Operating System",
    layout="wide",
)


def initialize_state() -> None:
    if "outputs" not in st.session_state:
        st.session_state.outputs = None
    if "report" not in st.session_state:
        st.session_state.report = None
    if "business_input" not in st.session_state:
        st.session_state.business_input = None
    if "error" not in st.session_state:
        st.session_state.error = None
    if "selected_sample_case" not in st.session_state:
        st.session_state.selected_sample_case = "Start from a blank case"
    if "uploaded_dataframe" not in st.session_state:
        st.session_state.uploaded_dataframe = None
    if "data_profile" not in st.session_state:
        st.session_state.data_profile = None
    if "uploaded_file_signature" not in st.session_state:
        st.session_state.uploaded_file_signature = None
    if "dataset_uploader_key" not in st.session_state:
        st.session_state.dataset_uploader_key = 0
    if "analysis_results" not in st.session_state:
        st.session_state.analysis_results = []
    if "run_mode" not in st.session_state:
        # Default to whichever mode can actually run: a deployment with no key
        # configured comes up in Demo rather than showing an error.
        st.session_state.run_mode = (
            "Demo (replay a recorded run)"
            if load_demo_runs() and not AppConfig.from_env().has_api_key
            else "Live (calls the API)"
        )
    if "last_run_usage" not in st.session_state:
        st.session_state.last_run_usage = None
    if "pending_run_id" not in st.session_state:
        # Set when a run fails partway through, so the checkpoint written by
        # core/workflow.py can be resumed instead of re-running (and re-billing)
        # every already-completed step. See C2 in AUDIT_FINDINGS.md.
        st.session_state.pending_run_id = None
    if "hitl_enabled" not in st.session_state:
        st.session_state.hitl_enabled = False
    if "hitl_review" not in st.session_state:
        # Set when a run paused after problem_framing for human review. See
        # AUDIT_FINDINGS.md item 17.
        st.session_state.hitl_review = None
    if "econ_currency" not in st.session_state:
        st.session_state.econ_currency = "THB"
    if "econ_revenue_basis" not in st.session_state:
        st.session_state.econ_revenue_basis = "new_customer"
    if "econ_horizon_months" not in st.session_state:
        st.session_state.econ_horizon_months = 18
    for field_key in ECONOMICS_NUMBER_KEYS:
        if field_key not in st.session_state:
            st.session_state[field_key] = None


def load_sample_cases(path: Path = SAMPLE_CASES_PATH) -> list[dict[str, Any]]:
    if not path.exists():
        return []

    with path.open(encoding="utf-8") as file:
        cases = json.load(file)

    if not isinstance(cases, list):
        return []
    return [case for case in cases if isinstance(case, dict) and case.get("name")]


def apply_sample_case(sample_case: dict[str, Any]) -> None:
    st.session_state.business_problem = sample_case.get("business_problem") or sample_case.get("problem", "")
    st.session_state.geography = sample_case.get("geography", "")
    st.session_state.budget = sample_case.get("budget", "")
    st.session_state.target_customers = sample_case.get("target_customers", "")
    st.session_state.constraints = sample_case.get("constraints", "")
    st.session_state.expected_output = sample_case.get("expected_output", "")

    economics = sample_case.get("economics") or {}
    st.session_state.econ_currency = economics.get("currency", "THB")
    st.session_state.econ_revenue_basis = economics.get("revenue_basis", "new_customer")
    st.session_state.econ_horizon_months = economics.get("horizon_months") or 18
    for form_key, economics_key in _ECONOMICS_SAMPLE_CASE_MAP.items():
        if form_key in ("econ_currency", "econ_revenue_basis", "econ_horizon_months"):
            continue
        st.session_state[form_key] = economics.get(economics_key)


def clear_input_form() -> None:
    for field_key in FORM_FIELD_KEYS:
        st.session_state[field_key] = ""
    for field_key in ECONOMICS_NUMBER_KEYS:
        st.session_state[field_key] = None
    st.session_state.econ_currency = "THB"
    st.session_state.econ_revenue_basis = "new_customer"
    st.session_state.econ_horizon_months = 18


def reset_workspace() -> None:
    st.session_state.outputs = None
    st.session_state.report = None
    st.session_state.business_input = None
    st.session_state.error = None
    st.session_state.selected_sample_case = "Start from a blank case"
    st.session_state.uploaded_dataframe = None
    st.session_state.data_profile = None
    st.session_state.uploaded_file_signature = None
    st.session_state.dataset_uploader_key += 1
    st.session_state.analysis_results = []
    if st.session_state.get("pending_run_id"):
        delete_run_state(st.session_state.pending_run_id)
    st.session_state.pending_run_id = None
    st.session_state.hitl_review = None
    clear_input_form()


def load_evaluations(path: Path = EVALUATIONS_PATH) -> list[dict[str, Any]]:
    if not path.exists():
        return []

    try:
        with path.open(encoding="utf-8") as file:
            evaluations = json.load(file)
    except json.JSONDecodeError:
        return []

    if not isinstance(evaluations, list):
        return []
    return [evaluation for evaluation in evaluations if isinstance(evaluation, dict)]


def save_evaluation(evaluation: dict[str, Any], path: Path = EVALUATIONS_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    evaluations = load_evaluations(path)
    evaluations.append(evaluation)

    with path.open("w", encoding="utf-8") as file:
        json.dump(evaluations, file, indent=2, ensure_ascii=False)


def build_evaluation_record(
    business_input: BusinessProblemInput,
    scores: dict[str, int],
    notes: str,
) -> dict[str, Any]:
    quality_scores = [
        scores["clarity"],
        scores["mece_structure"],
        scores["practicality"],
        scores["data_backed_reasoning"],
        scores["executive_readiness"],
    ]
    return {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "business_problem": business_input.problem,
        "budget": business_input.budget,
        "geography": business_input.geography,
        "scores": scores,
        "average_quality_score": round(sum(quality_scores) / len(quality_scores), 2),
        "notes": notes.strip(),
    }


def configure_streamlit_secrets_environment() -> None:
    for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_MODEL", "ANTHROPIC_MAX_TOKENS", "PROMPTS_DIR"):
        if os.getenv(key):
            continue
        try:
            value = st.secrets.get(key)
        except Exception:
            value = None
        if value:
            os.environ[key] = str(value)


def render_sidebar(config: AppConfig) -> None:
    with st.sidebar:
        st.header("Consulting OS")
        st.caption(
            "AI workspace for accelerating first-pass strategy and analytics work before human review."
        )

        render_sidebar_run_mode()
        render_sidebar_sample_case_selector()
        render_sidebar_dataset_upload()
        render_sidebar_business_summary()

        st.divider()
        render_section_header("Analysis Mode")
        st.caption("Mode: Top-tier strategy workflow with analytics-oriented deliverables")
        render_sidebar_model_picker(config)
        st.checkbox(
            "Review decision framing before running the rest",
            key="hitl_enabled",
            disabled=is_demo_mode(),
            help=(
                "Recommended for high-stakes decisions. Pauses after the first agent frames the "
                "decision question so you can catch a mis-framed problem before eleven more agents "
                "spend time and money analyzing it. The checkpoint used to resume is the same one "
                "that recovers a failed run - nothing already completed is lost either way."
            ),
        )

        render_section_header("Workflow Progress")
        # Derived from WORKFLOW_STEPS rather than hand-listed, so an added or
        # removed step can't silently drift out of sync with the sidebar. See
        # AUDIT_FINDINGS.md finding M3.
        st.markdown(
            "\n".join(f"{index}. {step.title}" for index, step in enumerate(WORKFLOW_STEPS, start=1))
        )

        render_sidebar_export_center()

        st.divider()
        st.button("Reset workspace", use_container_width=True, on_click=reset_workspace)


def render_sidebar_run_mode() -> None:
    """Demo replays a recorded run; Live calls the API and needs a key.

    The deployed app boots into Demo when no key is configured, so a public link
    costs nothing and cannot be taken down by a quota or an outage. A visitor who
    wants a live run pastes their own key below.
    """
    render_section_header("Run Mode")
    demo_runs = load_demo_runs()
    options = ["Demo (replay a recorded run)", "Live (calls the API)"]
    if not demo_runs:
        st.session_state.run_mode = options[1]
        st.caption("No recorded runs found, so only Live mode is available. See `scripts/record_demo_runs.py`.")
        return

    st.radio("Mode", options, key="run_mode", label_visibility="collapsed")
    if st.session_state.run_mode == options[0]:
        st.caption(f"{len(demo_runs)} recorded run(s). No API key needed and no tokens spent.")
    else:
        st.text_input(
            "Anthropic API key",
            key="live_api_key",
            type="password",
            help="Used for this session only. Never stored, logged, or sent anywhere but the Anthropic API.",
            placeholder="Leave blank to use the configured key",
        )


def is_demo_mode() -> bool:
    return str(st.session_state.get("run_mode", "")).startswith("Demo")


def render_sidebar_model_picker(config: AppConfig) -> None:
    """One model for the whole run, on purpose.

    Not because of prompt caching: each of the WORKFLOW_STEPS agents asks for a
    different structured-output schema, and a schema change invalidates the
    cache regardless of model, so cross-agent caching does not happen in this
    pipeline either way (see README "Cost and caching" and AUDIT_FINDINGS.md
    finding C1). One model per run is kept for consistency of tone and
    reasoning quality across a single deliverable, and because a
    `core/run_state.py` resume re-runs a step with the model it started with.
    """
    labels = {option.label: option for option in MODEL_OPTIONS}
    current = model_option(config.model)
    default_index = list(labels).index(current.label) if current else 0
    step_count = len(WORKFLOW_STEPS)

    selected_label = st.selectbox(
        "Model",
        list(labels),
        index=default_index,
        key="model_label",
        disabled=is_demo_mode(),
        help=f"Applies to all {step_count} agents in a run.",
    )
    option = labels[selected_label]
    st.session_state.model_name = option.model_id

    input_rate, output_rate = option.rates()
    st.caption(
        f"`{option.model_id}` · ${input_rate:g} in / ${output_rate:g} out per million tokens · "
        f"{option.context_window // 1000}K context"
    )

    if option.context_window < 400_000:
        st.warning(
            f"{option.label} has a {option.context_window // 1000}K context window. {step_count} agents "
            "accumulate every prior output, so a long brief or an uploaded data profile can "
            "overrun it late in the run.",
            icon="⚠️",
        )

    last_usage = st.session_state.get("last_run_usage")
    if last_usage and last_usage.steps:
        st.caption(
            f"Last run: ${last_usage.cost_usd:.4f} · {last_usage.total_input_tokens:,} input tokens · "
            f"{last_usage.cache_hit_rate:.0%} served from cache"
        )
    st.caption(
        "Cache hit rate is normally 0% across a run - each agent's own output schema "
        "invalidates the cache, independent of which model is selected."
    )


def render_sidebar_sample_case_selector() -> None:
    sample_cases = load_sample_cases()
    if not sample_cases:
        return

    render_section_header("Sample Case Selector")
    options = ["Start from a blank case", *[case["name"] for case in sample_cases]]
    selected = st.selectbox(
        "Sample case",
        options,
        key="selected_sample_case",
        help="Choose a sample to auto-fill the project brief.",
    )
    selected_case = next((case for case in sample_cases if case["name"] == selected), None)
    if st.button("Use sample case", disabled=selected_case is None, use_container_width=True):
        apply_sample_case(selected_case)
        st.rerun()


def render_sidebar_dataset_upload() -> None:
    render_section_header("Dataset Upload")
    existing_profile = st.session_state.get("data_profile")
    if existing_profile:
        st.caption(f"Active profile: {existing_profile.file_name}")
        if st.button("Clear dataset", use_container_width=True):
            st.session_state.uploaded_dataframe = None
            st.session_state.data_profile = None
            st.session_state.uploaded_file_signature = None
            st.session_state.analysis_results = []
            st.session_state.dataset_uploader_key += 1
            st.rerun()

    uploaded_file = st.file_uploader(
        "CSV or XLSX",
        type=["csv", "xlsx"],
        key=f"dataset_upload_{st.session_state.dataset_uploader_key}",
        help="Optional. The app stores the dataframe in session memory and sends only profile metadata to the LLM.",
    )
    if uploaded_file is None:
        return

    signature = (uploaded_file.name, uploaded_file.size)
    if signature == st.session_state.uploaded_file_signature:
        return

    try:
        dataframe, profile = profile_uploaded_dataset(uploaded_file, uploaded_file.name)
    except Exception as exc:
        st.session_state.uploaded_dataframe = None
        st.session_state.data_profile = None
        st.session_state.uploaded_file_signature = None
        st.session_state.analysis_results = []
        st.error(f"Could not profile dataset: {exc}")
        return

    st.session_state.uploaded_dataframe = dataframe
    st.session_state.data_profile = profile
    st.session_state.analysis_results = []
    st.session_state.uploaded_file_signature = signature
    st.success(f"Profiled {profile.row_count:,} rows x {profile.column_count:,} columns.")


def render_sidebar_business_summary() -> None:
    render_section_header("Business Input Summary")
    problem = st.session_state.get("business_problem") or "No project brief yet."
    geography = st.session_state.get("geography") or "Not specified"
    budget = st.session_state.get("budget") or "Not specified"
    st.caption(problem[:180])
    st.markdown(f"**Geography:** {geography}")
    st.markdown(f"**Budget:** {budget}")


def render_sidebar_export_center() -> None:
    report = st.session_state.report
    if not report:
        return

    st.divider()
    render_section_header("Export Center")
    render_export_center(report)


def render_startup_status(validation: StartupValidationResult, config: AppConfig) -> None:
    with st.sidebar:
        st.divider()
        render_section_header("Health")
        if validation.is_ready:
            st.success("Startup checks passed.")
        else:
            st.warning("Startup checks need attention.")

        if config.has_api_key:
            st.caption("Anthropic API key is configured.")
        else:
            st.caption("Anthropic API key is not configured. Demo mode still works.")

        with st.expander("Startup checks"):
            for name, passed in validation.checks.items():
                status = "OK" if passed else "Needs attention"
                st.write(f"{name}: {status}")
            for warning in validation.warnings:
                st.warning(warning)


def render_input_form() -> BusinessProblemInput | None:
    with st.form("business_problem_form"):
        render_section_header(
            "Project Brief",
            "Define the strategic question, operating context, and expected first-pass work product.",
        )
        problem = st.text_area(
            "Business problem",
            placeholder="Example: Should we launch a premium subscription tier for SMB customers?",
            height=120,
            key="business_problem",
        )

        col1, col2 = st.columns(2)
        with col1:
            geography = st.text_input("Geography", placeholder="Example: United States", key="geography")
            budget = st.text_input("Budget", placeholder="Example: $500k launch budget", key="budget")
            target_customers = st.text_area(
                "Target customers",
                placeholder="Example: B2B SaaS companies with 20-250 employees",
                height=100,
                key="target_customers",
            )
        with col2:
            constraints = st.text_area(
                "Constraints",
                placeholder="Example: Must launch in 90 days; no new engineering hires",
                height=100,
                key="constraints",
            )
            expected_output = st.text_area(
                "Expected output",
                placeholder="Example: A go/no-go recommendation with financial assumptions",
                height=100,
                key="expected_output",
            )

        economics = render_economics_inputs()

        submitted = st.form_submit_button("Run consulting workflow", type="primary", use_container_width=True)

    st.button("Clear project brief", use_container_width=True, on_click=clear_input_form)

    if not submitted:
        return None

    if not problem.strip():
        st.warning("Please enter a business problem before running the analysis.")
        return None

    return BusinessProblemInput(
        problem=problem.strip(),
        budget=budget.strip() or "Not specified",
        geography=geography.strip() or "Not specified",
        target_customers=target_customers.strip() or "Not specified",
        constraints=constraints.strip() or "Not specified",
        expected_output=expected_output.strip() or "Not specified",
        economics=economics,
    )


def render_economics_inputs() -> EconomicsInput | None:
    """Optional structured economics (ENHANCEMENT_PLAN.md Phase 0). Every field
    left blank is filled by the financial-drivers agent and labelled an
    assumption; anything entered here is locked as management-provided and
    feeds the deterministic financial engine (Phase 1) directly. Returns None
    only when every field is at its default, so a run with no economics
    supplied renders identically to today's run.
    """
    with st.expander("Economics (optional — improves financial rigour)", expanded=False):
        st.caption(
            "Every field here is optional. What you fill in is locked as management-provided "
            "and used directly by the financial model. Anything left blank is filled with a "
            "clearly labeled assumption."
        )

        pricing_col, volume_col = st.columns(2)
        with pricing_col:
            st.markdown("**Pricing**")
            currency = st.text_input("Currency", key="econ_currency")
            revenue_basis = st.selectbox(
                "Revenue basis",
                options=["new_customer", "incremental_upgrade", "mixed"],
                key="econ_revenue_basis",
                help=(
                    "Incremental upgrade: customers already pay a baseline price and would "
                    "upgrade to a new price - the relevant revenue is the delta, not the full "
                    "new price."
                ),
            )
            baseline_price = st.number_input(
                "Baseline price / month (what customers already pay)",
                key="econ_baseline_price_per_month",
                value=None,
                min_value=0.0,
                step=1.0,
            )
            new_price = st.number_input(
                "New / offer price per month",
                key="econ_new_price_per_month",
                value=None,
                min_value=0.0,
                step=1.0,
            )

        with volume_col:
            st.markdown("**Volume**")
            addressable_customers = st.number_input(
                "Addressable customers",
                key="econ_addressable_customers",
                value=None,
                min_value=0,
                step=1,
            )
            expected_conversion_pct = st.number_input(
                "Expected conversion %",
                key="econ_expected_conversion_pct",
                value=None,
                min_value=0.0,
                max_value=100.0,
                step=0.5,
            )
            ramp_months = st.number_input(
                "Ramp months to steady state",
                key="econ_ramp_months",
                value=None,
                min_value=0,
                step=1,
            )
            monthly_churn_pct = st.number_input(
                "Monthly churn %",
                key="econ_monthly_churn_pct",
                value=None,
                min_value=0.0,
                max_value=100.0,
                step=0.5,
            )

        cost_col, ops_col = st.columns(2)
        with cost_col:
            st.markdown("**Cost**")
            gross_margin_pct = st.number_input(
                "Gross margin %",
                key="econ_gross_margin_pct",
                value=None,
                min_value=0.0,
                max_value=100.0,
                step=1.0,
            )
            one_off_investment = st.number_input(
                "One-off investment",
                key="econ_one_off_investment",
                value=None,
                min_value=0.0,
                step=1000.0,
            )
            monthly_fixed_cost = st.number_input(
                "Monthly fixed cost",
                key="econ_monthly_fixed_cost",
                value=None,
                min_value=0.0,
                step=1000.0,
            )
            marketing_spend_total = st.number_input(
                "Marketing spend (total)",
                key="econ_marketing_spend_total",
                value=None,
                min_value=0.0,
                step=1000.0,
            )
            budget_ceiling = st.number_input(
                "Budget ceiling",
                key="econ_budget_ceiling",
                value=None,
                min_value=0.0,
                step=1000.0,
            )

        with ops_col:
            st.markdown("**Operations**")
            horizon_months = st.number_input(
                "Model horizon (months)", key="econ_horizon_months", min_value=1, max_value=60, step=1
            )
            tickets_per_customer = st.number_input(
                "Support tickets / customer / month",
                key="econ_tickets_per_customer_per_month",
                value=None,
                min_value=0.0,
                step=0.1,
            )
            monthly_ticket_buffer = st.number_input(
                "Monthly support ticket buffer (spare capacity)",
                key="econ_monthly_ticket_buffer",
                value=None,
                min_value=0.0,
                step=1.0,
            )

        with st.expander("Pilot statistics (advanced - defaults to alpha 0.05, power 80%, MDE 3pp)", expanded=False):
            st.caption(
                "Optional. Leave blank to use the pilot-design engine's defaults. Override when a "
                "3-percentage-point minimum detectable effect is unrealistic for this business's "
                "conversion baseline."
            )
            stats_col1, stats_col2, stats_col3 = st.columns(3)
            with stats_col1:
                experiment_alpha = st.number_input(
                    "Significance level (alpha)",
                    key="econ_experiment_alpha",
                    value=None,
                    min_value=0.001,
                    max_value=0.5,
                    step=0.01,
                )
            with stats_col2:
                experiment_power = st.number_input(
                    "Statistical power",
                    key="econ_experiment_power",
                    value=None,
                    min_value=0.5,
                    max_value=0.999,
                    step=0.05,
                )
            with stats_col3:
                experiment_mde_pp = st.number_input(
                    "Minimum detectable effect (percentage points)",
                    key="econ_experiment_mde_pp",
                    value=None,
                    min_value=0.001,
                    max_value=0.5,
                    step=0.01,
                )

    all_blank = all(
        st.session_state.get(field_key) is None for field_key in ECONOMICS_NUMBER_KEYS
    )
    if all_blank:
        return None

    return EconomicsInput(
        currency=currency.strip() or "THB",
        revenue_basis=revenue_basis,
        baseline_price_per_month=baseline_price or None,
        new_price_per_month=new_price or None,
        addressable_customers=int(addressable_customers) if addressable_customers else None,
        gross_margin_pct=gross_margin_pct or None,
        one_off_investment=one_off_investment or None,
        monthly_fixed_cost=monthly_fixed_cost or None,
        marketing_spend_total=marketing_spend_total or None,
        budget_ceiling=budget_ceiling or None,
        horizon_months=int(horizon_months) if horizon_months else 18,
        monthly_churn_pct=monthly_churn_pct or None,
        expected_conversion_pct=expected_conversion_pct or None,
        ramp_months=int(ramp_months) if ramp_months else None,
        tickets_per_customer_per_month=tickets_per_customer or None,
        monthly_ticket_buffer=monthly_ticket_buffer or None,
        experiment_alpha=experiment_alpha or None,
        experiment_power=experiment_power or None,
        experiment_mde_pp=experiment_mde_pp or None,
    )


def render_outputs() -> None:
    outputs = st.session_state.outputs
    report = st.session_state.report
    if not outputs or not report:
        return

    st.divider()
    render_section_header(
        "Strategy Workbench",
        "Review the generated first-pass strategy and analytics work product by decision area.",
    )
    render_intelligence_panel(report)
    render_run_summary(report.usage)
    render_main_export_center(report)

    tabs = st.tabs(
        [
            "Overview",
            "Data Profile",
            "Trees",
            "Data & Evidence",
            "Insights",
            "Options",
            "Financials",
            "Capacity",
            "Pilot Design",
            "Risks",
            "Execution",
            "Stakeholders",
            "Deck Storyline",
            "Partner Review",
        ]
    )

    with tabs[0]:
        render_overview_tab(report)
    with tabs[1]:
        render_data_profile_tab(report)
    with tabs[2]:
        render_trees_tab(report)
    with tabs[3]:
        render_data_evidence_tab(report)
    with tabs[4]:
        render_insight_synthesis_tab(report)
    with tabs[5]:
        render_strategic_options_tab(report)
    with tabs[6]:
        render_financials_tab(report)
    with tabs[7]:
        render_capacity_tab(report)
    with tabs[8]:
        render_pilot_design_tab(report)
    with tabs[9]:
        render_risks_tab(report)
    with tabs[10]:
        render_execution_tab(report)
    with tabs[11]:
        render_stakeholder_lens_tab(report)
    with tabs[12]:
        render_deck_outline_tab(report)
    with tabs[13]:
        render_critic_review_tab(report)


def render_run_summary(usage: RunUsage) -> None:
    """What the run actually cost, per agent.

    Every figure here is what the API reported: no estimates, no per-token
    guesses. `cache_read` is normally 0 for every agent in a run: each agent
    asks for a different structured-output schema, and a schema change
    invalidates the cache regardless of how identical the surrounding content
    is (confirmed live - see README "Cost and caching" and AUDIT_FINDINGS.md
    finding C1). A nonzero read here would only be expected from a
    `core/run_state.py` resume, where the same step is retried with the same
    schema shortly after a failure.
    """
    if not usage.steps:
        return

    render_section_header(
        "Run Cost",
        "Tokens, cache hits, latency, and cost per agent, as reported by the API.",
    )
    cols = st.columns(4)
    with cols[0]:
        render_metric_card("Cost", f"${usage.cost_usd:.4f}")
    with cols[1]:
        render_metric_card("Input tokens", f"{usage.total_input_tokens:,}")
    with cols[2]:
        render_metric_card("Cache hit rate", f"{usage.cache_hit_rate:.0%}")
    with cols[3]:
        render_metric_card("Wall clock", f"{usage.latency_seconds:.1f}s")

    with st.expander("Per-agent breakdown"):
        st.dataframe(
            [
                {
                    "Agent": step.step_title,
                    "Model": step.model,
                    "Input": f"{step.input_tokens:,}",
                    "Cache write": f"{step.cache_creation_input_tokens:,}",
                    "Cache read": f"{step.cache_read_input_tokens:,}",
                    "Output": f"{step.output_tokens:,}",
                    "Cache hit": f"{step.cache_hit_rate:.0%}",
                    "Latency": f"{step.latency_seconds:.1f}s",
                    "Cost": f"${step.cost_usd:.4f}",
                }
                for step in usage.steps
            ],
            use_container_width=True,
            hide_index=True,
        )
        st.caption(
            "Cache reads bill at roughly a tenth of the input rate and cache writes at "
            "roughly 1.25x, which is why the cost column does not track the raw token counts."
        )


def render_main_export_center(report) -> None:
    render_section_header(
        "Export Center",
        "Download the first-pass consulting work product as Markdown or PowerPoint for human review.",
    )
    render_export_center(report)
    st.caption("PowerPoint export generates an executive-style `.pptx` deck from the final report.")


def render_intelligence_panel(report) -> None:
    critic_score = report.critic.overall_score if report.critic else None
    confidence = _confidence_label(critic_score)
    assumptions_count = len(report.assumption_register)
    risks_count = len(report.executive_memo.risks_and_mitigations) if report.executive_memo else 0
    data_gaps_count = len(report.data_gaps)
    revision_status = _revision_status(critic_score, data_gaps_count)

    metric_cols = st.columns(6)
    with metric_cols[0]:
        render_metric_card("Critic Score", f"{critic_score}/5" if critic_score else "N/A")
    with metric_cols[1]:
        render_metric_card("Confidence", confidence)
        render_confidence_badge(confidence)
    with metric_cols[2]:
        render_metric_card("Assumptions", str(assumptions_count))
    with metric_cols[3]:
        render_metric_card("Risks", str(risks_count))
    with metric_cols[4]:
        render_metric_card("Data Gaps", str(data_gaps_count))
    with metric_cols[5]:
        render_metric_card("Revision Status", revision_status)


def render_overview_tab(report) -> None:
    render_section_header("Overview", "Executive summary, decision question, and business context for review.")
    if report.problem_framing:
        render_decision_callout(report.problem_framing.decision_question)
        render_scq(report)
    summary_bullets = []
    if report.executive_memo:
        summary_bullets.append(f"Recommendation: {report.executive_memo.recommendation}")
        summary_bullets.extend(report.executive_memo.rationale)
    if report.critic:
        summary_bullets.append(f"Critic review: {report.critic.overall_score}/5 - {report.critic.final_verdict}")
    render_summary_card("Executive Summary", summary_bullets)
    if report.problem_framing:
        with st.expander("Success criteria and key unknowns"):
            st.markdown("**Success Criteria**")
            _render_bullets(report.problem_framing.success_criteria)
            st.markdown("**Key Unknowns**")
            _render_bullets(report.problem_framing.key_unknowns)
    st.markdown("### Key Business Objective")
    st.write(report.key_business_objective or "Not provided.")
    with st.expander("Situation / context"):
        _render_bullets(report.situation_context)
    render_section_header("Expected Impact", "Assumption-led until validated with uploaded data or source evidence.")
    render_concise_bullets(report.expected_impact)


def render_scq(report) -> None:
    scq = report.problem_framing.scq
    rows = [
        {"Element": "Situation", "Content": scq.situation or "Not provided."},
        {"Element": "Complication", "Content": scq.complication or "Not provided."},
        {"Element": "Question", "Content": scq.question or report.problem_framing.decision_question},
    ]
    st.markdown("### SCQ")
    st.dataframe(rows, use_container_width=True, hide_index=True)


def render_data_profile_tab(report) -> None:
    profile = report.data_profile or st.session_state.get("data_profile")
    render_section_header("Data Profile", "Uploaded dataset metadata and summarized statistics.")
    if not profile:
        render_empty_state("No dataset uploaded", "The consulting workflow can run in text-only mode without a dataset.")
        return
    render_data_profile(profile)
    render_analytics_workbench()


def render_data_profile(profile: DataProfile) -> None:
    metric_cols = st.columns(4)
    with metric_cols[0]:
        render_metric_card("File", profile.file_name)
    with metric_cols[1]:
        render_metric_card("Rows", f"{profile.row_count:,}")
    with metric_cols[2]:
        render_metric_card("Columns", f"{profile.column_count:,}")
    with metric_cols[3]:
        render_metric_card("Duplicates", f"{profile.duplicate_row_count:,}")

    render_section_header("Columns")
    st.dataframe(
        [
            {
                "Column": column,
                "Type": profile.inferred_dtypes.get(column, ""),
                "Missing": profile.missing_values.get(column, 0),
                "Missing %": profile.missing_percentages.get(column, 0),
            }
            for column in profile.column_names
        ],
        use_container_width=True,
        hide_index=True,
    )

    with st.expander("Numeric summary"):
        st.dataframe(_dict_table(profile.numeric_summary), use_container_width=True, hide_index=True)
    with st.expander("Categorical summary"):
        st.dataframe(_dict_table(profile.categorical_summary), use_container_width=True, hide_index=True)
    with st.expander("Sample rows"):
        st.dataframe(profile.sample_rows, use_container_width=True, hide_index=True)

    render_section_header("Data Quality Notes")
    render_concise_bullets(profile.data_quality_notes)
    render_section_header("Possible Analysis Suggestions")
    render_concise_bullets(profile.possible_analysis_suggestions)


def render_analytics_workbench() -> None:
    dataframe = st.session_state.get("uploaded_dataframe")
    if dataframe is None or dataframe.empty:
        return

    render_section_header(
        "Analytics Workbench",
        "Run focused, predefined pandas analysis templates on the uploaded dataset.",
    )
    numeric_columns = get_numeric_columns(dataframe)
    categorical_columns = get_categorical_columns(dataframe)
    all_columns = [str(column) for column in dataframe.columns]

    analysis_options = [
        "Data Exploration",
        "Segmentation Analysis",
    ]
    selected = st.selectbox("Analysis type", analysis_options, key="analysis_workbench_type")
    st.caption(_analysis_availability_note(selected, numeric_columns, categorical_columns))

    result = None
    if selected == "Data Exploration":
        if st.button("Run data exploration", type="primary"):
            result = run_eda(dataframe)
    elif selected == "Segmentation Analysis":
        segment_col = st.selectbox("Segment column", categorical_columns or all_columns, key="segmentation_segment_col")
        metric_col = st.selectbox("Metric column", numeric_columns or all_columns, key="segmentation_metric_col")
        weight_options = ["None", *numeric_columns]
        weight_col = st.selectbox("Optional weight column", weight_options, key="segmentation_weight_col")
        min_segment_size = st.number_input(
            "Minimum segment size",
            min_value=1,
            max_value=max(1, len(dataframe)),
            value=min(5, max(1, len(dataframe))),
            step=1,
            key="segmentation_min_segment_size",
        )
        if st.button("Run segmentation", type="primary"):
            result = run_segmentation_analysis(
                dataframe,
                segment_col,
                metric_col,
                None if weight_col == "None" else weight_col,
                int(min_segment_size),
            )

    if result:
        _save_analysis_result(result)
        st.success("Analysis result saved in session state.")
        render_analysis_result(result)

    saved_results = st.session_state.get("analysis_results", [])
    if saved_results:
        with st.expander(f"Saved analysis results ({len(saved_results)})", expanded=False):
            for index, saved in enumerate(saved_results, start=1):
                st.markdown(f"### {index}. {saved.title}")
                render_analysis_result(saved)


def render_analysis_result(result: AnalysisResult) -> None:
    if result.analysis_type == "data_exploration":
        render_data_exploration_result(result)
        return
    if result.analysis_type == "segmentation":
        render_segmentation_result(result)
        return

    render_section_header(result.title)
    st.write(result.summary)
    if result.key_metrics:
        st.markdown("### Key Metrics")
        st.dataframe([result.key_metrics], use_container_width=True, hide_index=True)
    if result.result_table:
        st.markdown("### Result Table")
        st.dataframe(result.result_table, use_container_width=True, hide_index=True)
    if result.warnings:
        st.markdown("### Warnings")
        render_concise_bullets(result.warnings)
    if result.limitations:
        st.markdown("### Limitations")
        render_concise_bullets(result.limitations)
    if result.suggested_next_steps:
        st.markdown("### Suggested Next Steps")
        render_concise_bullets(result.suggested_next_steps)


def render_data_exploration_result(result: AnalysisResult) -> None:
    render_section_header(result.title)
    metrics = result.key_metrics or {}
    overview = metrics.get("dataset_overview", {})
    quality = metrics.get("data_quality_assessment", {})
    readiness = metrics.get("business_analysis_readiness", {})
    numeric_profile = metrics.get("numeric_profile", [])
    categorical_profile = metrics.get("categorical_profile", [])
    date_profile = metrics.get("date_profile", [])

    st.write(metrics.get("executive_summary") or result.summary)

    metric_cols = st.columns(5)
    with metric_cols[0]:
        render_metric_card("Rows", f"{overview.get('row_count', 0):,}")
    with metric_cols[1]:
        render_metric_card("Columns", f"{overview.get('column_count', 0):,}")
    with metric_cols[2]:
        render_metric_card("Duplicates", f"{overview.get('duplicate_rows', 0):,}")
    with metric_cols[3]:
        render_metric_card("Memory MB", str(overview.get("memory_usage_mb", "N/A")))
    with metric_cols[4]:
        render_metric_card("Quality Score", f"{quality.get('data_quality_score', 'N/A')}/5")

    tabs = st.tabs(["Overview", "Column Profile", "Numeric", "Categorical", "Dates", "Readiness"])
    with tabs[0]:
        st.markdown("### Dataset Overview")
        st.dataframe([overview], use_container_width=True, hide_index=True)
        st.markdown("### Data Quality Assessment")
        quality_rows = [
            {"Area": "Missing Values", "Finding": _format_list_for_display(quality.get("missing_value_summary", []))},
            {"Area": "Duplicates", "Finding": quality.get("duplicate_summary", "Not provided.")},
            {"Area": "Constant Columns", "Finding": _format_list_for_display(quality.get("constant_columns", []))},
            {"Area": "Near-Constant Columns", "Finding": _format_list_for_display(quality.get("near_constant_columns", []))},
            {"Area": "High-Cardinality Categories", "Finding": _format_list_for_display(quality.get("high_cardinality_categorical_columns", []))},
            {"Area": "Potential ID Columns", "Finding": _format_list_for_display(quality.get("potential_id_columns", []))},
            {"Area": "Potential Leakage Columns", "Finding": _format_list_for_display(quality.get("potential_leakage_columns", []))},
            {"Area": "Suspicious Values", "Finding": _format_list_for_display(quality.get("suspicious_values", []))},
        ]
        st.dataframe(quality_rows, use_container_width=True, hide_index=True)
        if result.warnings:
            st.markdown("### Warnings")
            render_concise_bullets(result.warnings)
    with tabs[1]:
        st.markdown("### Column Profile")
        st.dataframe(result.result_table, use_container_width=True, hide_index=True)
    with tabs[2]:
        st.markdown("### Numeric Profile")
        if numeric_profile:
            st.dataframe(numeric_profile, use_container_width=True, hide_index=True)
        else:
            render_empty_state("No numeric profile", "No numeric columns were detected.")
    with tabs[3]:
        st.markdown("### Categorical Profile")
        if categorical_profile:
            flattened = []
            for row in categorical_profile:
                flattened.append(
                    {
                        "column": row.get("column"),
                        "cardinality": row.get("cardinality"),
                        "top_values": _format_top_values(row.get("top_values", [])),
                        "rare_category_count": row.get("rare_category_count"),
                        "long_tail_warning": row.get("long_tail_warning") or "",
                    }
                )
            st.dataframe(flattened, use_container_width=True, hide_index=True)
        else:
            render_empty_state("No categorical profile", "No categorical columns were detected.")
    with tabs[4]:
        st.markdown("### Date Profile")
        if date_profile:
            st.dataframe(date_profile, use_container_width=True, hide_index=True)
        else:
            render_empty_state("No date profile", "No date-like columns were detected.")
    with tabs[5]:
        st.markdown("### Business Analysis Readiness")
        readiness_rows = [
            {"Readiness Area": "Likely Segmentation Columns", "Columns": _format_list_for_display(readiness.get("likely_segmentation_columns", []))},
            {"Readiness Area": "Likely Target Metrics", "Columns": _format_list_for_display(readiness.get("likely_target_metric_columns", []))},
            {"Readiness Area": "Likely Revenue / Value Columns", "Columns": _format_list_for_display(readiness.get("likely_revenue_value_columns", []))},
            {"Readiness Area": "Likely Conversion / Binary Columns", "Columns": _format_list_for_display(readiness.get("likely_conversion_binary_columns", []))},
            {"Readiness Area": "Likely Date Columns", "Columns": _format_list_for_display(readiness.get("likely_date_columns", []))},
        ]
        st.dataframe(readiness_rows, use_container_width=True, hide_index=True)
        st.markdown("### Suggested Next Analyses")
        render_concise_bullets(readiness.get("suggested_next_analyses", result.suggested_next_steps))

    with st.expander("Limitations"):
        render_concise_bullets(result.limitations)


def render_segmentation_result(result: AnalysisResult) -> None:
    render_section_header(result.title)
    st.write(result.summary)
    metrics = result.key_metrics or {}

    metric_cols = st.columns(5)
    with metric_cols[0]:
        render_metric_card("Segments", str(metrics.get("segment_count", "N/A")))
    with metric_cols[1]:
        render_metric_card("Usable Rows", f"{metrics.get('usable_row_count', 0):,}")
    with metric_cols[2]:
        render_metric_card("Metric Total", str(metrics.get("metric_total", "N/A")))
    with metric_cols[3]:
        render_metric_card("Top 3 Share", f"{metrics.get('top_3_metric_share_pct', 'N/A')}%")
    with metric_cols[4]:
        render_metric_card("Min Size", str(metrics.get("minimum_segment_size", "N/A")))

    tabs = st.tabs(["Summary", "Top / Bottom", "Interpretation", "Scoring"])
    with tabs[0]:
        st.markdown("### Segment Summary Table")
        st.dataframe(result.result_table, use_container_width=True, hide_index=True)
        if result.warnings:
            st.markdown("### Warnings")
            render_concise_bullets(result.warnings)
    with tabs[1]:
        st.markdown("### Top 5 By Performance")
        _render_optional_dataframe(metrics.get("top_segments_by_performance", []), "No reliable top-performance segments.")
        st.markdown("### Top 5 By Total Contribution")
        _render_optional_dataframe(metrics.get("top_segments_by_total_contribution", []), "No contribution segments available.")
        st.markdown("### Bottom 5 By Performance")
        _render_optional_dataframe(metrics.get("bottom_segments_by_performance", []), "No reliable bottom-performance segments.")
        st.markdown("### Insufficient Sample")
        _render_optional_dataframe(metrics.get("segments_with_insufficient_sample", []), "No segments below the minimum size threshold.")
    with tabs[2]:
        interpretation = metrics.get("business_interpretation", {})
        st.markdown("### Attractive Segments")
        render_concise_bullets(interpretation.get("attractive_segments", []))
        st.markdown("### Underperforming Segments")
        render_concise_bullets(interpretation.get("underperforming_segments", []))
        st.markdown("### Requires Validation")
        render_concise_bullets(interpretation.get("segments_requiring_validation", []))
        st.markdown("### Business Actions To Consider")
        render_concise_bullets(interpretation.get("business_actions_to_consider", []))
        st.markdown("### Data Limitations")
        render_concise_bullets(interpretation.get("data_limitations", result.limitations))
    with tabs[3]:
        st.markdown("### Attractiveness Scoring Logic")
        st.write(metrics.get("scoring_logic", "Not provided."))
        st.markdown("### Recommended Actions")
        render_concise_bullets(metrics.get("recommended_actions", result.suggested_next_steps))
        with st.expander("General limitations"):
            render_concise_bullets(result.limitations)


def _save_analysis_result(result: AnalysisResult) -> None:
    st.session_state.analysis_results.append(result)


def render_trees_tab(report) -> None:
    render_section_header("Issue Tree", "MECE-style structure and highest-leverage branches.")
    if not report.issue_tree:
        st.info("Issue tree not generated yet.")
    else:
        render_issue_tree_cards(report.issue_tree)
        with st.expander("Branch logic"):
            st.write(report.issue_tree.branch_logic)
        st.markdown("### Highest-Leverage Branches")
        render_concise_bullets(report.issue_tree.highest_leverage_branches)

    render_section_header("Hypotheses", "Testable beliefs, evidence needs, and decision impact.")
    if not report.hypotheses:
        st.info("Hypotheses not generated yet.")
        return
    tree_rows = [
        {
            "Branch": item.branch,
            "Hypotheses": "; ".join(item.hypotheses),
            "Evidence Needed": "; ".join(item.evidence_needed),
            "Decision Link": item.decision_link,
        }
        for item in report.hypotheses.hypothesis_tree
    ]
    if tree_rows:
        st.markdown("### Hypothesis Tree")
        st.dataframe(tree_rows, use_container_width=True, hide_index=True)
    rows = [
        {
            "Hypothesis": item.hypothesis,
            "Why It Matters": item.why_it_matters,
            "Evidence Needed": item.evidence_needed,
            "Decision Impact": item.potential_decision_impact,
        }
        for item in report.hypotheses.hypotheses
    ]
    st.dataframe(rows, use_container_width=True, hide_index=True)
    st.markdown(f"**Initial lean:** {report.hypotheses.initial_lean}")

    render_section_header("KPI / Driver Tree", "Management KPIs, core drivers, formulas, and data needed.")
    render_kpi_driver_tree(report)


def render_kpi_driver_tree(report) -> None:
    rows = [
        {
            "KPI": item.kpi,
            "Driver": item.driver,
            "Formula / Logic": item.formula_or_logic,
            "Data Needed": item.data_needed,
            "Assumption If No Data": item.assumption_if_no_data,
        }
        for item in report.kpi_driver_tree
    ]
    if rows:
        st.dataframe(rows, use_container_width=True, hide_index=True)
    else:
        render_empty_state("No KPI driver tree", "KPI and driver logic has not been generated yet.")


def render_data_evidence_tab(report) -> None:
    render_analytics_plan(report)

    render_section_header("Data Request List", "Data needed to separate validated findings from assumptions.")
    data_rows = [
        {
            "Data": item.data_name,
            "Purpose": item.purpose,
            "Owner": item.owner,
            "Priority": item.priority,
            "Required Fields": "; ".join(item.required_fields),
            "Assumption If Missing": item.assumption_if_missing,
        }
        for item in report.data_request_list
    ]
    if data_rows:
        st.dataframe(data_rows, use_container_width=True, hide_index=True)
    else:
        render_empty_state("No data requests", "Data requests have not been generated yet.")

    render_section_header("Evidence Register", "Findings are labeled as data-backed or assumption-led.")
    evidence_rows = [
        {
            "Claim": item.claim,
            "Evidence": item.evidence,
            "Source": item.source,
            "Data-Backed": "Yes" if item.data_backed else "No - assumption-led",
            "Strength": item.strength,
            "Implication": item.implication,
        }
        for item in report.evidence_register
    ]
    if evidence_rows:
        st.dataframe(evidence_rows, use_container_width=True, hide_index=True)
    else:
        render_empty_state("No evidence register", "Evidence items have not been generated yet.")

    render_section_header("Assumption Register", "Open assumptions that require validation before high-stakes decisions.")
    render_assumption_table(report.assumption_register)


def render_analytics_plan(report) -> None:
    render_section_header(
        "Analytics Plan",
        "Hypotheses translated into analytical questions, metrics, data fields, and methods.",
    )
    if not report.analytics_plan or not report.analytics_plan.plan:
        render_empty_state("No analytics plan", "Analytics planner output has not been generated yet.")
        return
    st.caption(report.analytics_plan.summary)
    rows = [
        {
            "Hypothesis": item.hypothesis,
            "Analytical Question": item.analytical_question,
            "Metric Needed": item.business_metric_needed,
            "Data Fields": "; ".join(item.data_fields_needed),
            "Method": item.recommended_analysis_method,
            "Expected Output": item.expected_output,
            "Decision Relevance": item.decision_relevance,
            "Priority": item.priority.title(),
            "Limitations / Assumptions": item.limitations_or_assumptions,
        }
        for item in report.analytics_plan.plan
    ]
    st.dataframe(rows, use_container_width=True, hide_index=True)


def render_insight_synthesis_tab(report) -> None:
    render_section_header(
        "Insight Synthesis",
        "Consulting-grade insights synthesized from the business context, data profile, and saved predefined analyses.",
    )
    synthesis = report.insight_synthesis
    if not synthesis:
        render_empty_state("No insight synthesis", "Insight synthesis has not been generated yet.")
        return

    metric_cols = st.columns(2)
    with metric_cols[0]:
        render_metric_card("Confidence", synthesis.confidence_level.title())
        render_confidence_badge(synthesis.confidence_level.title())
    with metric_cols[1]:
        render_metric_card("Hypotheses Assessed", str(len(synthesis.hypothesis_support_status)))

    render_summary_card("Key Insights", synthesis.key_insights)

    st.markdown("### Observations")
    render_concise_bullets(synthesis.observations)

    st.markdown("### Supporting Evidence")
    render_concise_bullets(synthesis.supporting_evidence)

    st.markdown("### Business Implications")
    render_concise_bullets(synthesis.business_implications)

    st.markdown("### Recommended Actions")
    render_concise_bullets(synthesis.recommended_actions)

    st.markdown("### Hypothesis Support Status")
    status_rows = [
        {
            "Hypothesis": item.hypothesis,
            "Status": item.status.replace("_", " ").title(),
            "Rationale": item.rationale,
        }
        for item in synthesis.hypothesis_support_status
    ]
    if status_rows:
        st.dataframe(status_rows, use_container_width=True, hide_index=True)
    else:
        render_empty_state("No hypothesis support assessment", "The synthesis did not include hypothesis support statuses.")

    with st.expander("Limitations"):
        render_concise_bullets(synthesis.limitations)


def render_strategic_options_tab(report) -> None:
    render_section_header("Strategic Options", "Alternative paths, tradeoffs, and management implications.")
    rows = [
        {
            "Option": item.option,
            "Description": item.description,
            "Upside": item.upside,
            "Downside": item.downside,
            "Expected Impact": item.expected_impact,
            "Investment": item.investment_required,
            "Confidence": item.confidence_level,
            "Decision Implication": item.decision_implication,
        }
        for item in report.strategic_options
    ]
    if not rows:
        render_empty_state("No strategic options", "Strategic options have not been generated yet.")
    option_cols = st.columns(3) if report.strategic_options else []
    for index, option in enumerate(report.strategic_options[:3]):
        with option_cols[index % 3]:
            render_option_card(option)
    with st.expander("Strategic options comparison table"):
        if rows:
            st.dataframe(rows, use_container_width=True, hide_index=True)
    st.markdown("### Market / Customer / Competitor Considerations")
    render_concise_bullets(report.market_customer_competitor_considerations, expander_label="More considerations")


def render_financials_tab(report) -> None:
    render_section_header("Financials", "Directional financial logic, scenarios, and assumptions for validation.")
    if not report.financial_assumptions:
        st.info("Financial assumptions not generated yet.")
        return
    st.markdown("### Financial Assumptions")
    render_assumption_table(report.financial_assumptions.assumptions)
    scenarios = [
        {
            "Scenario": item.scenario,
            "Revenue": item.revenue,
            "Gross Margin": item.gross_margin,
            "Break-Even Units": item.break_even_units,
            "Operating Profit": item.operating_profit,
        }
        for item in report.financial_assumptions.scenarios
    ]
    st.markdown("### Scenario Analysis")
    st.dataframe(scenarios, use_container_width=True, hide_index=True)
    st.markdown("### Sensitivities")
    render_concise_bullets(report.financial_assumptions.sensitivities)


def render_capacity_tab(report) -> None:
    render_section_header(
        "Support Capacity Model",
        "Effective ticket demand, safe supportable-customer ceilings, and a wave-by-wave rollout plan - "
        "not the naive ticket-buffer-divided-by-one heuristic.",
    )
    model = report.capacity_model
    if not model:
        st.info("Capacity model not generated yet.")
        return

    cols = st.columns(3)
    with cols[0]:
        render_metric_card(
            "Max customers (steady state)",
            f"{model.max_supportable_customers_steady_state:,.0f}"
            if model.max_supportable_customers_steady_state is not None
            else "Not computed",
        )
    with cols[1]:
        render_metric_card(
            "Max customers (during onboarding)",
            f"{model.max_supportable_customers_during_onboarding:,.0f}"
            if model.max_supportable_customers_during_onboarding is not None
            else "Not computed",
        )
    with cols[2]:
        utilisation = model.utilisation_at_stop_trigger_pct
        render_metric_card(
            "Utilisation at a 90%-of-buffer stop trigger",
            f"{utilisation * 100:.0f}%" if utilisation is not None else "Not computed",
        )

    if model.warnings:
        st.markdown("### Warnings")
        render_concise_bullets(model.warnings)

    if model.waves:
        st.markdown("### Wave-By-Wave Rollout Plan")
        st.dataframe(
            [
                {
                    "Wave": wave.wave_number,
                    "Month": wave.month,
                    "Customers Added": wave.customers_added,
                    "Cumulative Customers": wave.cumulative_customers,
                    "Peak Utilisation": f"{wave.peak_utilisation_pct * 100:.0f}%",
                    "Safe": "Yes" if wave.safe else "No",
                }
                for wave in model.waves
            ],
            use_container_width=True,
            hide_index=True,
        )


def render_pilot_design_tab(report) -> None:
    render_section_header(
        "Pilot Design",
        "A commercial smoke test and a controlled product beta, with sample size, power, and feasibility "
        "computed from the offers, conversion, and target you and the model provided.",
    )
    design = report.experiment_design
    if not design:
        st.info("Pilot design not generated yet.")
        return

    for label, experiment in (("Commercial Smoke Test", design.smoke_test), ("Product Beta", design.beta_test)):
        st.markdown(f"### {label}")
        status = "Feasible" if experiment.feasible else "Not feasible"
        render_status_badge(status, "success" if experiment.feasible else "danger")
        if experiment.infeasibility_reasons:
            render_concise_bullets(experiment.infeasibility_reasons)
        cols = st.columns(4)
        with cols[0]:
            render_metric_card("Offers required", f"{experiment.total_offers_required:,.0f}")
        with cols[1]:
            render_metric_card("Offers available", f"{experiment.offers_available:,.0f}")
        with cols[2]:
            render_metric_card("Sample / arm required", f"{experiment.n_per_arm_required:,}")
        with cols[3]:
            render_metric_card("Sample / arm planned", f"{experiment.n_per_arm_planned:,}")
        if experiment.underpowered:
            st.warning(
                f"Underpowered: achieved power is "
                f"{experiment.achieved_power * 100:.0f}% against a {experiment.power * 100:.0f}% target."
                if experiment.achieved_power is not None
                else "Underpowered: planned sample size is below what is required."
            )
        if experiment.arms:
            st.dataframe(
                [
                    {
                        "Arm": arm.name,
                        "Price": arm.price,
                        "Offers Allocated": arm.offers_allocated,
                        "Expected Conversion": (
                            f"{arm.expected_conversion_pct * 100:.1f}%"
                            if arm.expected_conversion_pct is not None
                            else "Not set"
                        ),
                        "Expected Buyers": arm.expected_buyers,
                    }
                    for arm in experiment.arms
                ],
                use_container_width=True,
                hide_index=True,
            )
        render_concise_bullets(experiment.notes, expander_label="More notes")


def render_risks_tab(report) -> None:
    render_section_header("Risks", "Key risks, business impact, and mitigation plan.")
    if not report.executive_memo:
        st.info("Risks not generated yet.")
        return
    render_risk_table(report.executive_memo.risks_and_mitigations)
    st.markdown("### Data Gaps")
    render_concise_bullets(report.data_gaps, expander_label="More data gaps")


def render_execution_tab(report) -> None:
    render_section_header("Action Plan", "Next 30 / 60 / 90 day execution path.")
    render_action_plan(report.action_plan)
    render_section_header("Decision Roadmap", "Stage gates and validation milestones.")
    render_concise_bullets(report.decision_roadmap)


def render_stakeholder_lens_tab(report) -> None:
    render_section_header("Stakeholder Lens", "How key leaders are likely to evaluate the recommendation.")
    rows = [
        {"Stakeholder": stakeholder, "Likely Lens": "; ".join(items)}
        for stakeholder, items in report.stakeholder_lens.items()
    ]
    st.dataframe(rows, use_container_width=True, hide_index=True)
    render_section_header("Consulting Work Automated", "Repeatable consulting work accelerated by this workflow.")
    render_concise_bullets(report.consulting_work_automated)
    render_section_header("Human Judgment Still Needed", "Areas requiring consultant, operator, or executive review.")
    render_concise_bullets(report.human_judgment_needed)


def render_deck_outline_tab(report) -> None:
    render_section_header("Slide Storyline", "Suggested executive presentation storyline using Pyramid Principle.")
    if not report.deck_outline:
        st.info("Deck outline not generated yet.")
        return
    render_summary_card("Pyramid Principle Storyline", report.deck_outline.pyramid_principle_storyline)
    rows = [
        {
            "#": item.slide_number,
            "Action Title": item.action_title or item.title,
            "So What": item.so_what,
            "Pyramid Role": item.pyramid_role,
            "Suggested Visual": item.suggested_visual,
            "Basis": item.source_note,
        }
        for item in report.deck_outline.slides
    ]
    st.dataframe(rows, use_container_width=True, hide_index=True)
    if report.deck_outline.decisions_requested:
        render_section_header("Decisions Requested", "What the deck asks the audience to approve.")
        render_concise_bullets(report.deck_outline.decisions_requested)


def render_critic_review_tab(report) -> None:
    render_section_header("Critic Review", "Partner-style quality notes plus user evaluation.")
    render_critic_review(report.critic)
    if report.critic and report.critic.red_team_challenges:
        render_section_header("Red Team Challenges", "Objections likely to come from a skeptical senior stakeholder.")
        render_concise_bullets(report.critic.red_team_challenges)
    render_numeric_audit_hints(report)
    st.divider()
    render_evaluation_tab(report.business_input)


def render_numeric_audit_hints(report) -> None:
    """Coarse, non-blocking hint: a number in the memo or deck that does not
    trace to any of the report's own computed canonical figures. Not proof of
    an error - see core/numeric_audit.py for why this is a hint, not a gate."""
    from core.numeric_audit import audit_prose_numbers

    findings = audit_prose_numbers(report)
    if not findings:
        return
    render_section_header(
        "Numeric Audit Hints",
        "Numbers in the memo or deck that do not match any figure the financial, capacity, or pilot "
        "engines actually computed. A coarse check for human review, not proof of an error - see "
        "core/numeric_audit.py.",
    )
    for field_name, values in findings.items():
        st.markdown(f"**{field_name}:** {', '.join(f'{value:,.0f}' for value in values)}")


def _confidence_label(score: int | None) -> str:
    if score is None:
        return "Pending"
    if score >= 4:
        return "High"
    if score == 3:
        return "Medium"
    return "Low"


def _revision_status(score: int | None, data_gaps_count: int) -> str:
    if score is None:
        return "Pending"
    if score >= 4 and data_gaps_count <= 3:
        return "Ready"
    return "Revise"


def _render_bullets(items: list[str]) -> None:
    if not items:
        st.write("Not provided.")
        return
    for item in items:
        st.markdown(f"- {item}")


def render_evaluation_tab(business_input: BusinessProblemInput) -> None:
    render_section_header("Quality Score", "Score the generated first-pass output and maintain a lightweight review history.")
    st.caption("Score the AI-assisted output from 1 to 5. For hallucination risk, 1 means low risk and 5 means high risk.")

    with st.form("evaluation_form"):
        col1, col2 = st.columns(2)
        with col1:
            clarity = st.slider("Clarity", 1, 5, 3)
            mece_structure = st.slider("MECE structure", 1, 5, 3)
            practicality = st.slider("Practicality", 1, 5, 3)
        with col2:
            data_backed_reasoning = st.slider("Data-backed reasoning", 1, 5, 3)
            executive_readiness = st.slider("Executive readiness", 1, 5, 3)
            hallucination_risk = st.slider("Hallucination risk", 1, 5, 3)

        notes = st.text_area(
            "Notes",
            placeholder="Add reviewer notes, concerns, or follow-up actions.",
            height=120,
        )
        submitted = st.form_submit_button("Save evaluation", type="primary")

    if submitted:
        scores = {
            "clarity": clarity,
            "mece_structure": mece_structure,
            "practicality": practicality,
            "data_backed_reasoning": data_backed_reasoning,
            "executive_readiness": executive_readiness,
            "hallucination_risk": hallucination_risk,
        }
        save_evaluation(build_evaluation_record(business_input, scores, notes))
        st.success(f"Evaluation saved to `{EVALUATIONS_PATH}`.")

    st.divider()
    render_section_header("Historical Evaluations")
    evaluations = load_evaluations()
    if not evaluations:
        st.info("No evaluations saved yet.")
        return

    st.dataframe(_evaluation_table_rows(evaluations), use_container_width=True, hide_index=True)


def _evaluation_table_rows(evaluations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for evaluation in reversed(evaluations[-50:]):
        scores = evaluation.get("scores", {})
        rows.append(
            {
                "Timestamp": evaluation.get("timestamp", ""),
                "Business Problem": evaluation.get("business_problem", ""),
                "Clarity": scores.get("clarity", ""),
                "MECE": scores.get("mece_structure", ""),
                "Practicality": scores.get("practicality", ""),
                "Data-Backed": scores.get("data_backed_reasoning", ""),
                "Executive Ready": scores.get("executive_readiness", ""),
                "Hallucination Risk": scores.get("hallucination_risk", ""),
                "Quality Avg": evaluation.get("average_quality_score", evaluation.get("average_score", "")),
                "Notes": evaluation.get("notes", ""),
            }
        )
    return rows


def render_demo_mode() -> None:
    """Replay a recorded run through the same interface a live run uses.

    The step-by-step progress is theatre, but nothing else is: the outputs, the
    tokens, the cache hit rate, the latency and the cost are all the recorded
    run's own. A visitor sees the whole pipeline execute and it cannot break on
    a quota or an outage.
    """
    demo_runs = load_demo_runs()
    if not demo_runs:
        st.warning("No recorded runs are available. Switch to Live mode, or record one first.")
        return

    names = [run.name for run in demo_runs]
    selected_name = st.selectbox("Recorded case", names, key="demo_case")
    selected = next(run for run in demo_runs if run.name == selected_name)

    st.info(
        "Demo mode replays a run that was executed for real against the Claude API. "
        "Every number below came from that run. No API key is needed and no tokens are spent.",
        icon="▶",
    )

    if st.button("Replay this run", use_container_width=False):
        total_steps = max(selected.step_count, 1)
        progress = st.progress(0)
        status = st.empty()
        for index, step in enumerate(selected.report.usage.steps, start=1):
            status.write(f"Completed {index} of {total_steps}: {step.step_title}")
            progress.progress(index / total_steps)
        status.success("Replay complete.")
        st.session_state.report = selected.report
        st.session_state.outputs = selected.report.intermediate_results
        st.session_state.business_input = selected.report.business_input
        st.session_state.last_run_usage = selected.report.usage


def main() -> None:
    initialize_state()
    configure_streamlit_secrets_environment()
    apply_design_system()
    logger = get_app_logger()
    config = AppConfig.from_env()
    if not st.session_state.get("stale_checkpoints_purged"):
        # Abandoned checkpoints hold users' briefs and uploaded data profiles.
        # Once per session is enough; it never raises. See
        # HARNESS_ENGINEERING_PLAN.md finding F9.
        removed = purge_stale_run_states()
        if removed:
            logger.info("run_state_purged removed=%s", removed)
        st.session_state.stale_checkpoints_purged = True
    validation = validate_startup(
        prompts_dir=config.prompts_dir,
        sample_cases_path=SAMPLE_CASES_PATH,
        writable_dirs=(Path("logs"), EVALUATIONS_PATH.parent),
    )
    render_sidebar(config)
    render_startup_status(validation, config)

    render_hero(
        "AI Consulting Operating System",
        "Accelerate first-pass strategy and analytics work with structured problem solving, recommendation drafting, executive deck generation, and partner-style critique.",
    )

    if is_demo_mode():
        render_demo_mode()
        render_outputs()
        return

    if not config.has_api_key and not st.session_state.get("live_api_key"):
        st.error(config.missing_api_key_message)

    render_uploaded_data_profile_preview()
    business_input = render_input_form()

    # A key pasted into the sidebar is session-scoped and takes precedence over
    # whatever the deployment configured, so a visitor can run live without the
    # owner's key ever being involved.
    pasted_key = str(st.session_state.get("live_api_key") or "").strip()
    if pasted_key:
        config = config.with_api_key(pasted_key)

    if st.session_state.get("pending_run_id") and not business_input:
        st.warning(
            "A previous run stopped partway through. Click **Run consulting workflow** again to "
            "resume from the last completed step instead of starting over, or clear it below to "
            "start fresh. Changing the brief, the uploaded data, or the model starts a fresh run "
            "instead, because the completed steps would no longer match."
        )
        if st.button("Discard partial run and start fresh"):
            delete_run_state(st.session_state.pending_run_id)
            st.session_state.pending_run_id = None
            st.rerun()

    hitl_review = st.session_state.get("hitl_review")
    if hitl_review:
        render_hitl_review(hitl_review, config, logger)
    elif business_input and config.has_api_key:
        st.session_state.error = None
        st.session_state.business_input = business_input
        model = st.session_state.get("model_name") or config.model
        workflow_config = config.with_model(model)

        # Reuse the checkpointed run_id from a prior failed attempt so this call
        # resumes from the last completed step instead of re-running (and
        # re-billing) everything from step one. See C2 in AUDIT_FINDINGS.md.
        # Only if the checkpoint was made from this same brief, data, model
        # and prompts - otherwise start fresh (HARNESS_ENGINEERING_PLAN.md F1).
        _drop_pending_run_if_it_no_longer_matches(business_input, workflow_config, logger)
        resuming = bool(st.session_state.get("pending_run_id"))
        run_id = st.session_state.get("pending_run_id") or new_run_id()
        stop_after = "problem_framing" if st.session_state.get("hitl_enabled") else None

        st.divider()
        st.subheader("Running Analysis")
        if resuming:
            st.caption(f"Resuming checkpointed run `{run_id}` from its last completed step.")
        report = _execute_workflow_run(business_input, workflow_config, run_id, stop_after, logger)

        if report is not None and stop_after:
            st.session_state.hitl_review = {
                "run_id": run_id,
                "report": report,
                "business_input": business_input,
                "workflow_config": workflow_config,
            }
            st.rerun()
        elif report is not None:
            st.session_state.report = report
            st.session_state.outputs = report.intermediate_results
            st.session_state.last_run_usage = report.usage
            st.session_state.pending_run_id = None

    render_outputs()


_MISMATCH_LABELS = {
    "input_hash": "business brief or uploaded data",
    "model": "model",
    "prompts_hash": "prompt templates",
    "schemas_hash": "output schemas",
    "manifest_missing": "checkpoint format (saved before this check existed)",
}


def _drop_pending_run_if_it_no_longer_matches(
    business_input: BusinessProblemInput,
    workflow_config: AppConfig,
    logger,
) -> None:
    """Clear `pending_run_id` (and delete its checkpoint) unless resuming it
    would continue the same run. See core/manifest.py."""
    run_id = st.session_state.get("pending_run_id")
    if not run_id:
        return
    mismatches = checkpoint_mismatches(
        run_id,
        business_input,
        workflow_config,
        data_profile=st.session_state.get("data_profile"),
        analysis_results=st.session_state.get("analysis_results", []),
    )
    if mismatches == []:
        return
    if mismatches:
        changed = ", ".join(_MISMATCH_LABELS.get(name, name) for name in mismatches)
        st.info(
            f"The partial run `{run_id}` was made with a different {changed}, so its completed "
            "steps don't apply to this request. Starting a fresh run instead."
        )
        logger.info("resume_skipped run_id=%s mismatches=%s", run_id, ",".join(mismatches))
        delete_run_state(run_id)
    # mismatches is None: the checkpoint is gone (completed, discarded or
    # purged), so there is nothing to resume either.
    st.session_state.pending_run_id = None


# What to tell the user for each AgentProviderError.kind. Retryable kinds keep
# the checkpoint useful as-is; the others need a change first.
_PROVIDER_REMEDIES = {
    "auth": "Check the API key (sidebar, or ANTHROPIC_API_KEY) and run again.",
    "permission": "This key cannot use the selected model. Pick another model (this starts a fresh run) or use a key with access.",
    "not_found": "The selected model was not found. Pick another model (this starts a fresh run).",
    "bad_request": "The API rejected the request. Check the local logs; this usually needs a prompt or code fix, not a retry.",
}
_TRANSIENT_REMEDY = "This is usually temporary. Wait a minute and run again."


def _execute_workflow_run(
    business_input: BusinessProblemInput,
    workflow_config: AppConfig,
    run_id: str,
    stop_after: str | None,
    logger,
) -> Any:
    """Run the workflow (or one gated slice of it) and report progress and
    errors through the Streamlit UI. Returns the report on success, or `None`
    on failure (state and error messaging are already set as a side effect)."""
    progress = st.progress(0)
    status = st.empty()

    try:
        total_steps = len(WORKFLOW_STEPS)

        def update_progress(index, step, output):
            status.write(f"Completed {index} of {total_steps}: {TAB_LABELS.get(output.key, output.title)}")
            progress.progress(index / total_steps)

        with st.spinner("Running the consulting workflow..."):
            report = run_consulting_workflow(
                input_data=business_input,
                config=workflow_config,
                data_profile=st.session_state.get("data_profile"),
                analysis_results=st.session_state.get("analysis_results", []),
                progress_callback=update_progress,
                run_id=run_id,
                stop_after=stop_after,
            )
        status.success("Framing ready for review." if stop_after else "Analysis complete.")
        return report
    except AgentCallError as exc:
        raw_output_path = getattr(exc, "raw_output_path", None)
        st.session_state.pending_run_id = getattr(exc, "run_id", None)
        if isinstance(exc, AgentTruncationError):
            headline = "One agent ran out of output budget before finishing its response."
            remedy = (
                "Raise `ANTHROPIC_MAX_TOKENS` and run again. On Opus 5 that ceiling covers "
                "thinking and response text together, so a long reasoning pass can crowd out "
                "the answer."
            )
        elif isinstance(exc, AgentRefusalError):
            headline = "One agent's request was declined by the model's safety classifiers."
            remedy = (
                "Rephrase the business brief and run again. Server-side fallbacks are on by "
                "default, so this means the fallback model declined it too."
            )
        elif isinstance(exc, AgentContextBudgetError):
            headline = "This run's accumulated context is too large for the selected model."
            remedy = str(exc)
        elif isinstance(exc, RunBudgetExceededError):
            headline = "This run reached its cost cap before finishing."
            remedy = str(exc)
        elif isinstance(exc, AgentProviderError):
            headline = f"The model API call failed: {exc}"
            remedy = _PROVIDER_REMEDIES.get(exc.kind, _TRANSIENT_REMEDY if exc.retryable else "Check the local logs.")
            if exc.request_id:
                remedy += f" (Anthropic request id: `{exc.request_id}`)"
        else:
            headline = "One agent returned output that did not satisfy its schema."
            remedy = "Review the saved output before changing prompts, then run again."

        if st.session_state.pending_run_id:
            remedy += " Completed steps were checkpointed, so running again will resume rather than restart."

        st.session_state.error = headline
        st.error(headline)
        st.info(remedy)
        if raw_output_path:
            st.caption(f"Saved partial output: `{raw_output_path}`")
        logger.warning(
            "streamlit_error status=agent_call_failed raw_output_path=%s error_type=%s error_kind=%s run_id=%s",
            raw_output_path,
            type(exc).__name__,
            getattr(exc, "kind", ""),
            st.session_state.pending_run_id,
        )
        return None
    except ResumeMismatchError as exc:
        # The pre-check in main() normally prevents this; reaching it means
        # the session state changed between the check and the run.
        delete_run_state(exc.run_id)
        st.session_state.pending_run_id = None
        st.session_state.error = "The saved partial run no longer matches this request."
        st.warning("The saved partial run no longer matches this request and was discarded. Run again to start fresh.")
        logger.warning("streamlit_error status=resume_mismatch mismatches=%s", ",".join(exc.mismatches))
        return None
    except ValueError as exc:
        st.session_state.error = str(exc)
        st.session_state.pending_run_id = getattr(exc, "run_id", None)
        st.error(str(exc))
        logger.warning("streamlit_error status=value_error error_type=%s", type(exc).__name__)
        return None
    except RuntimeError as exc:
        st.session_state.error = "The model request failed after retries."
        st.session_state.pending_run_id = getattr(exc, "run_id", None)
        resume_note = (
            " Completed steps were checkpointed - running again will resume rather than restart."
            if st.session_state.pending_run_id
            else ""
        )
        st.error(
            "The model request failed after retries. Please check your network connection and "
            "try again." + resume_note
        )
        logger.warning("streamlit_error status=runtime_error error_type=%s message=%s", type(exc).__name__, exc)
        return None
    except Exception as exc:
        st.session_state.error = "Analysis failed unexpectedly."
        st.session_state.pending_run_id = getattr(exc, "run_id", None)
        resume_note = (
            " Completed steps were checkpointed - running again will resume rather than restart."
            if st.session_state.pending_run_id
            else ""
        )
        st.error(
            "Analysis failed unexpectedly. Please check the local logs for details and try again."
            + resume_note
        )
        logger.exception("streamlit_error status=unexpected error_type=%s", type(exc).__name__)
        return None


def render_hitl_review(hitl_review: dict[str, Any], config: AppConfig, logger) -> None:
    """The human-in-the-loop gate (AUDIT_FINDINGS.md item 17): pause after
    problem framing so a person can catch a mis-framed decision question
    before eleven more agents spend time and money analyzing the wrong
    problem. Piggybacks on the checkpoint/resume machinery built for C2 - the
    partial report's run_id is already checkpointed after problem_framing, so
    "continue" is just a resume with no `stop_after`."""
    report = hitl_review["report"]
    st.divider()
    render_section_header(
        "Review the Decision Framing",
        "Confirm this is the right question before the rest of the workflow runs.",
    )
    if report.problem_framing:
        st.markdown(f"**Decision question:** {report.problem_framing.decision_question}")
        render_scq(report)
        with st.expander("Success criteria and key unknowns", expanded=True):
            st.markdown("**Success Criteria**")
            _render_bullets(report.problem_framing.success_criteria)
            st.markdown("**Key Unknowns**")
            _render_bullets(report.problem_framing.key_unknowns)

    col1, col2 = st.columns(2)
    with col1:
        if st.button("Looks right - continue the analysis", type="primary", use_container_width=True):
            logger.info("hitl_decision decision=approve run_id=%s", hitl_review["run_id"])
            st.session_state.hitl_review = None
            workflow_config = hitl_review["workflow_config"]
            full_report = _execute_workflow_run(
                hitl_review["business_input"], workflow_config, hitl_review["run_id"], None, logger
            )
            if full_report is not None:
                st.session_state.report = full_report
                st.session_state.outputs = full_report.intermediate_results
                st.session_state.last_run_usage = full_report.usage
                st.session_state.pending_run_id = None
            st.rerun()
    with col2:
        if st.button("Edit the business problem and reframe", use_container_width=True):
            # The paused checkpoint will never be resumed; don't leave the
            # user's brief on disk until the retention purge (F9).
            delete_run_state(hitl_review["run_id"])
            logger.info("hitl_decision decision=reframe run_id=%s", hitl_review["run_id"])
            st.session_state.hitl_review = None
            st.session_state.pending_run_id = None
            st.rerun()


def render_uploaded_data_profile_preview() -> None:
    profile = st.session_state.get("data_profile")
    if not profile or st.session_state.get("report"):
        return
    with st.expander(f"Uploaded data profile: {profile.file_name}", expanded=False):
        render_data_profile(profile)
        render_analytics_workbench()


def _dict_table(values: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for name, details in values.items():
        row = {"Column": name}
        row.update(details)
        rows.append(row)
    return rows


def _analysis_availability_note(
    selected: str,
    numeric_columns: list[str],
    categorical_columns: list[str],
) -> str:
    if selected == "Data Exploration":
        return "Available for any uploaded dataframe. Produces column diagnostics, quality warnings, and next-step analysis guidance."
    if selected == "Segmentation Analysis":
        return f"Requires one segment/group column and one numeric metric column. Found {len(categorical_columns)} categorical and {len(numeric_columns)} numeric columns."
    return "Select an analysis mode."


def _format_list_for_display(values: object) -> str:
    if not values:
        return "None detected."
    if isinstance(values, list):
        return "; ".join(str(value) for value in values) if values else "None detected."
    return str(values)


def _format_top_values(values: object) -> str:
    if not isinstance(values, list) or not values:
        return "Not provided."
    return "; ".join(
        f"{item.get('value')} ({item.get('frequency')}, {item.get('share_pct')}%)"
        for item in values
        if isinstance(item, dict)
    ) or "Not provided."


def _render_optional_dataframe(rows: object, empty_message: str) -> None:
    if isinstance(rows, list) and rows:
        st.dataframe(rows, use_container_width=True, hide_index=True)
    else:
        render_empty_state("No data", empty_message)


if __name__ == "__main__":
    main()

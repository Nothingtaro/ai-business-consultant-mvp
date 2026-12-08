from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from core.provenance import SourcedValue

RevenueBasis = Literal["incremental_upgrade", "new_customer", "mixed"]


class EconomicsInput(BaseModel):
    """Optional structured economics captured on the input form.

    Every field is optional. Blanks are filled by the financial-drivers agent
    and marked `assumption`; anything supplied here is locked as
    `management_provided` by `core/economics_intake.py` and never overwritten.

    `incremental_price_per_month` is the fix for review issue 1: the report's
    financial model used the full Premium price where the target customers
    were existing Pro subscribers, so the relevant revenue was the upgrade
    delta (2,490 - 1,290 = 1,200 THB/month), not the full price.
    """

    currency: str = "THB"
    revenue_basis: RevenueBasis = "new_customer"
    baseline_price_per_month: float | None = None
    new_price_per_month: float | None = None
    addressable_customers: int | None = None
    gross_margin_pct: float | None = None
    one_off_investment: float | None = None
    monthly_fixed_cost: float | None = None
    marketing_spend_total: float | None = None
    budget_ceiling: float | None = None
    horizon_months: int = 18
    monthly_churn_pct: float | None = None
    expected_conversion_pct: float | None = None
    ramp_months: int | None = None
    tickets_per_customer_per_month: float | None = None
    monthly_ticket_buffer: float | None = None
    # Statistical parameters for core/experiment_design.py. All optional;
    # unset means the engine's own defaults (alpha=0.05, power=0.80,
    # mde_pp=0.03) apply. AUDIT_FINDINGS.md finding M5: those defaults were
    # previously hardcoded with no way for an expert user to override them for
    # a business where a 3-percentage-point minimum detectable effect is
    # either unrealistically generous or unreachably small.
    experiment_alpha: float | None = None
    experiment_power: float | None = None
    experiment_mde_pp: float | None = None

    @property
    def incremental_price_per_month(self) -> float | None:
        """new - baseline when the basis is an upgrade; new price otherwise.

        This single property is what stops the wrong-baseline error the
        review flagged from recurring: any caller that wants "the revenue per
        customer per month" reads this property rather than
        `new_price_per_month` directly.
        """
        if self.revenue_basis == "incremental_upgrade":
            if self.new_price_per_month is None or self.baseline_price_per_month is None:
                return None
            return self.new_price_per_month - self.baseline_price_per_month
        return self.new_price_per_month


class RampProfile(BaseModel):
    ramp_months: SourcedValue
    conversion_pct: SourcedValue
    offers_per_month: SourcedValue
    steady_state_customers: SourcedValue


class CostProfile(BaseModel):
    one_off_investment: SourcedValue
    investment_spread_months: SourcedValue
    monthly_fixed_cost: SourcedValue
    marketing_spend_total: SourcedValue
    marketing_spread_months: SourcedValue
    variable_cost_per_customer_month: SourcedValue
    budget_ceiling: SourcedValue


class EconomicsDrivers(BaseModel):
    """Every driver `core/financial_engine.py` consumes, each carrying
    provenance. Built by `core/economics_intake.py` from `EconomicsInput` plus
    whatever the financial-drivers agent fills in for the fields left blank."""

    currency: str
    revenue_basis: RevenueBasis
    horizon_months: int
    price_per_customer_month: SourcedValue
    baseline_price_per_month: SourcedValue
    addressable_customers: SourcedValue
    gross_margin_pct: SourcedValue
    monthly_churn_pct: SourcedValue
    ramp: RampProfile
    costs: CostProfile
    notes: list[str] = Field(default_factory=list)


class BusinessInput(BaseModel):
    problem: str
    budget: str
    geography: str
    target_customers: str
    constraints: str
    expected_output: str
    economics: EconomicsInput | None = None

    def to_markdown(self) -> str:
        return (
            "## Business Input\n\n"
            f"**Problem:** {self.problem}\n\n"
            f"**Budget:** {self.budget}\n\n"
            f"**Geography:** {self.geography}\n\n"
            f"**Target customers:** {self.target_customers}\n\n"
            f"**Constraints:** {self.constraints}\n\n"
            f"**Expected output:** {self.expected_output}\n\n"
            f"{self._economics_markdown()}"
        )

    def _economics_markdown(self) -> str:
        if self.economics is None:
            return "**Structured economics:** Not supplied."
        rows = [
            ("Currency", self.economics.currency),
            ("Revenue basis", self.economics.revenue_basis),
            ("Baseline price / month", self.economics.baseline_price_per_month),
            ("New price / month", self.economics.new_price_per_month),
            ("Incremental price / month", self.economics.incremental_price_per_month),
            ("Addressable customers", self.economics.addressable_customers),
            ("Gross margin %", self.economics.gross_margin_pct),
            ("One-off investment", self.economics.one_off_investment),
            ("Monthly fixed cost", self.economics.monthly_fixed_cost),
            ("Marketing spend total", self.economics.marketing_spend_total),
            ("Budget ceiling", self.economics.budget_ceiling),
            ("Horizon (months)", self.economics.horizon_months),
            ("Monthly churn %", self.economics.monthly_churn_pct),
            ("Expected conversion %", self.economics.expected_conversion_pct),
            ("Ramp months", self.economics.ramp_months),
            ("Tickets / customer / month", self.economics.tickets_per_customer_per_month),
            ("Monthly ticket buffer", self.economics.monthly_ticket_buffer),
        ]
        lines = ["**Structured economics (management-provided where present):**", ""]
        for label, raw_value in rows:
            if raw_value is None:
                continue
            lines.append(f"- {label}: {raw_value}")
        return "\n".join(lines)


BusinessProblemInput = BusinessInput


class IssueTreeBranch(BaseModel):
    name: str
    questions: list[str] = Field(default_factory=list)
    sub_branches: list[str] = Field(default_factory=list)


class SCQOutput(BaseModel):
    situation: str = ""
    complication: str = ""
    question: str = ""


class HypothesisItem(BaseModel):
    hypothesis: str
    why_it_matters: str
    evidence_needed: str
    potential_decision_impact: str
    disconfirming_evidence: str = Field(
        default="", description="What result would show this hypothesis is wrong."
    )


class HypothesisTreeBranch(BaseModel):
    branch: str
    hypotheses: list[str] = Field(default_factory=list)
    evidence_needed: list[str] = Field(default_factory=list)
    decision_link: str = ""


class AnalyticsPlanItem(BaseModel):
    hypothesis: str
    analytical_question: str
    business_metric_needed: str
    data_fields_needed: list[str] = Field(default_factory=list)
    recommended_analysis_method: str
    expected_output: str
    decision_relevance: str
    priority: Literal["high", "medium", "low"] = "medium"
    limitations_or_assumptions: str = "Assumption-led until data is uploaded."

    @field_validator("priority", mode="before")
    @classmethod
    def normalize_priority(cls, value: object) -> str:
        normalized = str(value or "medium").strip().lower()
        if normalized not in {"high", "medium", "low"}:
            return "medium"
        return normalized


class AnalyticsPlannerOutput(BaseModel):
    plan: list[AnalyticsPlanItem] = Field(default_factory=list)
    summary: str = "Analytics plan is assumption-led until data is uploaded."


class AnalysisPlanItem(BaseModel):
    workstream: str
    question: str
    analysis: str
    data_needed: str
    owner: str
    time_estimate: str


class DataRequestItem(BaseModel):
    data_name: str
    purpose: str
    owner: str = "To be assigned"
    priority: str = "Medium"
    required_fields: list[str] = Field(default_factory=list)
    assumption_if_missing: str = "Label as assumption until data is available."


class EvidenceItem(BaseModel):
    claim: str
    evidence: str = "Assumption - no uploaded data provided."
    source: str = "Assumption based on provided business context."
    strength: str = "Assumption"
    data_backed: bool = False
    implication: str = ""


class DataProfile(BaseModel):
    file_name: str
    row_count: int
    column_count: int
    column_names: list[str] = Field(default_factory=list)
    inferred_dtypes: dict[str, str] = Field(default_factory=dict)
    missing_values: dict[str, int] = Field(default_factory=dict)
    missing_percentages: dict[str, float] = Field(default_factory=dict)
    duplicate_row_count: int = 0
    numeric_summary: dict[str, dict[str, float | int | None]] = Field(default_factory=dict)
    categorical_summary: dict[str, dict[str, Any]] = Field(default_factory=dict)
    date_columns_detected: list[str] = Field(default_factory=list)
    sample_rows: list[dict[str, Any]] = Field(default_factory=list)
    data_quality_notes: list[str] = Field(default_factory=list)
    possible_analysis_suggestions: list[str] = Field(default_factory=list)

    def to_markdown(self) -> str:
        numeric_columns = ", ".join(self.numeric_summary.keys()) or "None detected."
        categorical_columns = ", ".join(self.categorical_summary.keys()) or "None detected."
        missing_summary = "; ".join(
            f"{column}: {self.missing_percentages.get(column, 0)}%"
            for column in self.column_names
            if self.missing_values.get(column, 0)
        ) or "No missing values detected."
        return (
            "## Uploaded Data Profile\n\n"
            f"**File:** {self.file_name}\n\n"
            f"**Shape:** {self.row_count:,} rows x {self.column_count:,} columns\n\n"
            f"**Columns:** {', '.join(self.column_names) or 'Not provided.'}\n\n"
            f"**Numeric columns summarized:** {numeric_columns}\n\n"
            f"**Categorical columns summarized:** {categorical_columns}\n\n"
            f"**Missing-value summary:** {missing_summary}\n\n"
            f"**Duplicate rows:** {self.duplicate_row_count:,}\n\n"
            f"**Detected date columns:** {', '.join(self.date_columns_detected) or 'None detected.'}\n\n"
            f"**Data quality notes:** {'; '.join(self.data_quality_notes) or 'No major quality notes.'}\n\n"
            f"**Possible analyses:** {'; '.join(self.possible_analysis_suggestions) or 'Not provided.'}"
        )


class AnalysisResult(BaseModel):
    analysis_type: str
    title: str
    summary: str
    input_columns_used: list[str] = Field(default_factory=list)
    result_table: list[dict[str, Any]] = Field(default_factory=list)
    key_metrics: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    suggested_next_steps: list[str] = Field(default_factory=list)


HypothesisSupportValue = Literal["supported", "partially_supported", "not_supported", "inconclusive"]
ConfidenceLevel = Literal["high", "medium", "low"]


class HypothesisSupportItem(BaseModel):
    hypothesis: str
    status: HypothesisSupportValue = "inconclusive"
    rationale: str = ""

    @field_validator("status", mode="before")
    @classmethod
    def normalize_status(cls, value: object) -> str:
        normalized = str(value or "inconclusive").strip().lower().replace(" ", "_").replace("-", "_")
        if normalized not in {"supported", "partially_supported", "not_supported", "inconclusive"}:
            return "inconclusive"
        return normalized


class InsightSynthesisOutput(BaseModel):
    key_insights: list[str] = Field(default_factory=list)
    observations: list[str] = Field(default_factory=list)
    supporting_evidence: list[str] = Field(default_factory=list)
    business_implications: list[str] = Field(default_factory=list)
    confidence_level: ConfidenceLevel = "medium"
    limitations: list[str] = Field(default_factory=list)
    recommended_actions: list[str] = Field(default_factory=list)
    hypothesis_support_status: list[HypothesisSupportItem] = Field(default_factory=list)

    @field_validator("confidence_level", mode="before")
    @classmethod
    def normalize_confidence_level(cls, value: object) -> str:
        normalized = str(value or "medium").strip().lower()
        if normalized not in {"high", "medium", "low"}:
            return "medium"
        return normalized


class FinancialAssumptionItem(BaseModel):
    assumption: str
    base_case_value: str
    low_case: str
    high_case: str
    rationale: str
    validation_source: str


class FinancialDriverAssumption(BaseModel):
    driver: str
    category: str
    base_case_value: str
    worst_case_value: str
    best_case_value: str
    rationale: str
    validation_source: str


class KPIDriverItem(BaseModel):
    kpi: str
    driver: str
    formula_or_logic: str
    data_needed: str
    assumption_if_no_data: str = "Assumption - validate when data is uploaded."


class FinancialScenario(BaseModel):
    scenario: str
    price: float | None = None
    volume: float | None = None
    variable_cost_per_unit: float | None = None
    fixed_cost: float | None = None
    revenue: float | None = None
    variable_cost: float | None = None
    gross_profit: float | None = None
    gross_margin: float | None = None
    contribution_margin_per_unit: float | None = None
    break_even_units: float | None = None
    operating_profit: float | None = None
    notes: str = ""


class BreakEvenLogic(BaseModel):
    formula: str = "fixed_cost / (price - variable_cost_per_unit)"
    interpretation: str
    key_constraint: str


class FinancialDriverRampDraft(BaseModel):
    """The subset of `RampProfile` the model is allowed to fill in. Nested
    rather than flattened onto `FinancialDriverDraft` for the same reason
    `ExecutiveMemoDraft` nests its 30/60/90-day lists: grammar-compilation cost
    rises steeply with array-valued properties on a single object, not with
    nested objects, so grouping keeps the parent object small."""

    ramp_months: float | None = None
    conversion_pct: float | None = None
    offers_per_month: float | None = None
    steady_state_customers: float | None = None


class FinancialDriverCostDraft(BaseModel):
    one_off_investment: float | None = None
    investment_spread_months: float | None = None
    monthly_fixed_cost: float | None = None
    marketing_spend_total: float | None = None
    marketing_spread_months: float | None = None
    variable_cost_per_customer_month: float | None = None
    budget_ceiling: float | None = None


class FinancialDriverDraft(BaseModel):
    """The financial-drivers agent's API contract (ENHANCEMENT_PLAN.md Phase 1).

    The model proposes values for whatever `core/economics_intake.py` left
    blank. It never computes revenue, margin, break-even, or cash flow -
    `core/financial_engine.py` owns all of that. Every percentage here is a
    decimal ratio (0.82, not 82), matching how `core/economics_intake.py`
    stores management-provided percentages, so no downstream code has to guess
    which representation a given float is in.
    """

    price_per_customer_month: float | None = None
    baseline_price_per_month: float | None = None
    addressable_customers: float | None = None
    gross_margin_pct: float | None = None
    monthly_churn_pct: float | None = None
    ramp: FinancialDriverRampDraft = Field(default_factory=FinancialDriverRampDraft)
    costs: FinancialDriverCostDraft = Field(default_factory=FinancialDriverCostDraft)
    rationale: list[str] = Field(default_factory=list)
    validation_sources: list[str] = Field(default_factory=list)


class MonthlyLine(BaseModel):
    """One month of the cohort cash model `core/financial_engine.py` builds.
    `revenue` is already on the correct basis (incremental upgrade delta or
    full new-customer price) because `price_per_customer_month` was resolved
    to that basis before the cohort loop ran."""

    month: int
    new_customers: float
    churned_customers: float
    active_customers: float
    revenue: float
    contribution: float
    fixed_cost: float
    one_off_cost: float
    marketing_cost: float
    net_cash: float
    cumulative_cash: float


class SensitivityPoint(BaseModel):
    driver_value: float
    break_even_customers: float | None


class TornadoBar(BaseModel):
    driver: str
    low_value: float | None
    high_value: float | None
    impact: float


class SensitivityGrid(BaseModel):
    """Two-driver sensitivity, deferred past Phase 1 (ENHANCEMENT_PLAN.md
    §Phase 1) — `build_scenario_set` always returns `two_way=None` for now."""

    driver_a: str
    driver_b: str
    a_values: list[float] = Field(default_factory=list)
    b_values: list[float] = Field(default_factory=list)
    break_even_grid: list[list[float | None]] = Field(default_factory=list)


class FinancialModel(BaseModel):
    """One scenario's full 18-month cohort cash model. This is the object that
    fixes review issues 1, 2, and 3: `price_basis_note` states the corrected
    revenue baseline explicitly, `lines` gives a real month-by-month model
    instead of a single-period scenario, and `canonical_figures` /
    `display_figures` are what `core/numeric_audit.py` (Phase 3) checks every
    agent's prose against.
    """

    scenario: str
    currency: str
    horizon_months: int
    revenue_basis: RevenueBasis
    price_used_per_month: float | None
    price_basis_note: str
    lines: list[MonthlyLine] = Field(default_factory=list)
    break_even_customers: float | None = None
    payback_month: int | None = None
    cumulative_cash_at_horizon: float | None = None
    peak_funding_need: float | None = None
    contribution_per_customer_year: float | None = None
    required_penetration_pct: float | None = None
    budget_headroom: float | None = None
    within_budget: bool | None = None
    canonical_figures: dict[str, float] = Field(default_factory=dict)
    display_figures: dict[str, str] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class ScenarioSet(BaseModel):
    low: FinancialModel
    base: FinancialModel
    high: FinancialModel
    tornado: list[TornadoBar] = Field(default_factory=list)
    two_way: SensitivityGrid | None = None


class CapacityDrivers(BaseModel):
    """Everything `core/capacity_model.py` needs to move past review issue 7:
    "300 tickets / 1 ticket per customer = 300 customers" ignores handle time,
    escalation, repeat contacts, and onboarding spikes. Every one of those gets
    its own driver here rather than being folded into a single fudge factor.
    """

    monthly_ticket_buffer: SourcedValue
    tickets_per_customer_month: SourcedValue
    avg_handle_time_minutes: SourcedValue
    escalation_rate_pct: SourcedValue
    escalation_handle_time_minutes: SourcedValue
    repeat_contact_factor: SourcedValue
    onboarding_spike_multiplier: SourcedValue
    onboarding_months: SourcedValue
    target_utilisation_pct: SourcedValue


class CapacityWave(BaseModel):
    wave_number: int
    month: int
    customers_added: float
    cumulative_customers: float
    peak_utilisation_pct: float
    safe: bool


class CapacityModel(BaseModel):
    effective_tickets_per_customer_month: float | None
    effective_tickets_per_customer_month_onboarding: float | None
    safe_monthly_ticket_capacity: float | None
    max_supportable_customers_steady_state: float | None
    max_supportable_customers_during_onboarding: float | None
    stop_trigger_customers: float | None
    utilisation_at_stop_trigger_pct: float | None
    waves: list[CapacityWave] = Field(default_factory=list)
    canonical_figures: dict[str, float] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class CapacityDriverDraft(BaseModel):
    """The capacity-modeler agent's API contract (ENHANCEMENT_PLAN.md Phase 2).
    Explicitly forbidden from the buffer-divided-by-one-ticket shortcut: every
    field here must get a value or be left null, never defaulted to 1."""

    monthly_ticket_buffer: float | None = None
    tickets_per_customer_month: float | None = None
    avg_handle_time_minutes: float | None = None
    escalation_rate_pct: float | None = None
    escalation_handle_time_minutes: float | None = None
    repeat_contact_factor: float | None = None
    onboarding_spike_multiplier: float | None = None
    onboarding_months: float | None = None
    rationale: list[str] = Field(default_factory=list)
    validation_sources: list[str] = Field(default_factory=list)


class ExperimentArm(BaseModel):
    name: str
    price: float | None = None
    offers_allocated: int = 0
    expected_conversion_pct: float | None = None
    expected_buyers: float | None = None


class ExperimentIntent(BaseModel):
    """What the LLM proposes for pilot design (ENHANCEMENT_PLAN.md Phase 2).
    Deliberately narrow: it may not state sample size, power, or feasibility -
    `core/experiment_design.py` computes all of that from these fields, which
    is what stops review issues 4 and 5 (an inconsistent offers/conversion/
    target triangle, and an underpowered multi-arm price test) from recurring.
    """

    purpose: Literal["commercial_smoke_test", "product_beta"]
    hypothesis_under_test: str
    target_customers: float
    expected_conversion_pct: float
    offers_available: float
    arms: list[ExperimentArm] = Field(default_factory=list)
    commitment_mechanism: str = ""
    primary_metric: str = ""


class ExperimentDesign(BaseModel):
    purpose: str
    arms: list[ExperimentArm] = Field(default_factory=list)
    total_offers_required: float
    offers_available: float
    feasible: bool
    infeasibility_reasons: list[str] = Field(default_factory=list)
    alpha: float
    alpha_corrected: float
    power: float
    achieved_power: float | None
    minimum_detectable_effect_pp: float
    n_per_arm_required: int
    n_per_arm_planned: int
    underpowered: bool
    duration_weeks: float | None = None
    capacity_constrained_ceiling: float | None = None
    canonical_figures: dict[str, float] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)


class ExperimentDesignerDraft(BaseModel):
    """agents/experiment_designer.py's API contract: two intents, one for a
    large-sample commercial smoke test and one for a small controlled product
    beta - the separation review issue 5 asked for instead of one
    undersized test trying to answer both questions."""

    smoke_test: ExperimentIntent
    beta_test: ExperimentIntent


class ExperimentDesignOutput(BaseModel):
    """Computed by core/experiment_design.py from the drafted intents above -
    never sent through call_agent, so it carries no structured-outputs
    grammar cost."""

    smoke_test: ExperimentDesign
    beta_test: ExperimentDesign


class RiskMitigation(BaseModel):
    risk: str
    why_it_matters: str
    mitigation: str


class StrategicOption(BaseModel):
    option: str
    description: str
    upside: str
    downside: str
    decision_implication: str
    expected_impact: str = ""
    investment_required: str = ""
    confidence_level: str = "Medium"


class AssumptionRegisterItem(BaseModel):
    assumption: str
    source: str
    importance: str
    validation_needed: str
    status: str = "Assumption - no uploaded data provided."


class StakeholderLensItem(BaseModel):
    """One stakeholder's read on the recommendation.

    This was a `dict[str, list[str]]` on `ExecutiveMemoOutput`. Structured
    outputs require `additionalProperties: false` on every object, so an
    open-ended map of stakeholder name to bullets cannot be expressed as an
    enforced schema. A list of typed items can. The workflow folds it back into
    the dict shape the report, the UI, and the exporters already consume, so the
    change is confined to the contract the API validates.
    """

    stakeholder: str
    considerations: list[str] = Field(default_factory=list)


class PriorityAction(BaseModel):
    action: str
    priority: Literal["P1", "P2", "P3"]
    impact: Literal["high", "medium", "low"]
    effort: Literal["high", "medium", "low"]
    owner: str = ""
    timing: str = ""
    success_metric: str = ""
    addresses: str = Field(default="", description="The insight, root cause or risk this action acts on.")


class ActionPlanOutput(BaseModel):
    next_30_days: list[str] = Field(default_factory=list)
    next_60_days: list[str] = Field(default_factory=list)
    next_90_days: list[str] = Field(default_factory=list)
    priority_actions: list[PriorityAction] = Field(default_factory=list)


class DeckSlide(BaseModel):
    """One page of the exported deck.

    `slide_id` ties an outline entry to the page the exporter actually renders,
    so the storyline and the deck cannot drift apart. `action_title` is the MBB
    convention the deck is built around: a full-sentence takeaway that carries
    the argument on its own, so a reader who only reads titles still follows the
    whole story. The older descriptive fields stay because the Markdown export
    renders them.
    """

    slide_number: int
    slide_id: str = ""
    title: str
    action_title: str = ""
    so_what: str = ""
    source_note: str = ""
    core_message: str
    suggested_visual: str
    key_bullets: list[str] = Field(default_factory=list)
    pyramid_role: str = ""


class DecisionScope(BaseModel):
    decision_owner: str = Field(default="", description="Who makes this decision.")
    in_scope: list[str] = Field(default_factory=list)
    out_of_scope: list[str] = Field(default_factory=list)


class ProblemFramingOutput(BaseModel):
    decision_question: str
    scq: SCQOutput = Field(default_factory=SCQOutput)
    context_summary: list[str] = Field(default_factory=list)
    success_criteria: list[str] = Field(default_factory=list)
    key_unknowns: list[str] = Field(default_factory=list)
    # Nested rather than three more top-level fields: see ExecutiveMemoDraft on
    # grammar-compilation cost per object.
    scope: DecisionScope = Field(default_factory=DecisionScope)


class IssueTreeOutput(BaseModel):
    branches: list[IssueTreeBranch] = Field(default_factory=list)
    branch_logic: str
    highest_leverage_branches: list[str] = Field(default_factory=list)
    mece_check: str = Field(
        default="", description="Overlaps or gaps found when testing the tree for MECE, and how they were resolved."
    )


class HypothesisOutput(BaseModel):
    hypotheses: list[HypothesisItem] = Field(default_factory=list)
    hypothesis_tree: list[HypothesisTreeBranch] = Field(default_factory=list)
    initial_lean: str


class AnalysisPlanOutput(BaseModel):
    plan: list[AnalysisPlanItem] = Field(default_factory=list)
    data_request_list: list[DataRequestItem] = Field(default_factory=list)
    evidence_register: list[EvidenceItem] = Field(default_factory=list)
    research_methods: list[str] = Field(default_factory=list)
    mvp_evidence_standard: str


class FinancialAssumptionOutput(BaseModel):
    assumptions: list[FinancialAssumptionItem] = Field(default_factory=list)
    kpi_driver_tree: list[KPIDriverItem] = Field(default_factory=list)
    driver_assumptions: list[FinancialDriverAssumption] = Field(default_factory=list)
    scenarios: list[FinancialScenario] = Field(default_factory=list)
    break_even_logic: BreakEvenLogic | None = None
    simple_financial_logic: list[str] = Field(default_factory=list)
    sensitivities: list[str] = Field(default_factory=list)
    # Populated by agents/financial_analyst.py from core/financial_engine.py,
    # never by the model - see ENHANCEMENT_PLAN.md Phase 1. Never sent through
    # call_agent, so it carries no structured-outputs grammar cost.
    financial_model: ScenarioSet | None = None


class ExecutiveMemoOutput(BaseModel):
    recommendation: str
    rationale: list[str] = Field(default_factory=list)
    expected_impact: list[str] = Field(default_factory=list)
    financial_implications: str
    market_customer_competitor_considerations: list[str] = Field(default_factory=list)
    strategic_options: list[StrategicOption] = Field(default_factory=list)
    risks_and_mitigations: list[RiskMitigation] = Field(default_factory=list)
    next_30_days: list[str] = Field(default_factory=list)
    next_60_days: list[str] = Field(default_factory=list)
    next_90_days: list[str] = Field(default_factory=list)
    decision_roadmap: list[str] = Field(default_factory=list)
    stakeholder_lens: list[StakeholderLensItem] = Field(default_factory=list)
    priority_actions: list[PriorityAction] = Field(default_factory=list)


class ExecutiveMemoDraft(BaseModel):
    """The memo agent's API contract, differing from `ExecutiveMemoOutput` in one
    place: the three 30/60/90-day lists are nested inside `action_plan`.

    Grammar-compilation cost rises steeply with the number of array-valued
    properties *on a single object*, and this was the widest object in the app at
    ten. Folding three of those arrays into a nested object is a large saving
    because the steep part of the curve applies per object rather than to the
    schema as a whole — twelve sibling arrays fail to compile where the same
    twelve grouped three-by-four compile in seconds. `ExecutiveMemoOutput` keeps
    the flat shape the report builder, exporters, and stored runs already read.
    """

    recommendation: str
    rationale: list[str] = Field(default_factory=list)
    expected_impact: list[str] = Field(default_factory=list)
    financial_implications: str
    market_customer_competitor_considerations: list[str] = Field(default_factory=list)
    strategic_options: list[StrategicOption] = Field(default_factory=list)
    risks_and_mitigations: list[RiskMitigation] = Field(default_factory=list)
    action_plan: ActionPlanOutput = Field(default_factory=ActionPlanOutput)
    decision_roadmap: list[str] = Field(default_factory=list)
    stakeholder_lens: list[StakeholderLensItem] = Field(default_factory=list)

    def to_output(self) -> "ExecutiveMemoOutput":
        return ExecutiveMemoOutput(
            **self.model_dump(exclude={"action_plan"}),
            next_30_days=self.action_plan.next_30_days,
            next_60_days=self.action_plan.next_60_days,
            next_90_days=self.action_plan.next_90_days,
            priority_actions=self.action_plan.priority_actions,
        )


class RiskRating(BaseModel):
    risk: str
    likelihood: Literal["high", "medium", "low"]
    impact: Literal["high", "medium", "low"]
    control: str


class DeckExhibits(BaseModel):
    """What the deck draws that the memo does not write: each of the memo's
    risks, in its order, rated for the risk matrix with a short label and
    control. A count that does not match the memo's risks falls back to the
    memo's table.

    Moves, from-to targets and a gate roadmap were tried here and removed:
    an evaluation preferred the memo's own recommendation, actions and gates.
    Nested rather than a top-level array: see ExecutiveMemoDraft on
    grammar-compilation cost per object."""

    risks: list[RiskRating] = Field(default_factory=list)


class DeckOutlineOutput(BaseModel):
    slides: list[DeckSlide] = Field(default_factory=list)
    governing_thought: str = ""
    supporting_arguments: list[str] = Field(default_factory=list)
    decisions_requested: list[str] = Field(default_factory=list)
    exhibits: DeckExhibits = Field(default_factory=DeckExhibits)

    @property
    def pyramid_principle_storyline(self) -> list[str]:
        """Governing thought first, then the arguments that hold it up."""
        thought = [self.governing_thought] if self.governing_thought.strip() else []
        return thought + list(self.supporting_arguments)

    def slide_by_id(self, slide_id: str) -> DeckSlide | None:
        for slide in self.slides:
            if slide.slide_id.strip().lower() == slide_id:
                return slide
        return None


class CriticOutput(BaseModel):
    overall_score: int = Field(ge=1, le=5)
    strengths: list[str] = Field(default_factory=list)
    weaknesses: list[str] = Field(default_factory=list)
    critical_gaps: list[str] = Field(default_factory=list)
    recommended_improvements: list[str] = Field(default_factory=list)
    red_team_challenges: list[str] = Field(default_factory=list)
    final_verdict: str
    most_important_fix: str = Field(
        default="", description="The single change that would raise the overall score the most."
    )


class AgentResult(BaseModel):
    key: str
    title: str
    content: str
    data: dict[str, Any] = Field(default_factory=dict)

    def to_markdown(self) -> str:
        return f"# {self.title}\n\n{self.content.strip()}\n"


class StepUsage(BaseModel):
    """What one agent cost. Serialized into the run record so demo mode can
    replay the same numbers a live run produced."""

    step_key: str
    step_title: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    latency_seconds: float = 0.0
    cost_usd: float = 0.0

    @property
    def total_input_tokens(self) -> int:
        return self.input_tokens + self.cache_creation_input_tokens + self.cache_read_input_tokens

    @property
    def cache_hit_rate(self) -> float:
        total = self.total_input_tokens
        return self.cache_read_input_tokens / total if total else 0.0


class RunUsage(BaseModel):
    """The run-level roll-up. This is where the case study's numbers come from,
    which is the whole reason the per-step accounting exists."""

    steps: list[StepUsage] = Field(default_factory=list)

    @property
    def input_tokens(self) -> int:
        return sum(step.input_tokens for step in self.steps)

    @property
    def output_tokens(self) -> int:
        return sum(step.output_tokens for step in self.steps)

    @property
    def cache_creation_input_tokens(self) -> int:
        return sum(step.cache_creation_input_tokens for step in self.steps)

    @property
    def cache_read_input_tokens(self) -> int:
        return sum(step.cache_read_input_tokens for step in self.steps)

    @property
    def total_input_tokens(self) -> int:
        return sum(step.total_input_tokens for step in self.steps)

    @property
    def cost_usd(self) -> float:
        return sum(step.cost_usd for step in self.steps)

    @property
    def latency_seconds(self) -> float:
        return sum(step.latency_seconds for step in self.steps)

    @property
    def cache_hit_rate(self) -> float:
        total = self.total_input_tokens
        return self.cache_read_input_tokens / total if total else 0.0



# --- Architecture v2: routing, new agents -----------------------

Intent = Literal["conversation", "general_question", "data_analysis", "report_design", "problem_solving", "complex_problem"]
Archetype = Literal[
    "profitability",
    "growth_funnel",
    "market_entry",
    "pricing",
    "new_business_launch",
    "segmentation",
    "operations_ai",
    "restructuring",
    "other",
]
Capability = Literal[
    "conversation",
    "advisor",
    "data_analyst",
    "problem_framing",
    "root_cause",
    "issue_tree",
    "hypotheses",
    "analytics_plan",
    "analysis_plan",
    "financial_assumptions",
    "capacity_model",
    "experiment_design",
    "insight_synthesis",
    "options_evaluation",
    "executive_memo",
    "deck_outline",
    "critic",
]
ExecutionMode = Literal["single", "selective", "full"]


class ClarifyingQuestion(BaseModel):
    """One question the router would ask before an expensive analysis."""

    question: str
    options: list[str] = Field(default_factory=list, description="Two to four short, mutually exclusive answers.")
    why: str = Field(default="", description="How the answer changes the analysis, in one short sentence.")


class Clarification(BaseModel):
    """Questions whose answers would change the analysis. Nested so the
    routing schema stays narrow for the grammar compiler."""

    questions: list[ClarifyingQuestion] = Field(
        default_factory=list,
        description="At most three. Empty unless a missing fact would change which analysis is right.",
    )


class RoutingDecision(BaseModel):
    """What the router model decides about one request. A proposal only:
    `core/router.py::plan_execution` validates it against per-intent whitelists
    and the dependency graph before anything runs."""

    intent: Intent
    archetype: Archetype
    complexity: Literal["low", "medium", "high"]
    expected_output: Literal["direct_answer", "data_readout", "deck_or_report", "recommendation", "full_engagement"]
    is_diagnostic: bool = Field(description="True when the request asks why a metric or outcome changed.")
    needs_economics: bool = Field(
        description="True when the answer needs revenue, cost, break-even, capacity or pilot sizing figures."
    )
    wants_slides: bool = Field(
        default=False,
        description="True only when the user explicitly asks for slides, a deck or a presentation.",
    )
    capabilities: list[Capability] = Field(default_factory=list)
    confidence: Literal["high", "medium", "low"]
    rationale: str
    clarification: Clarification = Field(default_factory=Clarification)


class ExecutionPlan(BaseModel):
    """What will actually run, after the planner applied its rules."""

    mode: ExecutionMode
    steps: list[str]
    layers: list[list[str]] = Field(default_factory=list)
    source: Literal["router", "user", "fallback", "resume"]
    decision: RoutingDecision | None = None
    notes: list[str] = Field(default_factory=list)


class ConversationReply(BaseModel):
    """A plain chat reply to a message that is not a consulting request:
    a greeting, thanks, a question about the assistant, or anything off-topic."""

    reply: str = Field(description="The reply in Markdown, in the language of the user's message.")


class AdvisorAnswer(BaseModel):
    answer: str = Field(description="Answer first: the direct answer in two to four sentences.")
    key_points: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)
    recommended_next_step: str = ""
    deeper_analysis_recommended: bool = False
    deeper_analysis_reason: str = ""


def _every_field_required(schema: dict[str, Any]) -> None:
    """List every property as required in the JSON schema the API compiles,
    while the Python defaults stay ("" still means unset in code and tests).
    Each optional property roughly doubles part of the structured-output
    grammar: with 15 optional fields the data analyst's choice call took
    about 66 s to write some 270 tokens. The model now sends the default
    itself, as the prompt says."""
    schema["required"] = list(schema.get("properties", {}))


class DataQuery(BaseModel):
    """One read-only query Python runs on the uploaded data
    (`tools/query_tools.py`). The model names columns and an operation; it
    never writes code and never supplies a number."""

    model_config = ConfigDict(json_schema_extra=_every_field_required)

    operation: Literal["aggregate", "group_aggregate", "time_trend", "correlation", "distribution"]
    metric_column: str = Field(default="", description="Numeric column to aggregate; may be empty when aggregation is count.")
    aggregation: Literal["sum", "mean", "median", "count", "min", "max"] = "sum"
    group_column: str = Field(default="", description="Column to group by, for group_aggregate.")
    date_column: str = Field(default="", description="Date column, for time_trend.")
    period: Literal["day", "week", "month", "quarter", "year"] = "month"
    second_column: str = Field(default="", description="Second numeric column, for correlation.")
    filter_column: str = Field(default="", description="Optional: keep only rows where this column equals filter_value.")
    filter_value: str = ""
    limit: int = Field(default=10, description="Rows to return, 1 to 25.")
    purpose: str = Field(default="", description="What this query answers, in one short phrase.")


class DataAnalysisChoice(BaseModel):
    """The analysis the data analyst asks Python to run. Column names are
    validated against the uploaded dataframe before anything runs."""

    model_config = ConfigDict(json_schema_extra=_every_field_required)

    analysis_type: Literal["eda", "segmentation"]
    segment_column: str = ""
    metric_column: str = ""
    weight_column: str = ""
    rationale: str = ""
    queries: list[DataQuery] = Field(
        default_factory=list,
        description="Up to 4 extra read-only queries for specific numbers the request needs.",
    )


class DataInsightOutput(BaseModel):
    headline: str = Field(description="The single most decision-relevant finding, answer first.")
    findings: list[str] = Field(default_factory=list)
    business_implications: list[str] = Field(default_factory=list)
    data_limitations: list[str] = Field(default_factory=list)
    recommended_next_analyses: list[str] = Field(default_factory=list)


class RootCauseDriver(BaseModel):
    driver: str
    sub_drivers: list[str] = Field(default_factory=list)
    likelihood: Literal["high", "medium", "low"]
    evidence_for: str = ""
    evidence_needed: str = ""
    test: str = Field(default="", description="The analysis that would confirm or rule this driver out.")


class RootCauseOutput(BaseModel):
    symptom: str = Field(description="The observed problem, stated as a measurable change.")
    driver_tree: list[RootCauseDriver] = Field(default_factory=list)
    most_likely_root_causes: list[str] = Field(default_factory=list)
    ruled_out_or_unlikely: list[str] = Field(default_factory=list)
    validation_plan: list[str] = Field(default_factory=list)


class EvaluationCriterion(BaseModel):
    name: str
    weight_pct: float = Field(description="Relative weight in percent; weights are normalised to 100 in code.")
    rationale: str = ""


class CriterionScore(BaseModel):
    criterion: str
    score: int = Field(description="1 (poor) to 5 (strong) on this criterion. Enforced client-side.")
    rationale: str = ""


class OptionDraft(BaseModel):
    option: str
    description: str = ""
    is_do_nothing: bool = False
    scores: list[CriterionScore] = Field(default_factory=list)
    key_risk: str = ""


class OptionsEvaluationDraft(BaseModel):
    """What the model proposes. It never supplies a weighted total or a rank:
    `agents/options_evaluator.py` computes those."""

    criteria: list[EvaluationCriterion] = Field(default_factory=list)
    options: list[OptionDraft] = Field(default_factory=list)
    decisive_tradeoff: str = Field(default="", description="The trade-off the decision really turns on.")


class ScoredOption(BaseModel):
    option: str
    description: str = ""
    is_do_nothing: bool = False
    scores: list[CriterionScore] = Field(default_factory=list)
    weighted_score: float = 0.0
    rank: int = 0
    key_risk: str = ""


class OptionsEvaluationOutput(BaseModel):
    criteria: list[EvaluationCriterion] = Field(default_factory=list)
    options: list[ScoredOption] = Field(default_factory=list)
    leading_option: str = ""
    margin_over_next: float = 0.0
    decisive_tradeoff: str = ""
    warnings: list[str] = Field(default_factory=list)


class ResearchFactDraft(BaseModel):
    claim: str = Field(description="One specific, checkable fact from the research, with its number and unit when it has one.")
    source_ids: list[int] = Field(description="Ids from the numbered source list that support this claim. Never an id not in the list.")
    as_of: str = Field(default="", description="Date or period the fact refers to, as the source states it; empty if unstated.")
    confidence: Literal["high", "medium", "low"] = "medium"


class ResearchBriefDraft(BaseModel):
    """What the model may write after a web search: claims tied to source ids.
    URLs and titles come from the API's own search results, in code."""

    summary: str = Field(description="Two to four sentences: what the web evidence says about the decision.")
    facts: list[ResearchFactDraft] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list, description="What could not be found or verified online.")


class WebSource(BaseModel):
    id: int
    url: str
    title: str = ""
    page_age: str = ""
    cited: bool = False


class WebResearchOutput(BaseModel):
    summary: str = ""
    facts: list[ResearchFactDraft] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    sources: list[WebSource] = Field(default_factory=list)
    searches: int = 0
    fetches: int = 0
    dropped_claims: int = 0


class FinalConsultingReport(BaseModel):
    business_input: BusinessInput
    data_profile: DataProfile | None = None
    data_analysis_results: list[AnalysisResult] = Field(default_factory=list)
    situation_context: list[str] = Field(default_factory=list)
    key_business_objective: str = ""
    market_customer_competitor_considerations: list[str] = Field(default_factory=list)
    strategic_options: list[StrategicOption] = Field(default_factory=list)
    expected_impact: list[str] = Field(default_factory=list)
    assumption_register: list[AssumptionRegisterItem] = Field(default_factory=list)
    evidence_register: list[EvidenceItem] = Field(default_factory=list)
    data_request_list: list[DataRequestItem] = Field(default_factory=list)
    kpi_driver_tree: list[KPIDriverItem] = Field(default_factory=list)
    data_gaps: list[str] = Field(default_factory=list)
    action_plan: ActionPlanOutput = Field(default_factory=ActionPlanOutput)
    decision_roadmap: list[str] = Field(default_factory=list)
    stakeholder_lens: dict[str, list[str]] = Field(default_factory=dict)
    consulting_work_automated: list[str] = Field(default_factory=list)
    human_judgment_needed: list[str] = Field(default_factory=list)
    problem_framing: ProblemFramingOutput | None = None
    issue_tree: IssueTreeOutput | None = None
    hypotheses: HypothesisOutput | None = None
    analytics_plan: AnalyticsPlannerOutput | None = None
    analysis_plan: AnalysisPlanOutput | None = None
    insight_synthesis: InsightSynthesisOutput | None = None
    financial_assumptions: FinancialAssumptionOutput | None = None
    financial_model: ScenarioSet | None = None
    capacity_model: CapacityModel | None = None
    experiment_design: ExperimentDesignOutput | None = None
    executive_memo: ExecutiveMemoOutput | None = None
    deck_outline: DeckOutlineOutput | None = None
    critic: CriticOutput | None = None
    # Architecture v2 (all optional, so v1 reports and recorded runs still load).
    execution_plan: ExecutionPlan | None = None
    conversation_reply: ConversationReply | None = None
    advisor_answer: AdvisorAnswer | None = None
    data_insight: DataInsightOutput | None = None
    root_cause: RootCauseOutput | None = None
    options_evaluation: OptionsEvaluationOutput | None = None
    web_research: WebResearchOutput | None = None
    # The memo the critic reviewed, kept when the critic's revision replaced
    # it, so an evaluation can judge whether the revision helped. Not shown in
    # the workspace and never part of a client export.
    memo_before_revision: ExecutiveMemoOutput | None = None
    # Large numbers in the memo, deck titles or insights that match no figure
    # the engines computed, keyed by where they appear (core/numeric_audit.py).
    # A prompt to check before sharing, shown in the workspace only: not a
    # verdict, and never part of a client export.
    unsupported_figures: dict[str, list[float]] = Field(default_factory=dict)
    intermediate_results: list[AgentResult] = Field(default_factory=list)
    usage: RunUsage = Field(default_factory=RunUsage)

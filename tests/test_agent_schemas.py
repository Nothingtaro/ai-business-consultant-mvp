"""Agents whose API contract differs from their output contract.

`FinancialAssumptionOutput` and `ExecutiveMemoOutput` were both too wide for
the structured-outputs grammar compiler. `agents/financial_analyst.py` (Phase
1 of ENHANCEMENT_PLAN.md) went further: the model is now asked for drivers
only (`FinancialDriverDraft`), never for revenue, margin, break-even, or cash
flow - `core/financial_engine.py` computes all of that. The scenario
arithmetic tests that used to live here moved to
`tests/test_financial_engine.py`, which tests the actual arithmetic engine
rather than a draft-merging helper that no longer exists.
"""

from __future__ import annotations

from agents.financial_analyst import _build_output, _fill, _merge_draft
from core.economics_intake import normalise_economics
from core.financial_engine import build_scenario_set
from core.provenance import SourcedValue
from core.schemas import (
    ActionPlanOutput,
    ExecutiveMemoDraft,
    ExecutiveMemoOutput,
    FinancialAssumptionOutput,
    FinancialDriverCostDraft,
    FinancialDriverDraft,
    FinancialDriverRampDraft,
    StrategicOption,
)


def test_fill_leaves_a_management_provided_value_untouched():
    locked = SourcedValue(value=1200.0, unit="THB/month", provenance="management_provided")
    result = _fill(locked, 9999.0)
    assert result.value == 1200.0
    assert result.provenance == "management_provided"


def test_fill_uses_the_draft_value_when_blank():
    blank = SourcedValue(value=None, unit="THB/month", provenance="assumption")
    result = _fill(blank, 500.0)
    assert result.value == 500.0
    assert result.provenance == "assumption"


def test_fill_stays_blank_when_draft_has_nothing_either():
    blank = SourcedValue(value=None, unit="THB/month", provenance="assumption")
    result = _fill(blank, None)
    assert result.value is None


def test_merge_draft_never_overwrites_a_locked_driver():
    drivers = normalise_economics(None)
    drivers.price_per_customer_month.value = 1200.0
    drivers.price_per_customer_month.provenance = "management_provided"

    draft = FinancialDriverDraft(price_per_customer_month=9999.0)
    merged = _merge_draft(drivers, draft)

    assert merged.price_per_customer_month.value == 1200.0


def test_merge_draft_fills_blanks_from_nested_ramp_and_cost_drafts():
    drivers = normalise_economics(None)
    draft = FinancialDriverDraft(
        price_per_customer_month=800.0,
        gross_margin_pct=0.6,
        ramp=FinancialDriverRampDraft(ramp_months=3, conversion_pct=0.1, steady_state_customers=200),
        costs=FinancialDriverCostDraft(monthly_fixed_cost=50000.0),
        rationale=["Proposed from comparable SaaS upsell benchmarks."],
        validation_sources=["Billing system, last 6 months."],
    )
    merged = _merge_draft(drivers, draft)

    assert merged.price_per_customer_month.value == 800.0
    assert merged.price_per_customer_month.provenance == "assumption"
    assert merged.ramp.steady_state_customers.value == 200
    assert merged.costs.monthly_fixed_cost.value == 50000.0


def test_build_output_produces_a_full_financial_assumption_output():
    drivers = normalise_economics(None)
    drivers.price_per_customer_month.value = 1200.0
    drivers.price_per_customer_month.provenance = "management_provided"
    drivers.gross_margin_pct.value = 0.82
    drivers.gross_margin_pct.provenance = "management_provided"
    drivers.costs.monthly_fixed_cost.value = 1_700_000.0
    drivers.costs.monthly_fixed_cost.provenance = "management_provided"

    scenario_set = build_scenario_set(drivers)
    draft = FinancialDriverDraft()
    output = _build_output(drivers, scenario_set, draft)

    assert isinstance(output, FinancialAssumptionOutput)
    assert len(output.assumptions) == 5
    assert len(output.scenarios) == 3
    assert output.break_even_logic is not None
    assert output.financial_model is scenario_set
    # The scenario table must reflect the engine's own numbers, not invented ones.
    assert output.scenarios[1].price == scenario_set.base.price_used_per_month


def test_memo_draft_flattens_the_action_plan_for_downstream_consumers():
    draft = ExecutiveMemoDraft(
        recommendation="Run a constrained pilot.",
        financial_implications="Payback inside four quarters on base case.",
        rationale=["Demand signal is unvalidated."],
        strategic_options=[
            StrategicOption(
                option="Pilot",
                description="Two-city test.",
                upside="Cheap evidence.",
                downside="Slower.",
                decision_implication="Preferred at current confidence.",
                investment_required="GBP 120k",
            )
        ],
        action_plan=ActionPlanOutput(
            next_30_days=["Stand up tracking."],
            next_60_days=["Launch pilot."],
            next_90_days=["Review unit economics."],
        ),
    )
    memo = draft.to_output()

    assert isinstance(memo, ExecutiveMemoOutput)
    assert memo.next_30_days == ["Stand up tracking."]
    assert memo.next_60_days == ["Launch pilot."]
    assert memo.next_90_days == ["Review unit economics."]
    assert memo.recommendation == "Run a constrained pilot."
    # StrategicOption keeps its full width; only the memo's own shape changed.
    assert memo.strategic_options[0].investment_required == "GBP 120k"


def test_llm_facing_schemas_stay_narrow():
    """The regression guard for the failure this all came from.

    Grammar-compilation cost rises steeply with the number of array-valued
    properties on a single object. Twelve siblings failed to compile; the two
    schemas this originally guarded sat at ten and thirteen. Nine is the
    observed shoulder of the curve. `FinancialDriverDraft` (Phase 1) replaces
    the old `FinancialAssumptionDraft` / `FinancialScenarioDrivers` pair as the
    financial agent's API contract and is checked against the same budget.
    """
    for model in (ExecutiveMemoDraft, FinancialDriverDraft):
        properties = model.model_json_schema()["properties"].values()
        arrays = [prop for prop in properties if prop.get("type") == "array"]
        assert len(arrays) <= 8, f"{model.__name__} has {len(arrays)} array fields"


def _optional_properties(node) -> list[str]:
    found = []
    if isinstance(node, dict):
        if "properties" in node:
            required = set(node.get("required", []))
            found += [name for name in node["properties"] if name not in required]
        for value in node.values():
            found += _optional_properties(value)
    elif isinstance(node, list):
        for value in node:
            found += _optional_properties(value)
    return found


def test_data_analysis_choice_sends_no_optional_property_to_the_grammar():
    """Every optional property roughly doubles part of the structured-output
    grammar; with 15 the choice call took about 66 s. The Python defaults stay,
    so a field the model leaves at "" still means unset."""
    from core.schemas import DataAnalysisChoice, DataQuery
    from utils.llm_client import _output_format

    assert _optional_properties(_output_format(DataAnalysisChoice)["schema"]) == []
    assert DataQuery(operation="aggregate").metric_column == ""
    assert DataAnalysisChoice(analysis_type="eda").queries == []

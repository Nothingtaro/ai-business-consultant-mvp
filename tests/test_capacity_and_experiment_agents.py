"""agents/capacity_modeler.py and agents/experiment_designer.py: the merge and
draft-to-output logic, unit-tested the same way test_agent_schemas.py covers
agents/financial_analyst.py. The API call itself (call_agent) is not
exercised here - that is covered by tests/test_llm_client.py - only the pure
functions each agent uses to turn a draft into a locked driver set or a
computed design.
"""

from __future__ import annotations

from agents.capacity_modeler import _merge_draft as _merge_capacity_draft
from agents.experiment_designer import _find_capacity_model
from core.capacity_model import normalise_capacity_drivers
from core.schemas import (
    AgentResult,
    CapacityDriverDraft,
    CapacityModel,
    EconomicsInput,
)


def test_capacity_merge_never_overwrites_a_locked_driver():
    drivers = normalise_capacity_drivers(EconomicsInput(monthly_ticket_buffer=300))
    draft = CapacityDriverDraft(monthly_ticket_buffer=9999.0, tickets_per_customer_month=1.2)
    merged = _merge_capacity_draft(drivers, draft)

    assert merged.monthly_ticket_buffer.value == 300.0
    assert merged.monthly_ticket_buffer.provenance == "management_provided"
    assert merged.tickets_per_customer_month.value == 1.2
    assert merged.tickets_per_customer_month.provenance == "assumption"


def test_capacity_merge_never_fills_target_utilisation_from_the_draft():
    """review issue 7's own red-team point: a 90%-of-buffer stop trigger is
    close to what the naive shortcut would pick. target_utilisation_pct is
    deliberately withheld from the merge so it always falls back to
    core/capacity_model.py's own 85% floor unless a human sets it explicitly."""
    drivers = normalise_capacity_drivers(None)
    draft = CapacityDriverDraft(target_utilisation_pct=0.99)
    merged = _merge_capacity_draft(drivers, draft)

    assert merged.target_utilisation_pct.value is None


def test_find_capacity_model_reads_the_prior_result():
    model = CapacityModel(
        effective_tickets_per_customer_month=1.1,
        effective_tickets_per_customer_month_onboarding=1.8,
        safe_monthly_ticket_capacity=255.0,
        max_supportable_customers_steady_state=231.8,
        max_supportable_customers_during_onboarding=141.7,
        stop_trigger_customers=270.0,
        utilisation_at_stop_trigger_pct=0.99,
    )
    prior_results = [
        AgentResult(key="financial_assumptions", title="x", content="x", data={}),
        AgentResult(key="capacity_model", title="Support Capacity Model", content="x", data=model.model_dump()),
    ]
    found = _find_capacity_model(prior_results)

    assert found is not None
    assert found.max_supportable_customers_steady_state == 231.8


def test_find_capacity_model_returns_none_when_absent():
    prior_results = [AgentResult(key="financial_assumptions", title="x", content="x", data={})]
    assert _find_capacity_model(prior_results) is None

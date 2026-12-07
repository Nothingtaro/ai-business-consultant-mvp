"""Phase 0 foundations: economics intake and provenance locking.

The reviewed case in `consulting_report_review.md` is the regression anchor
throughout this plan: existing Pro subscribers at 1,290 THB/month upgrading to
a 2,490 THB/month Premium tier. The relevant revenue is the 1,200 THB/month
incremental delta, not the full 2,490 price - that is review issue 1, and
`EconomicsInput.incremental_price_per_month` is the single place that fix
lives.
"""

from __future__ import annotations

import pytest

from core.economics_intake import brief_currency, drivers_to_markdown, missing_driver_names, normalise_economics
from core.provenance import SourcedValue
from core.schemas import BusinessInput, EconomicsInput


def test_incremental_price_is_the_upgrade_delta():
    economics = EconomicsInput(
        revenue_basis="incremental_upgrade",
        baseline_price_per_month=1290.0,
        new_price_per_month=2490.0,
    )
    assert economics.incremental_price_per_month == 1200.0


def test_incremental_price_none_when_baseline_missing():
    economics = EconomicsInput(revenue_basis="incremental_upgrade", new_price_per_month=2490.0)
    assert economics.incremental_price_per_month is None


def test_new_customer_basis_uses_new_price_directly():
    economics = EconomicsInput(revenue_basis="new_customer", new_price_per_month=999.0)
    assert economics.incremental_price_per_month == 999.0


def test_normalise_economics_locks_supplied_values_as_management_provided():
    economics = EconomicsInput(
        revenue_basis="incremental_upgrade",
        baseline_price_per_month=1290.0,
        new_price_per_month=2490.0,
        addressable_customers=3500,
        gross_margin_pct=82.0,
    )
    drivers = normalise_economics(economics)

    assert drivers.price_per_customer_month.value == 1200.0
    assert drivers.price_per_customer_month.provenance == "management_provided"
    assert drivers.addressable_customers.value == 3500.0
    assert drivers.addressable_customers.provenance == "management_provided"
    assert drivers.gross_margin_pct.value == 0.82
    assert drivers.gross_margin_pct.provenance == "management_provided"


def test_normalise_economics_never_downgrades_a_supplied_value():
    economics = EconomicsInput(monthly_fixed_cost=500000.0)
    drivers = normalise_economics(economics)
    assert drivers.costs.monthly_fixed_cost.provenance == "management_provided"
    assert drivers.costs.monthly_fixed_cost.value == 500000.0


def test_normalise_economics_marks_blanks_as_assumption():
    drivers = normalise_economics(None)
    assert drivers.price_per_customer_month.value is None
    assert drivers.price_per_customer_month.provenance == "assumption"
    assert drivers.costs.budget_ceiling.provenance == "assumption"


def test_missing_driver_names_lists_exactly_the_blanks():
    economics = EconomicsInput(
        revenue_basis="incremental_upgrade",
        baseline_price_per_month=1290.0,
        new_price_per_month=2490.0,
        addressable_customers=3500,
    )
    drivers = normalise_economics(economics)
    missing = missing_driver_names(drivers)

    assert "price_per_customer_month" not in missing
    assert "addressable_customers" not in missing
    assert "gross_margin_pct" in missing
    assert "costs.monthly_fixed_cost" in missing


def test_missing_driver_names_all_missing_when_no_input():
    drivers = normalise_economics(None)
    missing = missing_driver_names(drivers)
    assert "price_per_customer_month" in missing
    assert "ramp.conversion_pct" in missing
    assert len(missing) == 16


def test_drivers_to_markdown_includes_locked_values():
    economics = EconomicsInput(
        revenue_basis="incremental_upgrade",
        baseline_price_per_month=1290.0,
        new_price_per_month=2490.0,
    )
    drivers = normalise_economics(economics)
    markdown = drivers_to_markdown(drivers)

    assert "1200" in markdown
    assert "management_provided" in markdown


def test_business_input_markdown_is_stable_without_economics():
    business_input = BusinessInput(
        problem="Should we launch?",
        budget="1,000,000 THB",
        geography="Bangkok",
        target_customers="SMEs",
        constraints="None",
        expected_output="Go/no-go",
    )
    markdown = business_input.to_markdown()
    assert "Not supplied." in markdown


def test_business_input_markdown_includes_economics_when_present():
    business_input = BusinessInput(
        problem="Should we launch?",
        budget="1,000,000 THB",
        geography="Bangkok",
        target_customers="SMEs",
        constraints="None",
        expected_output="Go/no-go",
        economics=EconomicsInput(
            revenue_basis="incremental_upgrade",
            baseline_price_per_month=1290.0,
            new_price_per_month=2490.0,
            addressable_customers=3500,
        ),
    )
    markdown = business_input.to_markdown()
    assert "incremental_upgrade" in markdown
    assert "3500" in markdown


def test_sourced_value_provenance_literal_roundtrip():
    value = SourcedValue(value=1200.0, unit="THB/month", provenance="management_provided")
    assert value.model_dump()["provenance"] == "management_provided"


@pytest.mark.parametrize("text, currency", [
    ("Debts of about US$13.8bn against assets of US$10.0bn.", "USD"),
    ("2,500,000 THB for the MVP build.", "THB"),
    ("งบ 500,000 บาท", "THB"),
    ("A budget of $2m.", "USD"),
    ("A condition of €3.4bn in state aid.", "EUR"),
    ("S$4m over two years.", "SGD"),
    ("US$5m now, then 100 baht a unit.", "USD"),  # the first currency named wins
    ("No budget stated; a 30-day pilot.", None),
])
def test_the_brief_s_currency_is_read_from_its_own_figures(text, currency):
    assert brief_currency(text) == currency


def test_without_the_form_the_financial_model_uses_the_brief_s_currency(monkeypatch):
    """A brief in US dollars must not get a model in baht, the form's default."""
    from agents import financial_analyst
    from core.config import AppConfig
    from core.schemas import FinancialDriverDraft

    monkeypatch.setattr(financial_analyst, "call_agent", lambda *args, **kwargs: (FinancialDriverDraft(), None))
    brief = BusinessInput(problem="Should we restructure?", budget="Debts of about US$13.8bn.", geography="",
                          target_customers="", constraints="", expected_output="")
    result, _ = financial_analyst.run(brief, [], AppConfig(api_key=""))
    assert result.data["financial_model"]["base"]["currency"] == "USD"

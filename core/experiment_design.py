"""Pilot and pricing-experiment design (ENHANCEMENT_PLAN.md Phase 2).

Fixes review issues 4 and 5.

Issue 4: the report proposed offering to 300-500 customers, targeting 200-300
active Premium customers, at 7-10% conversion. At 7% conversion, 500 offers
yields about 35 customers - reaching 250 customers at 7% conversion actually
requires about 3,571 offers. `reconcile` / `required_offers` make that
mismatch a computed, testable check rather than something a reviewer has to
catch by hand.

Issue 5: testing three prices across only 300-500 total offers means roughly
100-167 customers per price group, and 5-10% conversion turns that into 5-17
buyers per arm - far too small to read price elasticity or segment
differences. `sample_size_per_arm` / `achieved_power` make "underpowered" a
number instead of an adjective.
"""

from __future__ import annotations

import math
from statistics import NormalDist

from core.schemas import (
    CapacityModel,
    ExperimentArm,
    ExperimentDesign,
    ExperimentIntent,
)

_DEFAULT_ALPHA = 0.05
_DEFAULT_POWER = 0.80
_DEFAULT_MDE_PP = 0.03
_NORMAL = NormalDist()


def required_offers(target_customers: float, conversion_pct: float) -> float:
    if conversion_pct <= 0:
        return math.inf
    return target_customers / conversion_pct


def sample_size_per_arm(baseline_pct: float, mde_pp: float, alpha: float, power: float) -> int:
    """Two-proportion sample size per arm, normal approximation."""
    if mde_pp <= 0 or not (0 < baseline_pct < 1):
        return 0
    comparison_pct = min(0.999, baseline_pct + mde_pp)
    z_alpha = _NORMAL.inv_cdf(1 - alpha / 2)
    z_beta = _NORMAL.inv_cdf(power)
    variance = baseline_pct * (1 - baseline_pct) + comparison_pct * (1 - comparison_pct)
    n = ((z_alpha + z_beta) ** 2) * variance / (mde_pp**2)
    return math.ceil(n)


def achieved_power(n_per_arm: int, baseline_pct: float, mde_pp: float, alpha: float) -> float:
    if n_per_arm <= 0 or mde_pp <= 0 or not (0 < baseline_pct < 1):
        return 0.0
    comparison_pct = min(0.999, baseline_pct + mde_pp)
    variance = baseline_pct * (1 - baseline_pct) + comparison_pct * (1 - comparison_pct)
    z_alpha = _NORMAL.inv_cdf(1 - alpha / 2)
    z_beta = math.sqrt(n_per_arm * (mde_pp**2) / variance) - z_alpha
    return max(0.0, min(1.0, _NORMAL.cdf(z_beta)))


def bonferroni_alpha(alpha: float, n_arms: int) -> float:
    comparisons = max(1, n_arms - 1)
    return alpha / comparisons


def duration_weeks(total_offers: float, offers_per_week: float) -> float | None:
    if offers_per_week <= 0:
        return None
    return total_offers / offers_per_week


def reconcile(intent: ExperimentIntent) -> list[str]:
    """Infeasibility reasons naming both sides of the mismatch, the way the
    review itself framed issue 4: what the stated offers/conversion actually
    yields, versus what the stated target requires."""
    reasons: list[str] = []
    required = required_offers(intent.target_customers, intent.expected_conversion_pct)
    yielded = intent.offers_available * intent.expected_conversion_pct

    if required > intent.offers_available * 1.05:
        reasons.append(
            f"Reaching {intent.target_customers:,.0f} customers at "
            f"{intent.expected_conversion_pct * 100:.0f}% conversion requires about {required:,.0f} offers, "
            f"but only {intent.offers_available:,.0f} are available (that would yield only "
            f"about {yielded:,.0f} customers)."
        )
    return reasons


def design_commercial_smoke_test(
    intent: ExperimentIntent,
    *,
    alpha: float = _DEFAULT_ALPHA,
    power: float = _DEFAULT_POWER,
    mde_pp: float = _DEFAULT_MDE_PP,
) -> ExperimentDesign:
    return _design(intent, capacity=None, alpha=alpha, power=power, mde_pp=mde_pp)


def design_product_beta(
    intent: ExperimentIntent,
    capacity: CapacityModel,
    *,
    alpha: float = _DEFAULT_ALPHA,
    power: float = _DEFAULT_POWER,
    mde_pp: float = _DEFAULT_MDE_PP,
) -> ExperimentDesign:
    return _design(intent, capacity=capacity, alpha=alpha, power=power, mde_pp=mde_pp)


def _design(
    intent: ExperimentIntent,
    capacity: CapacityModel | None,
    *,
    alpha: float = _DEFAULT_ALPHA,
    power: float = _DEFAULT_POWER,
    mde_pp: float = _DEFAULT_MDE_PP,
) -> ExperimentDesign:
    # Statistical parameters default to the module constants but are
    # overridable per call - AUDIT_FINDINGS.md finding M5: a fixed 3pp MDE
    # against a 7% baseline is a ~43% relative effect, generous for some
    # businesses and unreachable for others, and expert users need to be able
    # to set what they're actually willing to detect rather than accept a
    # hardcoded default silently.
    infeasibility_reasons = reconcile(intent)

    capacity_ceiling = None
    if capacity is not None:
        capacity_ceiling = capacity.max_supportable_customers_during_onboarding
        if capacity_ceiling is not None and intent.target_customers > capacity_ceiling:
            infeasibility_reasons.append(
                f"The target of {intent.target_customers:,.0f} customers exceeds the capacity ceiling "
                f"of {capacity_ceiling:,.0f} customers during onboarding."
            )

    n_arms = max(1, len(intent.arms))
    alpha_corrected = bonferroni_alpha(alpha, n_arms)
    baseline_pct = max(1e-6, min(0.999, intent.expected_conversion_pct))
    n_per_arm_required = sample_size_per_arm(baseline_pct, mde_pp, alpha_corrected, power)
    n_per_arm_planned = int(intent.offers_available // n_arms)
    achieved = achieved_power(n_per_arm_planned, baseline_pct, mde_pp, alpha_corrected)
    underpowered = n_per_arm_planned < n_per_arm_required

    arms = _resolved_arms(intent, n_per_arm_planned, baseline_pct)

    total_required = required_offers(intent.target_customers, intent.expected_conversion_pct)

    return ExperimentDesign(
        purpose=intent.purpose,
        arms=arms,
        total_offers_required=total_required,
        offers_available=intent.offers_available,
        feasible=not infeasibility_reasons,
        infeasibility_reasons=infeasibility_reasons,
        alpha=alpha,
        alpha_corrected=alpha_corrected,
        power=power,
        achieved_power=achieved,
        minimum_detectable_effect_pp=mde_pp,
        n_per_arm_required=n_per_arm_required,
        n_per_arm_planned=n_per_arm_planned,
        underpowered=underpowered,
        duration_weeks=None,
        capacity_constrained_ceiling=capacity_ceiling,
        canonical_figures={
            "total_offers_required": total_required,
            "n_per_arm_required": float(n_per_arm_required),
            "n_per_arm_planned": float(n_per_arm_planned),
            "achieved_power": achieved,
        },
        notes=[
            f"Commitment mechanism: {intent.commitment_mechanism or 'not specified'}.",
            f"Primary metric: {intent.primary_metric or 'not specified'}.",
        ],
    )


def _resolved_arms(intent: ExperimentIntent, n_per_arm_planned: int, baseline_pct: float) -> list[ExperimentArm]:
    if not intent.arms:
        return [
            ExperimentArm(
                name="Single offer",
                offers_allocated=int(intent.offers_available),
                expected_conversion_pct=baseline_pct,
                expected_buyers=intent.offers_available * baseline_pct,
            )
        ]
    resolved = []
    for arm in intent.arms:
        conversion = arm.expected_conversion_pct if arm.expected_conversion_pct is not None else baseline_pct
        resolved.append(
            ExperimentArm(
                name=arm.name,
                price=arm.price,
                offers_allocated=n_per_arm_planned,
                expected_conversion_pct=conversion,
                expected_buyers=n_per_arm_planned * conversion,
            )
        )
    return resolved

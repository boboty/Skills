"""Shared month-end assembly used by EFS-02 and reusable by later modules.

This module knows how to load the five explicit context objects plus the review,
review-evidence and history materials, call the month-end evaluator, and (when
asked) turn a successful result into a pending snapshot draft through a caller
supplied builder. It deliberately does not import a professional module such as
depreciation: the calculation and its snapshot content are supplied as hooks.
"""

from dataclasses import dataclass

from efs_core.contexts import (
    AccountingPeriod,
    AccountingPolicy,
    ChartOfAccounts,
    Company,
    WorkspaceBinding,
)
from efs_core.errors import fail
from month_end_result import (
    evaluate,
    parse_history,
    parse_review,
    parse_review_evidence,
)


@dataclass(frozen=True)
class Bundle:
    binding: object
    company: object
    policy: object
    chart: object
    period: object
    review: object
    review_evidence: object
    history: object


@dataclass(frozen=True)
class Assembled:
    bundle: Bundle
    result: object
    holder: dict
    snapshot_draft: object


def load_bundle(
    binding_obj,
    company_obj,
    policy_obj,
    chart_obj,
    period_obj,
    review_obj,
    review_evidence_obj,
    history_obj,
):
    binding = WorkspaceBinding.from_mapping(binding_obj, "/workspace-binding")
    company = Company.from_mapping(company_obj, "/company")
    policy = AccountingPolicy.from_mapping(policy_obj, "/accounting-policy")
    chart = ChartOfAccounts.from_mapping(chart_obj, "/chart-of-accounts")
    period = AccountingPeriod.from_mapping(period_obj, "/accounting-period")
    review = parse_review(review_obj, "/review")
    review_evidence = parse_review_evidence(review_evidence_obj, "/review-evidence")
    history = parse_history(history_obj, "/history")
    return Bundle(
        binding=binding,
        company=company,
        policy=policy,
        chart=chart,
        period=period,
        review=review,
        review_evidence=review_evidence,
        history=history,
    )


def assemble(
    bundle,
    source,
    module,
    module_version,
    execution_id,
    started_at,
    compute=None,
    holder=None,
    opening=None,
    previous_material=None,
    snapshot_builder=None,
):
    """Evaluate one attempt and return the result plus an optional draft."""
    holder = holder if holder is not None else {}
    result = evaluate(
        bundle.binding,
        bundle.company,
        bundle.policy,
        bundle.chart,
        bundle.period,
        source,
        bundle.review,
        bundle.review_evidence,
        bundle.history,
        module,
        module_version,
        execution_id,
        started_at,
        opening=opening,
        previous_material=previous_material,
        compute=compute,
    )
    draft = None
    record = result.execution_record
    if (
        snapshot_builder is not None
        and record.decision in ("new", "replace")
        and record.status == "success"
    ):
        draft = snapshot_builder(result, holder)
    return Assembled(bundle=bundle, result=result, holder=holder, snapshot_draft=draft)

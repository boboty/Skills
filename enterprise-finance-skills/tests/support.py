"""Shared fictional fixtures for the standard-library tests."""

import copy
import os
import sys
import uuid
from dataclasses import dataclass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import month_end_result as mer  # noqa: E402
from efs_core.canonical import sha256_hex  # noqa: E402
from efs_core.contexts import (  # noqa: E402
    AccountingPeriod,
    AccountingPolicy,
    ChartOfAccounts,
    Company,
    SourceDocument,
    WorkspaceBinding,
)
from efs_core.identity import build_evidence, business_id, input_sha256  # noqa: E402
from efs_core.jsonstrict import load_path  # noqa: E402

EXAMPLES = os.path.join(ROOT, "examples", "v1")


def load_raw(name):
    return load_path(os.path.join(EXAMPLES, name))


@dataclass(frozen=True)
class Context:
    binding: WorkspaceBinding
    company: Company
    policy: AccountingPolicy
    chart: ChartOfAccounts
    period: AccountingPeriod
    source: SourceDocument


def base_context():
    return Context(
        binding=WorkspaceBinding.from_mapping(load_raw("workspace-binding.json")),
        company=Company.from_mapping(load_raw("company.json")),
        policy=AccountingPolicy.from_mapping(load_raw("accounting-policy.json")),
        chart=ChartOfAccounts.from_mapping(load_raw("chart-of-accounts.json")),
        period=AccountingPeriod.from_mapping(load_raw("accounting-period.json")),
        source=SourceDocument.from_mapping(load_raw("source.json")),
    )


def contexts_for(company_id, ledger_id, source_id="batch-01", currency="CNY", period_id="2026-12"):
    company = Company(
        company_id=company_id,
        ledger_id=ledger_id,
        name="虚构第二样例企业",
        currency=currency,
    )
    policy = AccountingPolicy(
        company_id=company_id,
        ledger_id=ledger_id,
        policy_id="local",
        revision=1,
        valid_from=mer.ids.parse_date("2026-01-01", "/"),
        valid_to=mer.ids.parse_date("2026-12-31", "/"),
        scale=2,
        rounding="HALF_UP",
    )
    accounts = tuple(base_context().chart.accounts)
    chart = ChartOfAccounts(
        company_id=company_id,
        ledger_id=ledger_id,
        chart_id="main",
        revision=1,
        period_id=period_id,
        accounts=accounts,
    )
    first, last = mer.ids.month_bounds(period_id)
    period = AccountingPeriod(
        company_id=company_id,
        ledger_id=ledger_id,
        period_id=period_id,
        start_date=first,
        end_date=last,
        status="open",
    )
    source = SourceDocument(
        company_id=company_id,
        ledger_id=ledger_id,
        period_id=period_id,
        source_system="fixture",
        source_id=source_id,
        amount_text="10.005",
        debit_code="001",
        credit_code="002",
    )
    return Context(
        binding=WorkspaceBinding(company_id, ledger_id, currency),
        company=company,
        policy=policy,
        chart=chart,
        period=period,
        source=source,
    )


def replace_source(context, **changes):
    data = context.source.to_dict()
    data.update(changes)
    return SourceDocument.from_mapping(data)


def business_of(context, module="fixture"):
    return business_id(
        context.binding.company_id,
        context.binding.ledger_id,
        context.period.period_id,
        module,
        context.source.source_system,
        context.source.source_id,
    )


def evidence_for(context, review, opening=None, previous=None):
    materials = {
        "chart": context.chart.to_dict(),
        "company": context.company.to_dict(),
        "period": context.period.to_dict(),
        "policy": context.policy.to_dict(),
        "review": review.raw,
        "source": context.source.to_dict(),
    }
    if opening is not None:
        materials["opening"] = opening
    if previous is not None:
        materials["previous"] = previous
    return build_evidence(materials)


def input_for(context, module="fixture", module_version="1.0.0", source=None):
    materials = {
        "chart": context.chart.to_dict(),
        "company": context.company.to_dict(),
        "period": context.period.to_dict(),
        "policy": context.policy.to_dict(),
        "source": (source or context.source).to_dict(),
    }
    evidence = build_evidence(materials)
    return input_sha256(
        business_of(context, module), context.company.currency, module_version, evidence
    )


def build_review(
    context,
    results=(),
    as_of="2026-12-31T10:00:00Z",
    valid_until="2026-12-31T10:00:01Z",
    financial_status="unposted",
    in_transit=False,
    history_complete=True,
    withdrawals=(),
    current=None,
    replacement=None,
    posting=None,
    reason=None,
    basis_id="basis-1",
):
    """Build a structurally valid review and its evidence table."""
    business = business_of(context)
    history_executions = [
        {
            "executionId": result.execution_record.execution_id,
            "sha256": sha256_hex(result.to_dict()),
        }
        for result in results
    ]
    history_executions.sort(key=lambda item: item["executionId"])
    basis = {
        "kind": "basis",
        "companyId": context.company.company_id,
        "ledgerId": context.company.ledger_id,
        "businessId": business,
        "asOf": as_of,
        "validUntil": valid_until,
        "historyComplete": history_complete,
        "historyExecutions": history_executions,
        "financialStatus": financial_status,
    }
    table = {}
    if financial_status == "unposted":
        basis["inTransit"] = in_transit
    elif financial_status == "posted":
        if posting is None:
            raise ValueError("posted review requires a posting projection")
        description = "posting-1"
        table[description] = posting
        basis["postingRef"] = {"id": description, "sha256": sha256_hex(posting)}
    elif financial_status == "notRequired":
        basis["reason"] = reason or "明确无需入账"
    table[basis_id] = basis

    withdrawal_list = []
    for position, item in enumerate(withdrawals):
        execution_id, withdrawal, withdrawal_id = item
        table[withdrawal_id] = withdrawal
        withdrawal_list.append(
            {
                "executionId": execution_id,
                "ref": {"id": withdrawal_id, "sha256": sha256_hex(withdrawal)},
            }
        )
    withdrawal_list.sort(key=lambda item: item["executionId"])

    review = {
        "companyId": context.company.company_id,
        "ledgerId": context.company.ledger_id,
        "businessId": business,
        "asOf": as_of,
        "validUntil": valid_until,
        "basisRef": {"id": basis_id, "sha256": sha256_hex(basis)},
        "historyComplete": history_complete,
        "historyExecutions": history_executions,
        "financialStatus": financial_status,
        "withdrawals": withdrawal_list,
    }
    if current is not None:
        review["currentExecutionId"] = current
    if replacement is not None:
        replacement_id, replacement_object = replacement
        table[replacement_id] = replacement_object
        review["replacementRef"] = {
            "id": replacement_id,
            "sha256": sha256_hex(replacement_object),
        }
    return mer.parse_review(review), mer.parse_review_evidence(table)


def withdrawal_object(context, execution_id, withdrawn_at):
    return {
        "kind": "withdrawal",
        "companyId": context.company.company_id,
        "ledgerId": context.company.ledger_id,
        "businessId": business_of(context),
        "executionId": execution_id,
        "withdrawnAt": withdrawn_at,
    }


def replacement_object(
    context,
    previous_execution_id,
    new_input_sha256,
    withdrawal_id,
    withdrawal,
    authorized_at,
):
    return {
        "kind": "replacement",
        "companyId": context.company.company_id,
        "ledgerId": context.company.ledger_id,
        "businessId": business_of(context),
        "previousExecutionId": previous_execution_id,
        "newInputSha256": new_input_sha256,
        "withdrawalRef": {
            "id": withdrawal_id,
            "sha256": sha256_hex(withdrawal),
        },
        "authorizedAt": authorized_at,
    }


def posting_object(
    context,
    execution_id,
    posted_at,
    candidates,
    mutate=None,
    voucher_numbers=("FI-0001",),
):
    entries = []
    for voucher in candidates:
        for entry in voucher.entries:
            entries.append(
                {
                    "slot": voucher.slot,
                    "accountCode": entry.account_code,
                    "side": entry.side,
                    "amount": entry.amount,
                }
            )
    if mutate is not None:
        mutate(entries)
    return {
        "kind": "posting",
        "companyId": context.company.company_id,
        "ledgerId": context.company.ledger_id,
        "businessId": business_of(context),
        "executionId": execution_id,
        "postedAt": posted_at,
        "periodId": context.period.period_id,
        "currency": context.company.currency,
        "voucherNumbers": list(voucher_numbers),
        "entries": entries,
    }


@dataclass(frozen=True)
class Attempt:
    result: object
    review: object
    table: dict
    context: Context
    history_raw: list
    source: object

    def history_entry(self):
        return {
            "result": self.result.to_dict(),
            "materials": {
                "chart": self.context.chart.to_dict(),
                "company": self.context.company.to_dict(),
                "period": self.context.period.to_dict(),
                "policy": self.context.policy.to_dict(),
                "review": self.review.raw,
                "source": self.source.to_dict(),
                "reviewEvidence": self.table,
            },
        }


def run_attempt(
    context,
    review,
    table,
    history_raw=None,
    execution_id=None,
    started_at=None,
    source=None,
    voucher_date=None,
    opening=None,
    previous_material=None,
    module_version="1.0.0",
):
    history_raw = history_raw or []
    history = mer.parse_history(history_raw)
    execution_id = execution_id or str(uuid.uuid4())
    started_at = started_at or review.as_of
    source = source or context.source
    result = mer.evaluate(
        context.binding,
        context.company,
        context.policy,
        context.chart,
        context.period,
        source,
        review,
        table,
        history,
        "fixture",
        module_version,
        execution_id,
        started_at,
        voucher_date=voucher_date,
        opening=opening,
        previous_material=previous_material,
    )
    return Attempt(result, review, table, context, history_raw, source)


def initial_attempt(context, execution_id=None, started_at="2026-12-31T10:00:00Z", review=None):
    review, table = build_review(
        context,
        results=(),
        as_of=started_at,
        valid_until="2026-12-31T10:00:01Z",
    )
    return run_attempt(
        context, review, table, [], execution_id=execution_id, started_at=started_at
    )


def with_warning(result, path="/details/0", detail_id="d1"):
    data = copy.deepcopy(result.to_dict())
    data["issues"] = [
        {
            "code": "REVIEW_REQUIRED",
            "severity": "warning",
            "path": path,
            "message": "请复核尾差依据",
        }
    ]
    if detail_id is not None:
        data["issues"][0]["detailId"] = detail_id
    data["executionRecord"]["status"] = "warning"
    data["executionRecord"]["outputSha256"] = mer.output_sha256(
        data["details"], data["candidateVouchers"], data["issues"]
    )
    return mer.parse_month_end_result(data)


def with_blocked(result, code="ACCOUNT_UNKNOWN", path="/source/debitCode"):
    data = copy.deepcopy(result.to_dict())
    for detail in data["details"]:
        detail.pop("slot", None)
    data["candidateVouchers"] = []
    data["issues"] = [
        {"code": code, "severity": "blocking", "path": path, "message": "阻断"}
    ]
    data["executionRecord"]["status"] = "blocked"
    data["executionRecord"]["decision"] = "new"
    data["executionRecord"].pop("previousExecutionId", None)
    data["executionRecord"]["outputSha256"] = mer.output_sha256(
        data["details"], data["candidateVouchers"], data["issues"]
    )
    return mer.parse_month_end_result(data)


def empty_variant(result, execution_id, decision, previous=None, status="success"):
    data = copy.deepcopy(result.to_dict())
    data["details"] = []
    data["candidateVouchers"] = []
    data["issues"] = []
    record = data["executionRecord"]
    record["executionId"] = execution_id
    record["decision"] = decision
    record["status"] = status
    if previous is None:
        record.pop("previousExecutionId", None)
    else:
        record["previousExecutionId"] = previous
    record["outputSha256"] = mer.output_sha256([], [], [])
    return mer.parse_month_end_result(data)

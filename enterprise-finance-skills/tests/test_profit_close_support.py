"""Shared fictional fixtures for the EFS-06 profit-close tests.

Every value here is invented for the test only. The adjusted trial balance is
an independent input document; the helpers below never build it from a result
or a candidate.
"""

import os
import sys
import uuid
from dataclasses import dataclass
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

SCRIPTS = os.path.join(ROOT, "skills", "enterprise-month-end", "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import month_end_result as mer  # noqa: E402
import profit_close as pc  # noqa: E402
from efs_core.canonical import sha256_hex  # noqa: E402
from efs_core.contexts import (  # noqa: E402
    AccountingPeriod,
    AccountingPolicy,
    ChartOfAccounts,
    Company,
    WorkspaceBinding,
)

COMPANY_ID = "demo-pc-01"
LEDGER_ID = "ledger-pc-001"
CURRENCY = "CNY"
PERIOD_ID = "2026-12"
SOURCE_SYSTEM = "demo-gl"
SOURCE_ID = "trial-balance-2026-12-a"
PROFIT_ACCOUNT = "4103"

BALANCE_SHEET = "balanceSheet"
REVENUE = "revenue"
EXPENSE = "expense"


def chart_accounts():
    return [
        {"code": "1001", "name": "库存现金", "enabled": True, "postable": True},
        {"code": "4103", "name": "本年利润", "enabled": True, "postable": True},
        {"code": "6001", "name": "主营业务收入", "enabled": True, "postable": True},
        {"code": "6051", "name": "其他业务收入", "enabled": True, "postable": True},
        {"code": "6401", "name": "主营业务成本", "enabled": True, "postable": True},
        {"code": "6601", "name": "销售费用", "enabled": True, "postable": True},
        {"code": "6602", "name": "管理费用", "enabled": True, "postable": True},
    ]


def default_balances():
    return [
        {"accountCode": "1001", "side": "debit", "amount": "1000.00"},
        {"accountCode": "4103", "side": "credit", "amount": "300.00"},
        {"accountCode": "6001", "side": "credit", "amount": "1000.00"},
        {"accountCode": "6051", "side": "credit", "amount": "250.00"},
        {"accountCode": "6401", "side": "debit", "amount": "400.00"},
        {"accountCode": "6601", "side": "debit", "amount": "100.00"},
        {"accountCode": "6602", "side": "debit", "amount": "50.00"},
    ]


def default_classification_accounts():
    return [
        {"code": "1001", "classification": BALANCE_SHEET},
        {"code": "4103", "classification": BALANCE_SHEET},
        {
            "code": "6001",
            "classification": REVENUE,
            "normalDirection": "credit",
            "abnormalDirection": "mirror",
        },
        {
            "code": "6051",
            "classification": REVENUE,
            "normalDirection": "credit",
            "abnormalDirection": "mirror",
        },
        {
            "code": "6401",
            "classification": EXPENSE,
            "normalDirection": "debit",
            "abnormalDirection": "block",
        },
        {
            "code": "6601",
            "classification": EXPENSE,
            "normalDirection": "debit",
            "abnormalDirection": "mirror",
        },
        {
            "code": "6602",
            "classification": EXPENSE,
            "normalDirection": "debit",
            "abnormalDirection": "block",
        },
    ]


@dataclass(frozen=True)
class Context:
    binding: WorkspaceBinding
    company: Company
    policy: AccountingPolicy
    chart: ChartOfAccounts
    period: AccountingPeriod
    source: object
    classification: object


def make_context(
    balances=None,
    classification_accounts=None,
    chart_account_list=None,
    profit_account=PROFIT_ACCOUNT,
    company_id=COMPANY_ID,
    ledger_id=LEDGER_ID,
    currency=CURRENCY,
    period_id=PERIOD_ID,
    period_status="open",
    business_source_id=None,
    source_system=pc.MODULE,
    export_system=SOURCE_SYSTEM,
    export_id=SOURCE_ID,
    exported_at="2026-12-31T08:00:00Z",
    chart_revision=1,
    source_chart_revision=1,
    classification_chart_revision=1,
    policy_scale=2,
    policy_rounding="HALF_UP",
    material_kind=pc.SOURCE_MATERIAL_KIND,
    origin=pc.SOURCE_ORIGIN_EXTERNAL,
    confirmed=True,
    external=True,
    confirmed_at="2026-12-31T09:00:00Z",
    trial_balance_sha=None,
    classification_ref_sha=None,
    classification_id="profit-close-main-2026-12-r1",
):
    if balances is None:
        balances = default_balances()
    if classification_accounts is None:
        classification_accounts = default_classification_accounts()
    if chart_account_list is None:
        chart_account_list = chart_accounts()

    company = Company(
        company_id=company_id,
        ledger_id=ledger_id,
        name="虚构损益结转样例企业",
        currency=currency,
    )
    policy = AccountingPolicy(
        company_id=company_id,
        ledger_id=ledger_id,
        policy_id="local",
        revision=1,
        valid_from=date(2026, 1, 1),
        valid_to=date(2026, 12, 31),
        scale=policy_scale,
        rounding=policy_rounding,
    )
    first, last = mer.ids.month_bounds(period_id)
    period = AccountingPeriod(
        company_id=company_id,
        ledger_id=ledger_id,
        period_id=period_id,
        start_date=first,
        end_date=last,
        status=period_status,
    )
    chart = ChartOfAccounts.from_mapping(
        {
            "schemaVersion": "efs/chart-of-accounts/v1",
            "companyId": company_id,
            "ledgerId": ledger_id,
            "chartId": "main",
            "revision": chart_revision,
            "periodId": period_id,
            "accounts": chart_account_list,
        }
    )
    classification = pc.ProfitCloseClassification.from_mapping(
        {
            "schemaVersion": pc.CLASSIFICATION_VERSION,
            "classificationId": classification_id,
            "companyId": company_id,
            "ledgerId": ledger_id,
            "chartId": "main",
            "chartRevision": classification_chart_revision,
            "periodId": period_id,
            "profitAccountCode": profit_account,
            "accounts": classification_accounts,
        }
    )
    if trial_balance_sha is None:
        trial_balance_sha = sha256_hex(balances)
    if classification_ref_sha is None:
        classification_ref_sha = sha256_hex(classification.to_dict())
    source = pc.ProfitCloseSource.from_mapping(
        {
            "schemaVersion": pc.SOURCE_VERSION,
            "materialKind": material_kind,
            "origin": origin,
            "companyId": company_id,
            "ledgerId": ledger_id,
            "periodId": period_id,
            "sourceSystem": source_system,
            "sourceId": (
                business_source_id
                if business_source_id is not None
                else pc.canonical_source_id(period_id)
            ),
            "export": {
                "sourceSystem": export_system,
                "sourceId": export_id,
                "exportedAt": exported_at,
            },
            "chartId": "main",
            "chartRevision": source_chart_revision,
            "trialBalanceSha256": trial_balance_sha,
            "confirmation": {
                "kind": pc.CONFIRMATION_KIND,
                "confirmed": confirmed,
                "external": external,
                "confirmedAt": confirmed_at,
                "basisId": "pc-confirm-2026-12-a",
            },
            "classificationRef": {
                "id": classification.classification_id,
                "sha256": classification_ref_sha,
            },
            "balances": balances,
        }
    )
    return Context(
        binding=WorkspaceBinding(company_id, ledger_id, currency),
        company=company,
        policy=policy,
        chart=chart,
        period=period,
        source=source,
        classification=classification,
    )


def business_of(context):
    return pc.business_of(context.binding, context.period, context.source)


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
    reason=None,
    posting=None,
    basis_id="pc-basis-1",
):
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
    elif financial_status == "notRequired":
        basis["reason"] = reason or "明确无需入账"
    elif financial_status == "posted":
        if posting is None:
            raise ValueError("posted review requires a posting projection")
        table["pc-posting-1"] = posting
        basis["postingRef"] = {
            "id": "pc-posting-1",
            "sha256": sha256_hex(posting),
        }
    table[basis_id] = basis

    withdrawal_list = []
    for execution_id, withdrawal, withdrawal_id in withdrawals:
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
    outcome: object
    review: object
    table: dict
    context: Context
    history_raw: list
    source: object

    @property
    def result(self):
        return self.outcome.result

    @property
    def verification(self):
        return self.outcome.verification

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
    source=None,
    classification=None,
    execution_id=None,
    started_at=None,
    module_version=pc.MODULE_VERSION,
):
    history_raw = list(history_raw or [])
    outcome = pc.evaluate(
        context.binding,
        context.company,
        context.policy,
        context.chart,
        context.period,
        source if source is not None else context.source,
        classification if classification is not None else context.classification,
        review,
        table,
        history_raw,
        execution_id if execution_id is not None else str(uuid.uuid4()),
        started_at if started_at is not None else review.as_of,
        module_version=module_version,
    )
    return Attempt(
        outcome,
        review,
        table,
        context,
        history_raw,
        source if source is not None else context.source,
    )


def initial_attempt(
    context,
    execution_id=None,
    started_at="2026-12-31T10:00:00Z",
):
    review, table = build_review(
        context,
        results=(),
        as_of=started_at,
        valid_until="2026-12-31T10:00:01Z",
    )
    return run_attempt(
        context,
        review,
        table,
        [],
        execution_id=execution_id,
        started_at=started_at,
    )

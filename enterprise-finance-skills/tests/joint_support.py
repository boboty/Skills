"""One fictional enterprise month-end case shared by the five modules.

Every value here is invented.  All five professional modules receive the same
``(companyId, ledgerId, currency, periodId)`` so a single enterprise / ledger /
CNY / 2026-12 month is exercised module by module:

* EFS-02 fixed-asset depreciation
* EFS-03 generic amortization
* EFS-04 payroll accrual
* EFS-05 periodic expense accrual
* EFS-06 profit close

The external confirmation and the adjusted trial balance are **static**
material in this module.  They are not built from any module result: the
candidate vectors produced by the first four modules are reconciled against
``formal_adjustments()`` afterwards.  EFS-06 consumes only the static confirmed
trial balance, never the candidates, so no candidate is silently promoted to a
formal posting or fed straight into the closing carry-forward.
"""

import contextlib
import copy
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "enterprise-month-end", "scripts")
for _path in (ROOT, SCRIPTS):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import month_end_result as mer  # noqa: E402
from efs_core import ids  # noqa: E402
from efs_core.canonical import canonical_bytes, sha256_hex  # noqa: E402
from efs_core.identity import business_id  # noqa: E402
from payroll_source import PayrollConfirmation, PayrollSource  # noqa: E402

from tests import asset_support  # noqa: E402
from tests import test_amortization_support as amortization_support  # noqa: E402
from tests import test_periodic_accrual_support as periodic_support  # noqa: E402

COMPANY_ID = "demo-joint-01"
LEDGER_ID = "ledger-joint-001"
CURRENCY = "CNY"
PERIOD_ID = "2026-12"

ASSET_ID = "asset-joint-01"
INTANGIBLE_ID = "intangible-joint-01"
ITEM_ID = "expense-item-joint-01"
PAYROLL_SOURCE_ID = "payroll-joint-2026-12-01"

# One chart for the whole ledger.  Codes are strictly ascending; every account
# is enabled and directly postable in this fictional month.
ACCOUNTS = (
    {"code": "1001", "name": "虚构库存现金", "enabled": True, "postable": True},
    {"code": "1002", "name": "虚构银行存款", "enabled": True, "postable": True},
    {"code": "1602", "name": "虚构累计折旧", "enabled": True, "postable": True},
    {"code": "1702", "name": "虚构累计摊销", "enabled": True, "postable": True},
    {"code": "2201", "name": "虚构应付职工薪酬-工资", "enabled": True, "postable": True},
    {"code": "2202", "name": "虚构应付职工薪酬-社保", "enabled": True, "postable": True},
    {"code": "2203", "name": "虚构应付职工薪酬-公积金", "enabled": True, "postable": True},
    {"code": "2241", "name": "虚构其他应付款", "enabled": True, "postable": True},
    {"code": "4103", "name": "虚构本年利润", "enabled": True, "postable": True},
    {"code": "5101", "name": "虚构制造费用", "enabled": True, "postable": True},
    {"code": "6001", "name": "虚构主营业务收入", "enabled": True, "postable": True},
    {"code": "6401", "name": "虚构主营业务成本", "enabled": True, "postable": True},
    {"code": "6601", "name": "虚构销售费用", "enabled": True, "postable": True},
    {"code": "6602", "name": "虚构管理费用", "enabled": True, "postable": True},
)

EXECUTION_IDS = {
    "depreciation": "00000000-0000-4000-8000-000000000201",
    "amortization": "00000000-0000-4000-8000-000000000202",
    "payroll": "00000000-0000-4000-8000-000000000203",
    "periodic": "00000000-0000-4000-8000-000000000204",
    "profit_close": "00000000-0000-4000-8000-000000000205",
}
STARTED_AT = "2026-12-31T10:00:00Z"


def _write_json(path, value):
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(canonical_bytes(value))
        handle.write(b"\n")


def _write_materials(directory, materials):
    os.makedirs(directory, exist_ok=True)
    for name, value in materials.items():
        _write_json(os.path.join(directory, name), value)


@contextlib.contextmanager
def _patched(module, **values):
    """Temporarily retarget a test support module at the joint identity."""
    previous = {name: getattr(module, name) for name in values}
    try:
        for name, value in values.items():
            setattr(module, name, value)
        yield
    finally:
        for name, value in previous.items():
            setattr(module, name, value)


def context_files(period_id=PERIOD_ID):
    first, last = ids.month_bounds(period_id)
    return {
        "workspace-binding.json": {
            "companyId": COMPANY_ID,
            "ledgerId": LEDGER_ID,
            "currency": CURRENCY,
        },
        "company.json": {
            "schemaVersion": "efs/company/v1",
            "companyId": COMPANY_ID,
            "ledgerId": LEDGER_ID,
            "name": "虚构联合月末样例企业",
            "currency": CURRENCY,
        },
        "accounting-policy.json": {
            "schemaVersion": "efs/accounting-policy/v1",
            "companyId": COMPANY_ID,
            "ledgerId": LEDGER_ID,
            "policyId": "local",
            "revision": 1,
            "validFrom": "2020-01-01",
            "validTo": "2035-12-31",
            "scale": 2,
            "rounding": "HALF_UP",
        },
        "chart-of-accounts.json": {
            "schemaVersion": "efs/chart-of-accounts/v1",
            "companyId": COMPANY_ID,
            "ledgerId": LEDGER_ID,
            "chartId": "main",
            "revision": 1,
            "periodId": period_id,
            "accounts": [dict(item) for item in ACCOUNTS],
        },
        "accounting-period.json": {
            "schemaVersion": "efs/accounting-period/v1",
            "companyId": COMPANY_ID,
            "ledgerId": LEDGER_ID,
            "periodId": period_id,
            "startDate": first.isoformat(),
            "endDate": last.isoformat(),
            "status": "open",
        },
    }


def _review(business, period_id=PERIOD_ID, status="unposted"):
    last = ids.month_bounds(period_id)[1]
    as_of = last.isoformat() + "T10:00:00Z"
    valid_until = last.isoformat() + "T10:00:01Z"
    basis_id = "basis-" + period_id
    basis = {
        "kind": "basis",
        "companyId": COMPANY_ID,
        "ledgerId": LEDGER_ID,
        "businessId": business,
        "asOf": as_of,
        "validUntil": valid_until,
        "historyComplete": True,
        "historyExecutions": [],
        "financialStatus": status,
    }
    if status == "unposted":
        basis["inTransit"] = False
    review = {
        "companyId": COMPANY_ID,
        "ledgerId": LEDGER_ID,
        "businessId": business,
        "asOf": as_of,
        "validUntil": valid_until,
        "basisRef": {"id": basis_id, "sha256": sha256_hex(basis)},
        "historyComplete": True,
        "historyExecutions": [],
        "financialStatus": status,
        "withdrawals": [],
    }
    return review, {basis_id: basis}


def depreciation_materials():
    with _patched(
        asset_support,
        COMPANY_ID=COMPANY_ID,
        LEDGER_ID=LEDGER_ID,
        CURRENCY=CURRENCY,
        ASSET_ID=ASSET_ID,
        ACCOUNTS=ACCOUNTS,
    ):
        return asset_support.build_materials(PERIOD_ID)


def amortization_materials():
    with _patched(
        amortization_support,
        COMPANY_ID=COMPANY_ID,
        LEDGER_ID=LEDGER_ID,
        CURRENCY=CURRENCY,
        OBJECT_ID=INTANGIBLE_ID,
        USAGE="operations",
        ACCOUNTS=ACCOUNTS,
    ):
        policy = amortization_support.policy_obj(
            usageAccounts=[
                {
                    "usage": "operations",
                    "expenseAccountCode": "6602",
                    "accumulatedAmortizationCode": "1702",
                }
            ]
        )
        return amortization_support.build_materials(PERIOD_ID, policy=policy)


def periodic_materials():
    with _patched(
        periodic_support,
        COMPANY_ID=COMPANY_ID,
        LEDGER_ID=LEDGER_ID,
        CURRENCY=CURRENCY,
        ITEM_ID=ITEM_ID,
        ACCOUNTS=ACCOUNTS,
    ):
        return periodic_support.build_materials(PERIOD_ID)


def payroll_materials():
    files = context_files()
    source_raw = {
        "schemaVersion": "efs/payroll-accrual-source/v1",
        "companyId": COMPANY_ID,
        "ledgerId": LEDGER_ID,
        "periodId": PERIOD_ID,
        "sourceSystem": "payroll-fixture",
        "sourceId": PAYROLL_SOURCE_ID,
        "sourceRevision": 1,
        "confirmationRef": {
            "id": "payroll-confirm-joint-01",
            "sha256": "0" * 64,
        },
        "accountMapping": {
            "revision": 1,
            "chartId": "main",
            "chartRevision": 1,
            "wagePayableCode": "2201",
            "socialInsurancePayableCode": "2202",
            "housingFundPayableCode": "2203",
        },
        "allocations": [
            {
                "departmentId": "dept-prod",
                "departmentName": "虚构生产部",
                "expenseNature": "PRODUCTION",
                "expenseAccountCode": "5101",
                "grossWages": "120000.00",
                "employerSocialInsurance": "19200.00",
                "employerHousingFund": "9600.00",
                "personalSocialInsurance": "12600.00",
                "personalHousingFund": "9600.00",
            }
        ],
    }
    source = PayrollSource.from_mapping(source_raw)
    business = business_id(
        COMPANY_ID, LEDGER_ID, PERIOD_ID, "payroll-accrual",
        source.source_system, source.source_id,
    )
    confirmation_raw = {
        "kind": "payroll-confirmation",
        "companyId": COMPANY_ID,
        "ledgerId": LEDGER_ID,
        "businessId": business,
        "periodId": PERIOD_ID,
        "sourceSystem": source.source_system,
        "sourceId": source.source_id,
        "sourceRevision": source.source_revision,
        "sourceContentSha256": source.content_sha256(),
        "confirmedAt": "2026-12-31T09:00:00Z",
        "confirmedBy": "虚构薪酬主管",
    }
    confirmation = PayrollConfirmation.from_mapping(confirmation_raw)
    source_raw["confirmationRef"]["sha256"] = sha256_hex(confirmation.to_dict())
    source = PayrollSource.from_mapping(source_raw)
    review, table = _review(business)
    files["payroll-source.json"] = source.to_dict()
    files["payroll-evidence.json"] = {
        source.confirmation_ref.id: confirmation.to_dict()
    }
    files["review.json"] = review
    files["review-evidence.json"] = table
    files["history.json"] = []
    return files


PROFIT_CLOSE_ACCOUNTS = (
    {"code": "1001", "classification": "balanceSheet"},
    {"code": "1602", "classification": "balanceSheet"},
    {"code": "1702", "classification": "balanceSheet"},
    {"code": "2201", "classification": "balanceSheet"},
    {"code": "2202", "classification": "balanceSheet"},
    {"code": "2203", "classification": "balanceSheet"},
    {"code": "2241", "classification": "balanceSheet"},
    {"code": "4103", "classification": "balanceSheet"},
    {
        "code": "5101",
        "classification": "expense",
        "normalDirection": "debit",
        "abnormalDirection": "mirror",
    },
    {
        "code": "6001",
        "classification": "revenue",
        "normalDirection": "credit",
        "abnormalDirection": "mirror",
    },
    {
        "code": "6401",
        "classification": "expense",
        "normalDirection": "debit",
        "abnormalDirection": "block",
    },
    {
        "code": "6602",
        "classification": "expense",
        "normalDirection": "debit",
        "abnormalDirection": "block",
    },
)


def formal_trial_balance():
    """Static externally confirmed adjusted trial balance (independent input).

    The debit and credit columns both total 652,900.00.  The adjustment
    accounts (1602, 1702, 2201, 2202, 2203, 2241, 5101, 6602) carry exactly
    the totals of the four modules' candidate vectors, which the joint test
    reconciles item by item.
    """
    return [
        {"accountCode": "1001", "side": "debit", "amount": "200000.00"},
        {"accountCode": "1602", "side": "credit", "amount": "1900.00"},
        {"accountCode": "1702", "side": "credit", "amount": "1000.00"},
        {"accountCode": "2201", "side": "credit", "amount": "120000.00"},
        {"accountCode": "2202", "side": "credit", "amount": "19200.00"},
        {"accountCode": "2203", "side": "credit", "amount": "9600.00"},
        {"accountCode": "2241", "side": "credit", "amount": "1200.00"},
        {"accountCode": "4103", "side": "credit", "amount": "0.00"},
        {"accountCode": "5101", "side": "debit", "amount": "150700.00"},
        {"accountCode": "6001", "side": "credit", "amount": "500000.00"},
        {"accountCode": "6401", "side": "debit", "amount": "300000.00"},
        {"accountCode": "6602", "side": "debit", "amount": "2200.00"},
    ]


def formal_adjustments():
    """Static simulated external adjustment lines, one per candidate entry.

    These lines are authored from the fictional business documents (the asset
    and amortization ledgers, the confirmed payroll summary and the rent
    contract), not read back from a module result.
    """
    return [
        {"module": "fixed-asset-depreciation", "slot": "dep-production",
         "accountCode": "5101", "side": "debit", "amount": "1900.00"},
        {"module": "fixed-asset-depreciation", "slot": "dep-production",
         "accountCode": "1602", "side": "credit", "amount": "1900.00"},
        {"module": "generic-amortization", "slot": "amort-operations",
         "accountCode": "6602", "side": "debit", "amount": "1000.00"},
        {"module": "generic-amortization", "slot": "amort-operations",
         "accountCode": "1702", "side": "credit", "amount": "1000.00"},
        {"module": "payroll-accrual", "slot": "wages",
         "accountCode": "5101", "side": "debit", "amount": "120000.00"},
        {"module": "payroll-accrual", "slot": "wages",
         "accountCode": "2201", "side": "credit", "amount": "120000.00"},
        {"module": "payroll-accrual", "slot": "employer",
         "accountCode": "5101", "side": "debit", "amount": "28800.00"},
        {"module": "payroll-accrual", "slot": "employer",
         "accountCode": "2202", "side": "credit", "amount": "19200.00"},
        {"module": "payroll-accrual", "slot": "employer",
         "accountCode": "2203", "side": "credit", "amount": "9600.00"},
        {"module": "periodic-expense-accrual", "slot": "accrual",
         "accountCode": "6602", "side": "debit", "amount": "1200.00"},
        {"module": "periodic-expense-accrual", "slot": "accrual",
         "accountCode": "2241", "side": "credit", "amount": "1200.00"},
    ]


def profit_close_bundle():
    files = context_files()
    balances = formal_trial_balance()
    classification = {
        "schemaVersion": "efs/profit-close-classification/v1",
        "classificationId": "joint-profit-close-2026-12-r1",
        "companyId": COMPANY_ID,
        "ledgerId": LEDGER_ID,
        "chartId": "main",
        "chartRevision": 1,
        "periodId": PERIOD_ID,
        "profitAccountCode": "4103",
        "accounts": [dict(item) for item in PROFIT_CLOSE_ACCOUNTS],
    }
    source = {
        "schemaVersion": "efs/profit-close-source/v2",
        "materialKind": "confirmed-adjusted-trial-balance",
        "origin": "external",
        "companyId": COMPANY_ID,
        "ledgerId": LEDGER_ID,
        "periodId": PERIOD_ID,
        "sourceSystem": "profit-close",
        "sourceId": "profit-close-" + PERIOD_ID,
        "export": {
            "sourceSystem": "demo-gl",
            "sourceId": "joint-trial-balance-2026-12-a",
            "exportedAt": "2026-12-31T08:00:00Z",
        },
        "chartId": "main",
        "chartRevision": 1,
        "trialBalanceSha256": sha256_hex(balances),
        "confirmation": {
            "kind": "external-confirmation",
            "confirmed": True,
            "external": True,
            "confirmedAt": "2026-12-31T09:00:00Z",
            "basisId": "joint-pc-confirmation-2026-12-a",
        },
        "classificationRef": {
            "id": classification["classificationId"],
            "sha256": sha256_hex(classification),
        },
        "balances": balances,
    }
    business = business_id(
        COMPANY_ID, LEDGER_ID, PERIOD_ID, "profit-close",
        "profit-close", "profit-close-" + PERIOD_ID,
    )
    review, table = _review(business)
    return {
        "binding": files["workspace-binding.json"],
        "company": files["company.json"],
        "policy": files["accounting-policy.json"],
        "chart": files["chart-of-accounts.json"],
        "period": files["accounting-period.json"],
        "source": source,
        "classification": classification,
        "review": review,
        "reviewEvidence": table,
        "history": [],
    }


def bundle_with_unconfirmed_adjustment():
    """The confirmed table plus a later, unconfirmed 50,000.00 accrual.

    The confirmation and ``trialBalanceSha256`` still describe the original
    table, so the added adjustment must not be carried into the close.
    """
    bundle = copy.deepcopy(profit_close_bundle())
    for row in bundle["source"]["balances"]:
        if row["accountCode"] == "6602":
            row["amount"] = "52200.00"
        elif row["accountCode"] == "2241":
            row["amount"] = "51200.00"
    return bundle


def bundle_with_unconfirmed_flag():
    bundle = copy.deepcopy(profit_close_bundle())
    bundle["source"]["confirmation"]["confirmed"] = False
    return bundle


def write_case(root):
    """Write every explicit material file for the joint case."""
    _write_materials(os.path.join(root, "depreciation"), depreciation_materials())
    _write_materials(os.path.join(root, "amortization"), amortization_materials())
    _write_materials(os.path.join(root, "payroll"), payroll_materials())
    _write_materials(os.path.join(root, "periodic-accrual"), periodic_materials())
    os.makedirs(os.path.join(root, "profit-close"), exist_ok=True)
    _write_json(
        os.path.join(root, "profit-close", "bundle.json"),
        profit_close_bundle(),
    )
    _write_json(
        os.path.join(root, "profit-close", "bundle-negative.json"),
        bundle_with_unconfirmed_adjustment(),
    )
    _write_json(
        os.path.join(root, "profit-close", "bundle-flag.json"),
        bundle_with_unconfirmed_flag(),
    )
    os.makedirs(os.path.join(root, "external"), exist_ok=True)
    _write_json(
        os.path.join(root, "external", "formal-adjustments.json"),
        formal_adjustments(),
    )
    _write_json(
        os.path.join(root, "external", "formal-trial-balance.json"),
        formal_trial_balance(),
    )
    _write_json(
        os.path.join(root, "external", "declaration.json"),
        {
            "kind": "simulated-external-materials",
            "note": (
                "Fictional external confirmation and formal adjusted trial "
                "balance, authored independently of every module result; the "
                "candidates are only reconciled against it afterwards."
            ),
            "formalAdjustmentsSha256": sha256_hex(formal_adjustments()),
            "formalTrialBalanceSha256": sha256_hex(formal_trial_balance()),
        },
    )
    return root


def candidate_lines(module, result):
    """Flatten a month-end result's candidate vouchers into adjustment lines."""
    lines = []
    for voucher in result["candidateVouchers"]:
        for entry in voucher["entries"]:
            lines.append(
                {
                    "module": module,
                    "slot": voucher["slot"],
                    "accountCode": entry["accountCode"],
                    "side": entry["side"],
                    "amount": entry["amount"],
                }
            )
    return lines

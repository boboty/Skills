"""EFS-04 payroll accrual tests (standard library only).

The tests use fictional aggregate amounts only.  They exercise the payroll
module end to end: balanced candidate generation, department/nature/account
reconciliation, the separate personal-borne presentation, the EFS-01 duplicate
/ conflict / replacement protection, the confirmation and mapping blocks, and
the standalone command line.
"""

import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal

from tests import support

SCRIPTS = os.path.join(
    support.ROOT, "skills", "enterprise-month-end", "scripts"
)
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import month_end_result as mer  # noqa: E402
from efs_core.amounts import (  # noqa: E402
    format_amount,
    parse_amount_text,
    sum_decimals,
)
from efs_core.canonical import sha256_hex  # noqa: E402
from efs_core.contexts import (  # noqa: E402
    AccountingPeriod,
    AccountingPolicy,
    ChartOfAccounts,
    Company,
    WorkspaceBinding,
)
from efs_core.errors import EfsError  # noqa: E402
from efs_core.identity import build_evidence, business_id, input_sha256  # noqa: E402
import payroll_engine as pe  # noqa: E402
import payroll_history as ph  # noqa: E402
from payroll_source import (  # noqa: E402
    PayrollConfirmation,
    PayrollSource,
)

COMPANY_ID = "demo-01"
LEDGER_ID = "ledger-001"
CURRENCY = "CNY"
PERIOD_ID = "2026-12"

EXECUTION_ID = "00000000-0000-4000-8000-000000000101"
STARTED_AT = "2026-12-31T10:00:00Z"
AS_OF = "2026-12-31T10:00:00Z"
VALID_UNTIL = "2026-12-31T10:00:01Z"
CONFIRMED_AT = "2026-12-31T09:00:00Z"

LATER_ID = "00000000-0000-4000-8000-000000000102"
LATER_AS_OF = "2026-12-31T10:05:00Z"
LATER_VALID_UNTIL = "2026-12-31T10:05:01Z"

REPLACE_ID = "00000000-0000-4000-8000-000000000103"
REPLACE_AS_OF = "2026-12-31T10:12:00Z"
REPLACE_VALID_UNTIL = "2026-12-31T10:12:01Z"

BINDING = {
    "companyId": COMPANY_ID,
    "ledgerId": LEDGER_ID,
    "currency": CURRENCY,
}
COMPANY = {
    "schemaVersion": "efs/company/v1",
    "companyId": COMPANY_ID,
    "ledgerId": LEDGER_ID,
    "name": "虚构工资样例企业",
    "currency": CURRENCY,
}
POLICY = {
    "schemaVersion": "efs/accounting-policy/v1",
    "companyId": COMPANY_ID,
    "ledgerId": LEDGER_ID,
    "policyId": "local",
    "revision": 1,
    "validFrom": "2026-01-01",
    "validTo": "2026-12-31",
    "scale": 2,
    "rounding": "HALF_UP",
}
ACCOUNTS = [
    ("1001", "库存现金"),
    ("2201", "应付职工薪酬-工资"),
    ("2202", "应付职工薪酬-社会保险费"),
    ("2203", "应付职工薪酬-住房公积金"),
    ("2241", "其他应付款-个人社保"),
    ("2242", "其他应付款-个人公积金"),
    ("5001", "生产成本"),
    ("5101", "制造费用"),
    ("5201", "管理费用"),
    ("5301", "销售费用"),
]
CHART = {
    "schemaVersion": "efs/chart-of-accounts/v1",
    "companyId": COMPANY_ID,
    "ledgerId": LEDGER_ID,
    "chartId": "main",
    "revision": 1,
    "periodId": PERIOD_ID,
    "accounts": [
        {"code": code, "name": name, "enabled": True, "postable": True}
        for code, name in ACCOUNTS
    ],
}
PERIOD = {
    "schemaVersion": "efs/accounting-period/v1",
    "companyId": COMPANY_ID,
    "ledgerId": LEDGER_ID,
    "periodId": PERIOD_ID,
    "startDate": "2026-12-01",
    "endDate": "2026-12-31",
    "status": "open",
}

ACCOUNT_MAPPING = {
    "revision": 1,
    "chartId": "main",
    "chartRevision": 1,
    "wagePayableCode": "2201",
    "socialInsurancePayableCode": "2202",
    "housingFundPayableCode": "2203",
}

DEFAULT_ALLOCATIONS = [
    {
        "departmentId": "dept-prod",
        "departmentName": "生产部",
        "expenseNature": "PRODUCTION",
        "expenseAccountCode": "5001",
        "grossWages": "120000.00",
        "employerSocialInsurance": "19200.00",
        "employerHousingFund": "9600.00",
        "personalSocialInsurance": "12600.00",
        "personalHousingFund": "9600.00",
    },
    {
        "departmentId": "dept-prod",
        "departmentName": "生产部",
        "expenseNature": "MANUFACTURING_OVERHEAD",
        "expenseAccountCode": "5101",
        "grossWages": "30000.00",
        "employerSocialInsurance": "4800.00",
        "employerHousingFund": "2400.00",
        "personalSocialInsurance": "3150.00",
        "personalHousingFund": "2400.00",
    },
    {
        "departmentId": "dept-admin",
        "departmentName": "行政部",
        "expenseNature": "ADMIN",
        "expenseAccountCode": "5201",
        "grossWages": "50000.005",
        "employerSocialInsurance": "8000.00",
        "employerHousingFund": "4000.00",
        "personalSocialInsurance": "5250.00",
        "personalHousingFund": "4000.00",
    },
    {
        "departmentId": "dept-sales",
        "departmentName": "销售部",
        "expenseNature": "SELLING",
        "expenseAccountCode": "5301",
        "grossWages": "20000.00",
        "employerSocialInsurance": "3200.00",
        "employerHousingFund": "1600.00",
        "personalSocialInsurance": "2100.00",
        "personalHousingFund": "1600.00",
    },
]

EXPECTED_GROSS = "220000.01"
EXPECTED_EMPLOYER_SI = "35200.00"
EXPECTED_EMPLOYER_HF = "17600.00"
EXPECTED_EMPLOYER = "52800.00"
EXPECTED_PERSONAL_SI = "23100.00"
EXPECTED_PERSONAL_HF = "17600.00"
EXPECTED_PERSONAL = "40700.00"
EXPECTED_EXPENSE = "272800.01"


def _contexts():
    return {
        "binding": WorkspaceBinding.from_mapping(BINDING),
        "company": Company.from_mapping(COMPANY),
        "policy": AccountingPolicy.from_mapping(POLICY),
        "chart": ChartOfAccounts.from_mapping(CHART),
        "period": AccountingPeriod.from_mapping(PERIOD),
    }


def _source_mapping(
    allocations=None,
    revision=1,
    source_id="payroll-2026-12-01",
    mapping=None,
    confirmation_id="payroll-confirm-01",
):
    return {
        "schemaVersion": "efs/payroll-accrual-source/v1",
        "companyId": COMPANY_ID,
        "ledgerId": LEDGER_ID,
        "periodId": PERIOD_ID,
        "sourceSystem": "payroll-fixture",
        "sourceId": source_id,
        "sourceRevision": revision,
        "confirmationRef": {"id": confirmation_id, "sha256": "0" * 64},
        "accountMapping": copy.deepcopy(mapping or ACCOUNT_MAPPING),
        "allocations": copy.deepcopy(
            DEFAULT_ALLOCATIONS if allocations is None else allocations
        ),
    }


def make_source(**changes):
    return PayrollSource.from_mapping(_source_mapping(**changes))


def business_of(source):
    return business_id(
        COMPANY_ID,
        LEDGER_ID,
        PERIOD_ID,
        pe.MODULE,
        source.source_system,
        source.source_id,
    )


def make_confirmation(source, **changes):
    data = {
        "kind": "payroll-confirmation",
        "companyId": COMPANY_ID,
        "ledgerId": LEDGER_ID,
        "businessId": business_of(source),
        "periodId": PERIOD_ID,
        "sourceSystem": source.source_system,
        "sourceId": source.source_id,
        "sourceRevision": source.source_revision,
        "sourceContentSha256": source.content_sha256(),
        "confirmedAt": CONFIRMED_AT,
        "confirmedBy": "虚构薪酬主管",
    }
    data.update(changes)
    return data


def source_with_confirmation(**changes):
    source = make_source(**changes)
    confirmation_data = make_confirmation(source)
    confirmation_id = changes.get("confirmation_id", "payroll-confirm-01")
    data = _source_mapping(**changes)
    data["confirmationRef"] = {
        "id": confirmation_id,
        "sha256": sha256_hex(confirmation_data),
    }
    return (
        PayrollSource.from_mapping(data),
        PayrollConfirmation.from_mapping(confirmation_data),
    )


def bind_confirmation(source, confirmation):
    data = source.to_dict()
    data["confirmationRef"] = {
        "id": source.confirmation_ref.id,
        "sha256": sha256_hex(confirmation),
    }
    return PayrollSource.from_mapping(data)


def build_review(
    source,
    results=(),
    as_of=AS_OF,
    valid_until=VALID_UNTIL,
    financial_status="unposted",
    history_complete=True,
    in_transit=False,
    withdrawals=(),
    current=None,
    replacement=None,
    posting=None,
    basis_id="basis-1",
):
    """Build a valid review and its EFS-01 reference table."""
    business = business_of(source)
    history_executions = sorted(
        (
            {
                "executionId": result.execution_record.execution_id,
                "sha256": sha256_hex(result.to_dict()),
            }
            for result in results
        ),
        key=lambda item: item["executionId"],
    )
    basis = {
        "kind": "basis",
        "companyId": COMPANY_ID,
        "ledgerId": LEDGER_ID,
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
        table["posting-1"] = posting
        basis["postingRef"] = {
            "id": "posting-1",
            "sha256": sha256_hex(posting),
        }
    elif financial_status == "notRequired":
        basis["reason"] = "外部确认无需计提"
    review = {
        "companyId": COMPANY_ID,
        "ledgerId": LEDGER_ID,
        "businessId": business,
        "asOf": as_of,
        "validUntil": valid_until,
        "basisRef": {"id": basis_id, "sha256": sha256_hex(basis)},
        "historyComplete": history_complete,
        "historyExecutions": history_executions,
        "financialStatus": financial_status,
        "withdrawals": [],
    }
    table[basis_id] = basis
    withdrawal_refs = {}
    for entry_id, execution_id, withdrawn_at in withdrawals:
        entry = {
            "kind": "withdrawal",
            "companyId": COMPANY_ID,
            "ledgerId": LEDGER_ID,
            "businessId": business,
            "executionId": execution_id,
            "withdrawnAt": withdrawn_at,
        }
        table[entry_id] = entry
        ref = {"id": entry_id, "sha256": sha256_hex(entry)}
        withdrawal_refs[execution_id] = ref
        review["withdrawals"].append(
            {"executionId": execution_id, "ref": ref}
        )
    review["withdrawals"].sort(key=lambda item: item["executionId"])
    if current is not None:
        review["currentExecutionId"] = current
    if replacement is not None:
        (
            entry_id,
            previous_execution_id,
            new_input_sha256,
            withdrawn_execution_id,
            authorized_at,
        ) = replacement
        withdrawal_ref = withdrawal_refs[withdrawn_execution_id]
        entry = {
            "kind": "replacement",
            "companyId": COMPANY_ID,
            "ledgerId": LEDGER_ID,
            "businessId": business,
            "previousExecutionId": previous_execution_id,
            "newInputSha256": new_input_sha256,
            "withdrawalRef": withdrawal_ref,
            "authorizedAt": authorized_at,
        }
        table[entry_id] = entry
        review["replacementRef"] = {
            "id": entry_id,
            "sha256": sha256_hex(entry),
        }
    return review, table


def history_item(result, source, review, table):
    return {
        "result": result.to_dict(),
        "materials": {
            "chart": copy.deepcopy(CHART),
            "company": copy.deepcopy(COMPANY),
            "period": copy.deepcopy(PERIOD),
            "policy": copy.deepcopy(POLICY),
            "review": copy.deepcopy(review),
            "source": source.to_dict(),
            "reviewEvidence": copy.deepcopy(table),
        },
    }


def evaluate(source, confirmation, review, table, history=(), execution_id=EXECUTION_ID, started_at=STARTED_AT, period=None):
    contexts = _contexts()
    if history and not hasattr(history[0], "result"):
        history = ph.parse_payroll_history(list(history))
    return pe.evaluate_payroll(
        contexts["binding"],
        contexts["company"],
        contexts["policy"],
        contexts["chart"],
        period or contexts["period"],
        source,
        confirmation,
        mer.parse_review(review),
        mer.parse_review_evidence(table),
        tuple(history),
        execution_id=execution_id,
        started_at=started_at,
    )


def first_run():
    source, confirmation = source_with_confirmation()
    review, table = build_review(source)
    result = evaluate(source, confirmation, review, table)
    return result, source, confirmation, review, table


def posting_projection(result):
    sums = {}
    for voucher in result.candidate_vouchers:
        for entry in voucher.entries:
            key = (voucher.slot, entry.account_code, entry.side)
            sums[key] = sum_decimals(
                [sums.get(key, Decimal(0)), parse_amount_text(entry.amount)]
            )
    entries = [
        {
            "slot": slot,
            "accountCode": code,
            "side": side,
            "amount": format_amount(value, 2),
        }
        for (slot, code, side), value in sorted(sums.items())
    ]
    return {
        "kind": "posting",
        "companyId": COMPANY_ID,
        "ledgerId": LEDGER_ID,
        "businessId": result.execution_record.business_id,
        "executionId": result.execution_record.execution_id,
        "postedAt": "2026-12-31T10:00:02Z",
        "periodId": PERIOD_ID,
        "currency": CURRENCY,
        "voucherNumbers": [
            "V-%03d" % index
            for index in range(1, len(result.candidate_vouchers) + 1)
        ],
        "entries": entries,
    }


def entry_total(voucher, side):
    return sum_decimals(
        [
            parse_amount_text(entry.amount)
            for entry in voucher.entries
            if entry.side == side
        ]
    )


def detail_component(detail_id):
    return detail_id.split(":", 2)[1]


def detail_key(detail_id):
    _, _, rest = detail_id.split(":", 2)
    department, nature = rest.rsplit(":", 1)
    return department, nature


class PayrollSuccessTests(unittest.TestCase):
    def test_success_generates_two_balanced_accrual_candidates(self):
        result = first_run()[0]
        record = result.execution_record
        self.assertEqual(record.status, "success")
        self.assertEqual(record.decision, "new")
        self.assertEqual(record.module, pe.MODULE)
        self.assertEqual(record.module_version, pe.MODULE_VERSION)
        slots = [voucher.slot for voucher in result.candidate_vouchers]
        self.assertEqual(slots, ["wages", "employer"])
        for voucher in result.candidate_vouchers:
            self.assertEqual(voucher.to_dict()["status"], "candidate")
            self.assertEqual(
                entry_total(voucher, "debit"), entry_total(voucher, "credit")
            )

    def test_candidate_totals_match_confirmed_summary(self):
        result = first_run()[0]
        vouchers = {voucher.slot: voucher for voucher in result.candidate_vouchers}
        self.assertEqual(
            entry_total(vouchers["wages"], "credit"),
            parse_amount_text(EXPECTED_GROSS),
        )
        self.assertEqual(
            entry_total(vouchers["employer"], "credit"),
            parse_amount_text(EXPECTED_EMPLOYER),
        )
        expense_total = entry_total(vouchers["wages"], "debit") + entry_total(
            vouchers["employer"], "debit"
        )
        self.assertEqual(expense_total, parse_amount_text(EXPECTED_EXPENSE))

    def test_personal_portion_is_details_only_and_not_an_extra_cost(self):
        result = first_run()[0]
        slots = {voucher.slot for voucher in result.candidate_vouchers}
        self.assertEqual(slots, {"wages", "employer"})
        personal_details = [
            detail
            for detail in result.details
            if detail_component(detail.detail_id) in ("personal-si", "personal-hf")
        ]
        self.assertTrue(personal_details)
        self.assertTrue(all(detail.slot is None for detail in personal_details))
        personal_total = sum_decimals(
            [parse_amount_text(detail.amount) for detail in personal_details]
        )
        self.assertEqual(personal_total, parse_amount_text(EXPECTED_PERSONAL))
        expense_codes = {"5001", "5101", "5201", "5301"}
        personal_payable_codes = {"2241", "2242"}
        for voucher in result.candidate_vouchers:
            for entry in voucher.entries:
                self.assertNotIn(entry.account_code, personal_payable_codes)
                if entry.side == "debit":
                    self.assertIn(entry.account_code, expense_codes)
        expense_total = sum_decimals(
            [
                parse_amount_text(entry.amount)
                for voucher in result.candidate_vouchers
                for entry in voucher.entries
                if entry.side == "debit"
            ]
        )
        self.assertEqual(expense_total, parse_amount_text(EXPECTED_EXPENSE))
        self.assertEqual(
            expense_total - parse_amount_text(EXPECTED_GROSS),
            parse_amount_text(EXPECTED_EMPLOYER),
        )

    def test_details_reconcile_total_department_and_nature(self):
        result = first_run()[0]
        by_component = {}
        by_department = {}
        by_nature = {}
        for detail in result.details:
            amount = parse_amount_text(detail.amount)
            component = detail_component(detail.detail_id)
            department, nature = detail_key(detail.detail_id)
            by_component[component] = sum_decimals(
                [by_component.get(component, Decimal(0)), amount]
            )
            by_department[department] = sum_decimals(
                [by_department.get(department, Decimal(0)), amount]
            )
            by_nature[nature] = sum_decimals(
                [by_nature.get(nature, Decimal(0)), amount]
            )
        self.assertEqual(
            by_component["gross"], parse_amount_text(EXPECTED_GROSS)
        )
        self.assertEqual(
            by_component["employer-si"],
            parse_amount_text(EXPECTED_EMPLOYER_SI),
        )
        self.assertEqual(
            by_component["employer-hf"],
            parse_amount_text(EXPECTED_EMPLOYER_HF),
        )
        self.assertEqual(
            by_component["personal-si"],
            parse_amount_text(EXPECTED_PERSONAL_SI),
        )
        self.assertEqual(
            by_component["personal-hf"],
            parse_amount_text(EXPECTED_PERSONAL_HF),
        )
        self.assertEqual(
            by_department["dept-prod"],
            parse_amount_text("213750.00"),
        )
        self.assertEqual(
            by_department["dept-admin"],
            parse_amount_text("71250.01"),
        )
        self.assertEqual(
            by_department["dept-sales"],
            parse_amount_text("28500.00"),
        )
        self.assertEqual(
            by_nature["PRODUCTION"], parse_amount_text("171000.00")
        )
        self.assertEqual(
            by_nature["MANUFACTURING_OVERHEAD"],
            parse_amount_text("42750.00"),
        )
        self.assertEqual(
            by_component["gross"]
            + by_component["employer-si"]
            + by_component["employer-hf"],
            parse_amount_text(EXPECTED_EXPENSE),
        )

    def test_rounding_detail_and_voucher_use_policy_scale(self):
        result = first_run()[0]
        target = next(
            detail
            for detail in result.details
            if detail.detail_id == "payroll:gross:dept-admin:ADMIN"
        )
        self.assertEqual(target.raw_amount, "50000.005")
        self.assertEqual(target.amount, "50000.01")
        self.assertEqual(target.rounding_delta, "0.005")
        for detail in result.details:
            self.assertEqual(len(detail.amount.split(".")[1]), 2)

    def test_candidate_identity_matches_scope(self):
        result = first_run()[0]
        record = result.execution_record
        for voucher in result.candidate_vouchers:
            self.assertEqual(voucher.company_id, COMPANY_ID)
            self.assertEqual(voucher.ledger_id, LEDGER_ID)
            self.assertEqual(voucher.period_id, PERIOD_ID)
            self.assertEqual(voucher.business_id, record.business_id)
            self.assertEqual(voucher.execution_id, record.execution_id)
            self.assertEqual(voucher.module, pe.MODULE)
            self.assertEqual(voucher.source_system, "payroll-fixture")
            self.assertEqual(voucher.source_id, "payroll-2026-12-01")


class PayrollRerunTests(unittest.TestCase):
    def test_same_input_is_a_duplicate_without_candidates(self):
        result, source, confirmation, review_a, table_a = first_run()
        history = [history_item(result, source, review_a, table_a)]
        review, table = build_review(
            source,
            results=[result],
            as_of=LATER_AS_OF,
            valid_until=LATER_VALID_UNTIL,
            current=result.execution_record.execution_id,
        )
        rerun = evaluate(
            source,
            confirmation,
            review,
            table,
            history=history,
            execution_id=LATER_ID,
            started_at=LATER_AS_OF,
        )
        self.assertEqual(rerun.execution_record.decision, "duplicate")
        self.assertEqual(rerun.execution_record.status, "success")
        self.assertEqual(rerun.details, ())
        self.assertEqual(rerun.candidate_vouchers, ())
        self.assertEqual(
            rerun.execution_record.previous_execution_id,
            result.execution_record.execution_id,
        )

    def test_reordered_allocations_are_the_same_confirmed_content(self):
        result, source, confirmation, review_a, table_a = first_run()
        reordered = list(DEFAULT_ALLOCATIONS)
        reordered.reverse()
        second, second_confirmation = source_with_confirmation(
            allocations=reordered
        )
        self.assertEqual(source.content_sha256(), second.content_sha256())
        history = [history_item(result, source, review_a, table_a)]
        review, table = build_review(
            second,
            results=[result],
            as_of=LATER_AS_OF,
            valid_until=LATER_VALID_UNTIL,
            current=result.execution_record.execution_id,
        )
        rerun = evaluate(
            second,
            second_confirmation,
            review,
            table,
            history=history,
            execution_id=LATER_ID,
            started_at=LATER_AS_OF,
        )
        self.assertEqual(rerun.execution_record.decision, "duplicate")

    def test_changed_input_conflicts_without_authorization(self):
        result, source, _, review_a, table_a = first_run()
        changed, confirmation = source_with_confirmation(
            revision=2,
            allocations=_allocations_with_gross("130000.00"),
        )
        review, table = build_review(
            changed,
            results=[result],
            as_of=LATER_AS_OF,
            valid_until=LATER_VALID_UNTIL,
            current=result.execution_record.execution_id,
        )
        history = [history_item(result, source, review_a, table_a)]
        rerun = evaluate(
            changed,
            confirmation,
            review,
            table,
            history=history,
            execution_id=LATER_ID,
            started_at=LATER_AS_OF,
        )
        self.assertEqual(rerun.execution_record.decision, "conflict")
        self.assertEqual(rerun.execution_record.status, "blocked")
        self.assertEqual(rerun.candidate_vouchers, ())
        self.assertEqual(rerun.issues[0].code, "CONFLICT")

    def test_posted_same_input_does_not_reissue(self):
        result, source, confirmation, review_a, table_a = first_run()
        posted = posting_projection(result)
        self.assertEqual(
            {entry["slot"] for entry in posted["entries"]},
            {"wages", "employer"},
        )
        review, table = build_review(
            source,
            results=[result],
            as_of=LATER_AS_OF,
            valid_until=LATER_VALID_UNTIL,
            financial_status="posted",
            posting=posted,
            current=result.execution_record.execution_id,
        )
        history = [history_item(result, source, review_a, table_a)]
        rerun = evaluate(
            source,
            confirmation,
            review,
            table,
            history=history,
            execution_id=LATER_ID,
            started_at=LATER_AS_OF,
        )
        self.assertEqual(rerun.execution_record.decision, "duplicate")
        self.assertEqual(rerun.candidate_vouchers, ())

    def test_posted_changed_input_is_blocked(self):
        result, source, _, review_a, table_a = first_run()
        posted = posting_projection(result)
        changed, confirmation = source_with_confirmation(
            revision=2,
            allocations=_allocations_with_gross("130000.00"),
        )
        review, table = build_review(
            changed,
            results=[result],
            as_of=LATER_AS_OF,
            valid_until=LATER_VALID_UNTIL,
            financial_status="posted",
            posting=posted,
            current=result.execution_record.execution_id,
        )
        history = [history_item(result, source, review_a, table_a)]
        rerun = evaluate(
            changed,
            confirmation,
            review,
            table,
            history=history,
            execution_id=LATER_ID,
            started_at=LATER_AS_OF,
        )
        self.assertEqual(rerun.execution_record.decision, "conflict")
        self.assertEqual(rerun.execution_record.status, "blocked")
        self.assertEqual(rerun.candidate_vouchers, ())

    def test_withdrawal_and_authorization_produce_a_replacement(self):
        result, source, _, review_a, table_a = first_run()
        changed, confirmation = source_with_confirmation(
            revision=2,
            allocations=_allocations_with_gross("130000.00"),
        )
        new_input = input_for(changed)
        review, table = build_review(
            changed,
            results=[result],
            as_of=REPLACE_AS_OF,
            valid_until=REPLACE_VALID_UNTIL,
            withdrawals=(
                (
                    "withdrawal-1",
                    result.execution_record.execution_id,
                    "2026-12-31T10:10:00Z",
                ),
            ),
            replacement=(
                "replacement-1",
                result.execution_record.execution_id,
                new_input,
                result.execution_record.execution_id,
                "2026-12-31T10:11:00Z",
            ),
        )
        history = [history_item(result, source, review_a, table_a)]
        rerun = evaluate(
            changed,
            confirmation,
            review,
            table,
            history=history,
            execution_id=REPLACE_ID,
            started_at=REPLACE_AS_OF,
        )
        self.assertEqual(rerun.execution_record.decision, "replace")
        self.assertEqual(
            rerun.execution_record.previous_execution_id,
            result.execution_record.execution_id,
        )
        self.assertEqual(len(rerun.candidate_vouchers), 2)


class PayrollMappingCompatibilityTests(unittest.TestCase):
    def test_legacy_personal_payable_mapping_is_optional_and_unused(self):
        mapping = copy.deepcopy(ACCOUNT_MAPPING)
        mapping["personalSocialInsurancePayableCode"] = "2241"
        mapping["personalHousingFundPayableCode"] = "2242"
        source, confirmation = source_with_confirmation(mapping=mapping)
        review, table = build_review(source)
        result = evaluate(source, confirmation, review, table)
        self.assertEqual(result.execution_record.status, "success")
        self.assertEqual(
            [voucher.slot for voucher in result.candidate_vouchers],
            ["wages", "employer"],
        )
        personal_details = [
            detail
            for detail in result.details
            if detail_component(detail.detail_id) in ("personal-si", "personal-hf")
        ]
        self.assertTrue(personal_details)
        self.assertTrue(all(detail.slot is None for detail in personal_details))
        # The legacy personal accounts are neither required nor used.
        used_codes = {
            entry.account_code
            for voucher in result.candidate_vouchers
            for entry in voucher.entries
        }
        self.assertNotIn("2241", used_codes)
        self.assertNotIn("2242", used_codes)

    def test_legacy_personal_accounts_may_be_omitted(self):
        source, confirmation = source_with_confirmation()
        self.assertNotIn(
            "personalSocialInsurancePayableCode",
            source.account_mapping.to_dict(),
        )
        review, table = build_review(source)
        result = evaluate(source, confirmation, review, table)
        self.assertEqual(
            [voucher.slot for voucher in result.candidate_vouchers],
            ["wages", "employer"],
        )
def _allocations_with_gross(gross):
    allocations = copy.deepcopy(DEFAULT_ALLOCATIONS)
    allocations[0]["grossWages"] = gross
    return allocations
def input_for(source):
    contexts = _contexts()
    materials = {
        "chart": contexts["chart"].to_dict(),
        "company": contexts["company"].to_dict(),
        "period": contexts["period"].to_dict(),
        "policy": contexts["policy"].to_dict(),
        "source": source.to_dict(),
    }
    return input_sha256(
        business_of(source),
        CURRENCY,
        pe.MODULE_VERSION,
        build_evidence(materials),
    )


class PayrollBlockedInputTests(unittest.TestCase):
    def _blocked(self, result, code):
        self.assertEqual(result.execution_record.status, "blocked")
        self.assertEqual(result.candidate_vouchers, ())
        self.assertTrue(
            any(issue.code == code for issue in result.issues),
            "missing issue %s in %s"
            % (code, [issue.code for issue in result.issues]),
        )

    def test_missing_confirmation_blocks(self):
        source = make_source()
        review, table = build_review(source)
        result = evaluate(source, None, review, table)
        self._blocked(result, pe.E_SOURCE_UNCONFIRMED)

    def test_confirmation_digest_mismatch_blocks(self):
        source = make_source()
        confirmation = make_confirmation(source, sourceContentSha256="f" * 64)
        source = bind_confirmation(source, confirmation)
        confirmation = PayrollConfirmation.from_mapping(confirmation)
        review, table = build_review(source)
        result = evaluate(source, confirmation, review, table)
        self._blocked(result, pe.E_CONFIRMATION_MISMATCH)

    def test_confirmation_for_another_revision_blocks(self):
        source = make_source(revision=2)
        confirmation = make_confirmation(source, sourceRevision=1)
        source = bind_confirmation(source, confirmation)
        confirmation = PayrollConfirmation.from_mapping(confirmation)
        review, table = build_review(source)
        result = evaluate(source, confirmation, review, table)
        self._blocked(result, pe.E_CONFIRMATION_MISMATCH)

    def test_confirmation_after_as_of_blocks(self):
        source = make_source()
        confirmation = make_confirmation(
            source, confirmedAt="2026-12-31T10:00:02Z"
        )
        source = bind_confirmation(source, confirmation)
        confirmation = PayrollConfirmation.from_mapping(confirmation)
        review, table = build_review(source)
        result = evaluate(source, confirmation, review, table)
        self._blocked(result, pe.E_CONFIRMATION_MISMATCH)

    def test_unusable_account_mapping_blocks(self):
        mapping = copy.deepcopy(ACCOUNT_MAPPING)
        mapping["wagePayableCode"] = "9999"
        source, confirmation = source_with_confirmation(mapping=mapping)
        review, table = build_review(source)
        result = evaluate(source, confirmation, review, table)
        self._blocked(result, pe.E_ACCOUNT_UNMAPPED)

    def test_chart_revision_mismatch_blocks(self):
        mapping = copy.deepcopy(ACCOUNT_MAPPING)
        mapping["chartRevision"] = 2
        source, confirmation = source_with_confirmation(mapping=mapping)
        review, table = build_review(source)
        result = evaluate(source, confirmation, review, table)
        self._blocked(result, pe.E_CHART_MISMATCH)

    def test_duplicate_payable_accounts_block(self):
        mapping = copy.deepcopy(ACCOUNT_MAPPING)
        mapping["housingFundPayableCode"] = mapping["wagePayableCode"]
        source, confirmation = source_with_confirmation(mapping=mapping)
        review, table = build_review(source)
        result = evaluate(source, confirmation, review, table)
        self._blocked(result, pe.E_ACCOUNT_CONFLICT)

    def test_expense_account_reused_as_payable_blocks(self):
        mapping = copy.deepcopy(ACCOUNT_MAPPING)
        mapping["wagePayableCode"] = "5001"
        source, confirmation = source_with_confirmation(mapping=mapping)
        review, table = build_review(source)
        result = evaluate(source, confirmation, review, table)
        self._blocked(result, pe.E_ACCOUNT_CONFLICT)

    def test_personal_portion_above_gross_blocks(self):
        allocations = copy.deepcopy(DEFAULT_ALLOCATIONS)
        allocations[0]["personalSocialInsurance"] = "120000.01"
        source, confirmation = source_with_confirmation(allocations=allocations)
        review, table = build_review(source)
        result = evaluate(source, confirmation, review, table)
        self._blocked(result, pe.E_PERSONAL_EXCEEDS_GROSS)

    def test_zero_allocation_row_blocks(self):
        allocations = copy.deepcopy(DEFAULT_ALLOCATIONS)
        allocations[1] = {
            "departmentId": "dept-empty",
            "departmentName": "空行部门",
            "expenseNature": "ADMIN",
            "expenseAccountCode": "5201",
            "grossWages": "0.00",
            "employerSocialInsurance": "0.00",
            "employerHousingFund": "0.00",
            "personalSocialInsurance": "0.00",
            "personalHousingFund": "0.00",
        }
        source, confirmation = source_with_confirmation(allocations=allocations)
        review, table = build_review(source)
        result = evaluate(source, confirmation, review, table)
        self._blocked(result, pe.E_ROW_EMPTY)

    def test_duplicate_allocation_key_is_rejected_when_parsing(self):
        allocations = copy.deepcopy(DEFAULT_ALLOCATIONS)
        allocations.append(copy.deepcopy(allocations[0]))
        with self.assertRaises(EfsError) as caught:
            make_source(allocations=allocations)
        self.assertEqual(caught.exception.code, "EFS_STRUCT_DUPLICATE")

    def test_closed_period_blocks(self):
        period = dict(PERIOD)
        period["status"] = "closed"
        source, confirmation = source_with_confirmation()
        review, table = build_review(source)
        result = evaluate(
            source,
            confirmation,
            review,
            table,
            period=AccountingPeriod.from_mapping(period),
        )
        self._blocked(result, "EFS_PERIOD_CLOSED")

    def test_zero_accrual_at_policy_scale_is_a_warning(self):
        allocations = [
            {
                "departmentId": "dept-tiny",
                "departmentName": "尾差部门",
                "expenseNature": "ADMIN",
                "expenseAccountCode": "5201",
                "grossWages": "0.004",
                "employerSocialInsurance": "0.004",
                "employerHousingFund": "0.004",
                "personalSocialInsurance": "0.001",
                "personalHousingFund": "0.001",
            }
        ]
        source, confirmation = source_with_confirmation(allocations=allocations)
        review, table = build_review(source)
        result = evaluate(source, confirmation, review, table)
        self.assertEqual(result.execution_record.status, "warning")
        self.assertEqual(result.candidate_vouchers, ())
        self.assertEqual(result.issues[0].code, pe.E_ZERO_ACCRUAL)
        self.assertTrue(result.details)


class PayrollHistoryTests(unittest.TestCase):
    def test_history_requires_the_versioned_payroll_source(self):
        result, source, _, review, table = first_run()
        item = history_item(result, source, review, table)
        parsed = ph.parse_payroll_history([item])
        self.assertEqual(len(parsed), 1)
        self.assertIsInstance(parsed[0].materials["source"], PayrollSource)
        broken = copy.deepcopy(item)
        broken["materials"]["source"].pop("sourceRevision")
        with self.assertRaises(EfsError):
            ph.parse_payroll_history([broken])

    def test_confirmation_table_is_separate_from_the_result(self):
        result, _, _, _, _ = first_run()
        data = result.to_dict()
        self.assertEqual(
            sorted(data),
            ["candidateVouchers", "details", "executionRecord", "issues", "schemaVersion"],
        )
        self.assertNotIn("confirmation", data)
        self.assertNotIn("payrollConfirmation", data)


class PayrollVerifyTests(unittest.TestCase):
    def test_verify_reproduces_the_recorded_result(self):
        result, source, confirmation, review, table = first_run()
        contexts = _contexts()
        summary = pe.verify_payroll_result(
            contexts["binding"],
            contexts["company"],
            contexts["policy"],
            contexts["chart"],
            contexts["period"],
            source,
            confirmation,
            mer.parse_review(review),
            mer.parse_review_evidence(table),
            (),
            result,
        )
        self.assertEqual(summary["decision"], "new")
        self.assertEqual(summary["candidates"], 2)

    def test_verify_rejects_a_tampered_amount(self):
        result, source, confirmation, review, table = first_run()
        data = copy.deepcopy(result.to_dict())
        data["candidateVouchers"][0]["summary"] = "篡改后的摘要"
        tampered = mer.parse_month_end_result(data)
        contexts = _contexts()
        with self.assertRaises(EfsError) as caught:
            pe.verify_payroll_result(
                contexts["binding"],
                contexts["company"],
                contexts["policy"],
                contexts["chart"],
                contexts["period"],
                source,
                confirmation,
                mer.parse_review(review),
                mer.parse_review_evidence(table),
                (),
                tampered,
            )
        self.assertEqual(caught.exception.code, "EFS_RESULT_INCONSISTENT")


class PayrollCommandLineTests(unittest.TestCase):
    def _write_bundle(self, directory, source, confirmation, review, table, history=()):
        payloads = {
            "workspace-binding.json": BINDING,
            "company.json": COMPANY,
            "accounting-policy.json": POLICY,
            "chart-of-accounts.json": CHART,
            "accounting-period.json": PERIOD,
            "payroll-source.json": source.to_dict(),
            "payroll-evidence.json": {
                source.confirmation_ref.id: confirmation.to_dict()
            },
            "review.json": review,
            "review-evidence.json": table,
            "history.json": list(history),
        }
        for name, payload in payloads.items():
            with open(
                os.path.join(directory, name), "w", encoding="utf-8"
            ) as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)

    def _run(self, *args):
        script = os.path.join(SCRIPTS, "payroll_accrual.py")
        return subprocess.run(
            [sys.executable, "-I", "-B", "-S", script] + list(args),
            cwd=support.ROOT,
            capture_output=True,
            text=True,
        )

    def test_cli_generates_and_verifies_a_result(self):
        source, confirmation = source_with_confirmation()
        review, table = build_review(source)
        with tempfile.TemporaryDirectory(prefix="efs04-cli-") as directory:
            self._write_bundle(directory, source, confirmation, review, table)
            output = os.path.join(directory, "result.json")
            generated = self._run(
                "--input",
                directory,
                "--output",
                output,
                "--execution-id",
                EXECUTION_ID,
                "--started-at",
                STARTED_AT,
            )
            self.assertEqual(generated.returncode, 0, generated.stderr)
            with open(output, encoding="utf-8") as handle:
                data = json.load(handle)
            self.assertEqual(data["executionRecord"]["status"], "success")
            self.assertEqual(len(data["candidateVouchers"]), 2)
            verified = self._run("--input", directory, "--verify", output)
            self.assertEqual(verified.returncode, 0, verified.stderr)
            self.assertIn("verification: OK", verified.stdout)

    def test_cli_rejects_a_mismatched_binding(self):
        source, confirmation = source_with_confirmation()
        review, table = build_review(source)
        with tempfile.TemporaryDirectory(prefix="efs04-cli-bad-") as directory:
            self._write_bundle(directory, source, confirmation, review, table)
            binding = dict(BINDING)
            binding["ledgerId"] = "ledger-999"
            with open(
                os.path.join(directory, "workspace-binding.json"),
                "w",
                encoding="utf-8",
            ) as handle:
                json.dump(binding, handle)
            output = os.path.join(directory, "result.json")
            failed = self._run(
                "--input",
                directory,
                "--output",
                output,
                "--execution-id",
                EXECUTION_ID,
                "--started-at",
                STARTED_AT,
            )
            self.assertEqual(failed.returncode, 2)
            self.assertIn("decision=rejected", failed.stdout)
            self.assertIn("EFS_CONTEXT_BINDING_MISMATCH", failed.stderr)

    def test_reference_example_verifies(self):
        example = os.path.join(
            support.ROOT,
            "skills",
            "enterprise-month-end",
            "references",
            "payroll-accrual-example",
        )
        verified = self._run(
            "--input", example, "--verify", os.path.join(example, "result.json")
        )
        self.assertEqual(verified.returncode, 0, verified.stderr)
        self.assertIn("verification: OK", verified.stdout)

    def test_cli_rejects_missing_policy(self):
        source, confirmation = source_with_confirmation()
        review, table = build_review(source)
        with tempfile.TemporaryDirectory(prefix="efs04-cli-missing-") as directory:
            self._write_bundle(directory, source, confirmation, review, table)
            os.remove(os.path.join(directory, "accounting-policy.json"))
            failed = self._run("--input", directory)
            self.assertEqual(failed.returncode, 2)
            self.assertIn("EFS_FILE_MISSING", failed.stderr)


if __name__ == "__main__":
    unittest.main()

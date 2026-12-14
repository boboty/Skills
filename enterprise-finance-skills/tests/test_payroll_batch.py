"""EFS-R06 payroll batch accrual, business memory and candidate vouchers.

Every amount, department and account here is invented.  The checks drive the
same public functions the CLI uses (``run_basis`` / ``run_accrue``) against a
temporary state root outside the source tree, so they cover the batch document,
the reusable memory, cross-month reuse, effective-period changes and the
candidate voucher output.
"""

import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from decimal import Decimal

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "enterprise-month-end", "scripts")
for _path in (ROOT, SCRIPTS):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import payroll_batch as batch  # noqa: E402
from efs_core.amounts import parse_amount_text, sum_decimals  # noqa: E402
from efs_core.errors import EfsError  # noqa: E402
from efs_core.voucher import parse_voucher  # noqa: E402

COMPANY = "demo-r06"
LEDGER = "ledger-r06"
CURRENCY = "CNY"
PERIOD = "2026-12"

MAPPING = {
    "wagePayableCode": "2201",
    "socialInsurancePayableCode": "2202",
    "housingFundPayableCode": "2203",
}
ACCOUNTS = ("2201", "2202", "2203", "5001", "5101", "5201", "5301")

DEFAULT_ROWS = [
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


def _document(rows=None, period=PERIOD, mapping=None, policy=None, **overrides):
    document = {
        "schemaVersion": "efs/payroll-batch/v1",
        "companyId": COMPANY,
        "ledgerId": LEDGER,
        "currency": CURRENCY,
        "periodId": period,
        "policy": policy or {"scale": 2, "rounding": "HALF_UP"},
        "accounts": [{"code": code} for code in ACCOUNTS],
        "accountMapping": dict(mapping or MAPPING),
        "allocations": [
            dict(row)
            for row in (DEFAULT_ROWS if rows is None else rows)
        ],
    }
    document.update(overrides)
    return document


def _args(**overrides):
    base = {
        "action": None,
        "period": PERIOD,
        "out": None,
        "state": None,
        "company": None,
        "ledger": None,
        "currency": None,
        "input": None,
        "save_basis": False,
        "reuse_previous_standard": False,
        "reuse_declaration": None,
    }
    base.update(overrides)
    return types.SimpleNamespace(**base)


def _load(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _component_total(result, component):
    values = [
        parse_amount_text(item["amount"], "/detail")
        for item in result["details"]
        if item["component"] == component
    ]
    return sum_decimals(values, "/detail")


def _voucher_side(voucher, side):
    return sum_decimals(
        [
            parse_amount_text(entry["amount"], "/voucher")
            for entry in voucher["entries"]
            if entry["side"] == side
        ],
        "/voucher",
    )


class _BatchCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="efs-r06-batch-")
        self.state = os.path.join(self.root, "state")
        self.counter = 0

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    # -- helpers -----------------------------------------------------------
    def _input(self, document):
        self.counter += 1
        path = os.path.join(self.root, "input-%d.json" % self.counter)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(document, handle, ensure_ascii=False)
        return path

    def _out(self, name="out"):
        path = os.path.join(self.root, name)
        os.makedirs(path, exist_ok=True)
        return path

    def _accrue(self, document=None, out="out", **overrides):
        options = {
            "period": (document or {}).get("periodId", PERIOD),
            "out": self._out(out),
        }
        if document is not None:
            options["input"] = self._input(document)
        options.update(overrides)
        batch.run_accrue(_args(**options))
        return _load(os.path.join(options["out"], "payroll-batch-result.json"))

    def _save(self, document=None, out="out", **overrides):
        overrides.setdefault("state", self.state)
        overrides.setdefault("save_basis", True)
        return self._accrue(document, out=out, **overrides)

    def _basis_path(self, company=COMPANY, ledger=LEDGER):
        return os.path.join(
            self.state, company, ledger, batch.STATE_DIRNAME, batch.BASIS_NAME
        )

    def _period_path(self, period, company=COMPANY, ledger=LEDGER):
        return os.path.join(
            self.state,
            company,
            ledger,
            batch.STATE_DIRNAME,
            batch.PERIODS_DIRNAME,
            period + ".json",
        )

    def _basis(self):
        return _load(self._basis_path())

    def _bytes(self, path):
        with open(path, "rb") as handle:
            return handle.read()


class BatchComputationTests(_BatchCase):
    def test_single_call_writes_details_subtotals_and_balanced_candidates(self):
        result = self._accrue(_document(), out="dec")
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["voucherStatus"], "candidate")
        self.assertFalse(result["posted"])
        self.assertEqual(result["module"], "payroll-accrual")
        self.assertEqual(len(result["details"]), 20)

        totals = result["totals"]
        self.assertEqual(totals["gross"], "220000.01")
        self.assertEqual(totals["employerSocialInsurance"], "35200.00")
        self.assertEqual(totals["employerHousingFund"], "17600.00")
        self.assertEqual(totals["employerTotal"], "52800.00")
        self.assertEqual(totals["personalSocialInsurance"], "23100.00")
        self.assertEqual(totals["personalHousingFund"], "17600.00")
        self.assertEqual(totals["expenseTotal"], "272800.01")

        # Detail sums equal the totals, and the rounding delta is disclosed.
        self.assertEqual(_component_total(result, "gross"), parse_amount_text(totals["gross"], "/"))
        self.assertEqual(
            _component_total(result, "employer-si"),
            parse_amount_text(totals["employerSocialInsurance"], "/"),
        )
        rounding = [
            item
            for item in result["details"]
            if item["rawAmount"] == "50000.005"
        ]
        self.assertEqual(len(rounding), 1)
        self.assertEqual(rounding[0]["amount"], "50000.01")
        self.assertEqual(rounding[0]["roundingDelta"], "0.005")

        # Department and attribution subtotals reconcile with the totals.
        department_gross = sum_decimals(
            [parse_amount_text(row["gross"], "/") for row in result["byDepartment"]],
            "/",
        )
        self.assertEqual(department_gross, parse_amount_text(totals["gross"], "/"))
        self.assertEqual(len(result["byDepartment"]), 3)
        self.assertEqual(len(result["byExpenseAttribution"]), 4)
        self.assertEqual(len(result["byAccount"]), 4)
        admin = next(
            row
            for row in result["byExpenseAttribution"]
            if row["departmentId"] == "dept-admin"
        )
        self.assertEqual(admin["expenseAccountCode"], "5201")
        self.assertEqual(admin["gross"], "50000.01")

        self.assertEqual(
            [voucher["slot"] for voucher in result["candidateVouchers"]],
            ["wages", "employer"],
        )
        for voucher in result["candidateVouchers"]:
            self.assertEqual(voucher["status"], "candidate")
            self.assertEqual(
                _voucher_side(voucher, "debit"),
                _voucher_side(voucher, "credit"),
            )
        wages, employer = result["candidateVouchers"]
        credit_total = _voucher_side(wages, "credit")
        self.assertEqual(credit_total, parse_amount_text(totals["gross"], "/"))
        employer_credit = _voucher_side(employer, "credit")
        self.assertEqual(
            employer_credit,
            parse_amount_text(totals["employerTotal"], "/"),
        )

        # Two candidates are written as an array document.
        out = self._out("dec")
        self.assertTrue(
            os.path.isfile(os.path.join(out, "payroll-batch-result.json"))
        )
        self.assertTrue(os.path.isfile(os.path.join(out, "summary.md")))
        self.assertTrue(os.path.isfile(os.path.join(out, "vouchers.json")))
        self.assertFalse(os.path.isfile(os.path.join(out, "voucher.json")))
        with open(os.path.join(out, "details.csv"), encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 20)
        self.assertEqual(
            sum_decimals(
                [parse_amount_text(row["amount"], "/") for row in rows], "/"
            ),
            parse_amount_text(totals["expenseTotal"], "/")
            + parse_amount_text(totals["personalSocialInsurance"], "/")
            + parse_amount_text(totals["personalHousingFund"], "/"),
        )

    def test_single_candidate_is_written_as_voucher_json(self):
        row = {
            "departmentId": "dept-only",
            "expenseNature": "ADMIN",
            "expenseAccountCode": "5201",
            "grossWages": "10000.00",
        }
        document = _document(
            [row],
            socialInsuranceApplicable=False,
            housingFundApplicable=False,
            accountMapping={"wagePayableCode": "2201"},
        )
        result = self._accrue(document, out="one")
        self.assertEqual(result["voucherStatus"], "candidate")
        self.assertEqual(len(result["candidateVouchers"]), 1)
        self.assertTrue(os.path.isfile(os.path.join(self._out("one"), "voucher.json")))
        self.assertFalse(
            os.path.isfile(os.path.join(self._out("one"), "vouchers.json"))
        )
        self.assertEqual(result["totals"]["employerTotal"], "0.00")

    def test_personal_portion_is_details_only(self):
        result = self._accrue(_document(), out="personal")
        personal = [
            item
            for item in result["details"]
            if item["component"] in ("personal-si", "personal-hf")
        ]
        self.assertTrue(personal)
        for item in personal:
            self.assertNotIn("slot", item)
        vouchers = json.dumps(result["candidateVouchers"], ensure_ascii=False)
        self.assertNotIn("personal", vouchers)
        # Personal withholding never becomes an expense.
        self.assertEqual(
            parse_amount_text(result["totals"]["expenseTotal"], "/"),
            parse_amount_text(result["totals"]["gross"], "/")
            + parse_amount_text(result["totals"]["employerTotal"], "/"),
        )

    def test_row_order_does_not_change_the_result(self):
        first = self._accrue(_document(), out="a")
        reversed_document = _document(list(reversed(DEFAULT_ROWS)))
        second = self._accrue(reversed_document, out="b")
        self.assertEqual(first, second)

    def test_duplicate_department_and_expense_nature_is_rejected(self):
        document = _document()
        document["allocations"].append(dict(document["allocations"][0]))
        with self.assertRaises(EfsError) as caught:
            self._accrue(document)
        self.assertEqual(caught.exception.code, "EFS_STRUCT_DUPLICATE")
        self.assertIn("/allocations/", caught.exception.path)


class ApplicabilityTests(_BatchCase):
    def test_declared_housing_fund_not_applicable_is_omitted(self):
        row = {
            "departmentId": "dept-admin",
            "expenseNature": "ADMIN",
            "expenseAccountCode": "5201",
            "grossWages": "10000.00",
            "employerSocialInsurance": "1600.00",
            "personalSocialInsurance": "1000.00",
        }
        document = _document(
            [row],
            housingFundApplicable=False,
            accountMapping={
                "wagePayableCode": "2201",
                "socialInsurancePayableCode": "2202",
            },
        )
        result = self._accrue(document, out="nohf")
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["voucherStatus"], "candidate")
        self.assertFalse(
            any(item["component"].endswith("-hf") for item in result["details"])
        )
        self.assertEqual(result["totals"]["employerHousingFund"], "0.00")
        self.assertEqual(result["totals"]["personalHousingFund"], "0.00")
        employer = result["candidateVouchers"][1]
        self.assertEqual(
            [entry["accountCode"] for entry in employer["entries"]],
            ["5201", "2202"],
        )

    def test_missing_housing_fund_without_declaration_is_rejected(self):
        row = dict(DEFAULT_ROWS[0])
        del row["employerHousingFund"]
        with self.assertRaises(EfsError) as caught:
            self._accrue(_document([row]))
        self.assertEqual(caught.exception.code, "EFS_STRUCT_MISSING_FIELD")
        self.assertTrue(
            caught.exception.path.endswith("/employerHousingFund")
        )

    def test_nonzero_housing_fund_declared_not_applicable_is_a_conflict(self):
        row = dict(DEFAULT_ROWS[0])
        row["employerHousingFund"] = "1.00"
        with self.assertRaises(EfsError) as caught:
            self._accrue(
                _document([row], housingFundApplicable=False)
            )
        self.assertEqual(caught.exception.code, batch.E_BATCH_CONFLICT)

    def test_missing_social_insurance_without_declaration_is_rejected(self):
        row = dict(DEFAULT_ROWS[0])
        del row["personalSocialInsurance"]
        with self.assertRaises(EfsError) as caught:
            self._accrue(_document([row]))
        self.assertEqual(caught.exception.code, "EFS_STRUCT_MISSING_FIELD")


class CrossMonthTests(_BatchCase):
    def test_month_without_rows_or_declaration_is_refused(self):
        self._save(_document(), out="dec")
        december = self._bytes(self._period_path(PERIOD))
        with self.assertRaises(EfsError) as caught:
            batch.run_accrue(
                _args(
                    period="2027-01",
                    out=self._out("jan"),
                    state=self.state,
                )
            )
        self.assertEqual(caught.exception.code, batch.E_PERIOD_DATA_MISSING)
        self.assertFalse(os.path.isfile(self._period_path("2027-01")))
        self.assertEqual(
            self._bytes(self._period_path(PERIOD)), december
        )

    def test_explicit_reuse_declaration_records_its_source(self):
        self._save(_document(), out="dec")
        batch.run_accrue(
            _args(
                period="2027-01",
                out=self._out("jan"),
                state=self.state,
                reuse_previous_standard=True,
                reuse_declaration="本月沿用上月标准且无变化",
            )
        )
        result = _load(
            os.path.join(self._out("jan"), "payroll-batch-result.json")
        )
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["dataSource"], "reused_previous_standard")
        source = result["reuseSource"]
        self.assertEqual(source["previousPeriodId"], PERIOD)
        self.assertEqual(source["declaration"], "本月沿用上月标准且无变化")
        self.assertEqual(len(source["previousDigest"]), 64)
        self.assertEqual(result["totals"]["gross"], "220000.01")
        record = _load(self._period_path("2027-01"))
        self.assertEqual(record["dataSource"], "reused_previous_standard")
        self.assertEqual(record["reuseSource"]["previousPeriodId"], PERIOD)
        self.assertEqual(
            record["appliedAllocations"], _load(self._period_path(PERIOD))["appliedAllocations"]
        )

    def test_new_month_data_changes_only_that_period(self):
        self._save(_document(), out="dec")
        december = self._bytes(self._period_path(PERIOD))
        changed = [
            {
                "departmentId": "dept-admin",
                "expenseNature": "ADMIN",
                "expenseAccountCode": "5201",
                "grossWages": "60000.00",
                "employerSocialInsurance": "9000.00",
                "employerHousingFund": "3000.00",
                "personalSocialInsurance": "6000.00",
                "personalHousingFund": "3000.00",
            }
        ]
        january = self._accrue(
            _document(changed, period="2027-01"),
            out="jan",
            state=self.state,
        )
        self.assertEqual(january["totals"]["gross"], "60000.00")
        self.assertEqual(
            self._bytes(self._period_path(PERIOD)), december
        )
        first = self._bytes(self._period_path("2027-01"))
        self._accrue(
            _document(changed, period="2027-01"),
            out="jan-again",
            state=self.state,
        )
        self.assertEqual(
            self._bytes(self._period_path("2027-01")), first
        )

    def test_reuse_declaration_with_current_rows_is_rejected(self):
        self._save(_document(), out="dec")
        with self.assertRaises(EfsError) as caught:
            self._accrue(
                _document(period="2027-01"),
                out="jan",
                state=self.state,
                reuse_previous_standard=True,
            )
        self.assertEqual(caught.exception.code, batch.E_BATCH_CONFLICT)

    def test_same_month_recompute_is_idempotent(self):
        self._save(_document(), out="dec")
        first = self._bytes(self._period_path(PERIOD))
        self._accrue(_document(), out="dec-again", state=self.state, save_basis=True)
        self.assertEqual(
            self._bytes(self._period_path(PERIOD)), first
        )

    def test_replay_does_not_rewrite_the_basis(self):
        self._save(_document(), out="dec")
        before = self._bytes(self._basis_path())
        self._save(_document(), out="dec-again")
        self.assertEqual(self._bytes(self._basis_path()), before)


class EffectivePeriodTests(_BatchCase):
    def test_basis_init_saves_facts_without_computing(self):
        document = _document(rows=[])
        batch.run_basis(
            _args(action="init", state=self.state, input=self._input(document))
        )
        basis = self._basis()
        self.assertEqual(
            basis["policyRevisions"],
            [{"effectivePeriod": PERIOD, "scale": 2, "rounding": "HALF_UP"}],
        )
        self.assertEqual(
            basis["accountMappingRevisions"][0]["wagePayableCode"], "2201"
        )
        self.assertFalse(os.path.isfile(self._period_path(PERIOD)))
        # A later monthly call reuses the saved policy and mapping.
        document = _document()
        del document["policy"]
        del document["accountMapping"]
        result = self._accrue(document, out="after-init", state=self.state)
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["totals"]["gross"], "220000.01")

    def test_mapping_change_applies_from_its_effective_period(self):
        self._save(_document(), out="dec")
        december = self._bytes(self._period_path(PERIOD))
        update = _document(rows=[], period=None)
        del update["periodId"]
        # The basis action does not need a chart copy; keep the mapping
        # revision self-consistent without a stale accounts list.
        update.pop("accounts")
        update["effectivePeriod"] = "2027-02"
        update["accountMapping"] = {
            "wagePayableCode": "2211",
            "socialInsurancePayableCode": "2202",
            "housingFundPayableCode": "2203",
        }
        batch.run_basis(
            _args(
                action="update",
                state=self.state,
                input=self._input(update),
            )
        )
        self.assertEqual(
            self._bytes(self._period_path(PERIOD)), december
        )

        row = dict(DEFAULT_ROWS[0])
        january_doc = _document([row], period="2027-01")
        del january_doc["policy"]
        del january_doc["accountMapping"]
        del january_doc["accounts"]
        january = self._accrue(january_doc, out="jan", state=self.state)
        self.assertIn(
            "2201",
            [entry["accountCode"] for entry in january["candidateVouchers"][0]["entries"]],
        )
        february_doc = _document([row], period="2027-02")
        del february_doc["policy"]
        del february_doc["accountMapping"]
        del february_doc["accounts"]
        february = self._accrue(february_doc, out="feb", state=self.state)
        self.assertIn(
            "2211",
            [entry["accountCode"] for entry in february["candidateVouchers"][0]["entries"]],
        )

    def test_basis_update_without_effective_period_is_rejected(self):
        self._save(_document(), out="dec")
        update = _document(rows=[])
        del update["periodId"]
        with self.assertRaises(EfsError) as caught:
            batch.run_basis(
                _args(action="update", state=self.state, input=self._input(update))
            )
        self.assertEqual(
            caught.exception.code, batch.E_EFFECTIVE_REQUIRED
        )
        self.assertIn("effectivePeriod", caught.exception.path)

    def test_invalid_effective_period_is_rejected(self):
        self._save(_document(), out="dec")
        update = _document(rows=[])
        del update["periodId"]
        update["effectivePeriod"] = "2027-13"
        with self.assertRaises(EfsError) as caught:
            batch.run_basis(
                _args(action="update", state=self.state, input=self._input(update))
            )
        self.assertEqual(caught.exception.code, "EFS_VALUE_PERIOD")

    def test_basis_show_reports_the_saved_facts(self):
        self._save(_document(), out="dec")
        out = self._out("show")
        batch.run_basis(
            _args(
                action="show",
                state=self.state,
                company=COMPANY,
                ledger=LEDGER,
                out=out,
            )
        )
        summary = _load(os.path.join(out, "basis-summary.json"))
        self.assertEqual(summary["companyId"], COMPANY)
        self.assertEqual(summary["policy"]["scale"], 2)
        self.assertEqual(
            summary["accountMapping"]["wagePayableCode"], "2201"
        )
        self.assertEqual(len(summary["attributions"]), 4)
        self.assertEqual(
            [row["periodId"] for row in summary["periods"]], [PERIOD]
        )


class BlockingTests(_BatchCase):
    def test_unmapped_expense_account_blocks_only_that_row(self):
        good = dict(DEFAULT_ROWS[0])
        bad = dict(DEFAULT_ROWS[1])
        bad["expenseAccountCode"] = "9999"
        document = _document([good, bad])
        result = self._accrue(document, out="partial")
        self.assertEqual(result["status"], "partial_blocked")
        self.assertEqual(result["voucherStatus"], "blocked")
        self.assertEqual(result["candidateVouchers"], [])
        self.assertEqual(len(result["blockedRows"]), 1)
        self.assertEqual(
            result["blockedRows"][0]["departmentId"], "dept-prod"
        )
        self.assertTrue(
            all(
                item["departmentId"] != "dept-prod"
                or item["expenseNature"] != "MANUFACTURING_OVERHEAD"
                for item in result["details"]
            )
        )
        self.assertFalse(
            os.path.isfile(os.path.join(self._out("partial"), "voucher.json"))
        )
        self.assertFalse(
            os.path.isfile(os.path.join(self._out("partial"), "vouchers.json"))
        )

    def test_personal_portion_above_gross_blocks_the_batch(self):
        good = dict(DEFAULT_ROWS[0])
        bad = dict(DEFAULT_ROWS[3])
        bad["grossWages"] = "1000.00"
        bad["personalSocialInsurance"] = "2000.00"
        result = self._accrue(_document([good, bad]), out="blocked")
        self.assertEqual(result["status"], "partial_blocked")
        self.assertEqual(result["candidateVouchers"], [])
        self.assertEqual(
            result["blockedRows"][0]["issues"][0]["code"],
            batch.E_PERSONAL_EXCEEDS_GROSS,
        )

    def test_closed_period_blocks_without_vouchers(self):
        result = self._accrue(
            _document(periodStatus="closed"), out="closed"
        )
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["voucherStatus"], "blocked")
        self.assertEqual(result["candidateVouchers"], [])
        self.assertEqual(result["issues"][0]["code"], "EFS_PERIOD_CLOSED")

    def test_zero_accrual_warns_without_candidates(self):
        row = {
            "departmentId": "dept-tiny",
            "expenseNature": "ADMIN",
            "expenseAccountCode": "5201",
            "grossWages": "0.004",
            "employerSocialInsurance": "0.004",
            "employerHousingFund": "0.004",
            "personalSocialInsurance": "0.001",
            "personalHousingFund": "0.001",
        }
        result = self._accrue(_document([row]), out="zero")
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["voucherStatus"], "no_accrual")
        self.assertEqual(result["candidateVouchers"], [])
        self.assertEqual(
            [warning["code"] for warning in result["warnings"]],
            [batch.E_ZERO_ACCRUAL],
        )

    def test_wholly_zero_input_warns_without_candidates(self):
        row = {
            "departmentId": "dept-zero",
            "expenseNature": "ADMIN",
            "expenseAccountCode": "5201",
            "grossWages": "0.00",
            "employerSocialInsurance": "0.00",
            "employerHousingFund": "0.00",
            "personalSocialInsurance": "0.00",
            "personalHousingFund": "0.00",
        }
        result = self._accrue(_document([row]), out="zero-exact")
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["voucherStatus"], "no_accrual")
        self.assertEqual(result["details"], [])
        self.assertEqual(result["candidateVouchers"], [])
        self.assertEqual(
            [warning["code"] for warning in result["warnings"]],
            [batch.E_ZERO_ACCRUAL],
        )

    def test_missing_policy_is_rejected(self):
        document = _document()
        del document["policy"]
        with self.assertRaises(EfsError) as caught:
            self._accrue(document)
        self.assertEqual(caught.exception.code, batch.E_POLICY_REQUIRED)

    def test_missing_mapping_is_rejected(self):
        document = _document()
        del document["accountMapping"]
        with self.assertRaises(EfsError) as caught:
            self._accrue(document)
        self.assertEqual(caught.exception.code, batch.E_MAPPING_REQUIRED)

    def test_missing_expense_account_is_rejected(self):
        row = dict(DEFAULT_ROWS[0])
        del row["expenseAccountCode"]
        with self.assertRaises(EfsError) as caught:
            self._accrue(_document([row]))
        self.assertEqual(caught.exception.code, batch.E_ACCOUNT_UNMAPPED)
        self.assertTrue(
            caught.exception.path.endswith("/expenseAccountCode")
        )


class IsolationTests(_BatchCase):
    def test_account_sets_do_not_share_basis_or_periods(self):
        other_mapping = {
            "wagePayableCode": "2211",
            "socialInsurancePayableCode": "2212",
            "housingFundPayableCode": "2213",
        }
        first = _document()
        second = _document(
            mapping=other_mapping,
            accounts=[
                {"code": code}
                for code in ("2211", "2212", "2213", "5001", "5101", "5201", "5301")
            ],
        )
        second["companyId"] = "demo-r06-b"
        second["ledgerId"] = "ledger-r06-b"
        for document in (first, second):
            self._accrue(document, out=document["companyId"], state=self.state, save_basis=True)
        self.assertTrue(
            os.path.isfile(self._basis_path("demo-r06", "ledger-r06"))
        )
        self.assertTrue(
            os.path.isfile(self._basis_path("demo-r06-b", "ledger-r06-b"))
        )
        self.assertEqual(
            _load(self._basis_path("demo-r06", "ledger-r06"))[
                "accountMappingRevisions"
            ][-1]["wagePayableCode"],
            "2201",
        )
        self.assertEqual(
            _load(self._basis_path("demo-r06-b", "ledger-r06-b"))[
                "accountMappingRevisions"
            ][-1]["wagePayableCode"],
            "2211",
        )
        self.assertTrue(os.path.isfile(self._period_path(PERIOD, "demo-r06", "ledger-r06")))
        self.assertTrue(
            os.path.isfile(self._period_path(PERIOD, "demo-r06-b", "ledger-r06-b"))
        )
        second_record = _load(
            self._period_path(PERIOD, "demo-r06-b", "ledger-r06-b")
        )
        self.assertEqual(second_record["status"], "computed")
        self.assertEqual(
            second_record["result"]["candidateVouchers"][0]["entries"][-1][
                "accountCode"
            ],
            "2211",
        )

    def test_state_root_inside_the_installation_is_rejected(self):
        inside = os.path.join(ROOT, "tmp-r06-state")
        with self.assertRaises(EfsError) as caught:
            batch.run_accrue(
                _args(
                    period=PERIOD,
                    out=self._out("reject"),
                    state=inside,
                    input=self._input(_document()),
                )
            )
        self.assertEqual(caught.exception.code, batch.E_BATCH_LAYOUT)
        self.assertFalse(os.path.exists(inside))


class R2RegressionTests(_BatchCase):
    """Regressions for the R1 independent verification findings."""

    def _update_basis(self, effective, policy=None, mapping=None, attributions=None):
        document = {
            "schemaVersion": "efs/payroll-batch/v1",
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "effectivePeriod": effective,
        }
        if policy is not None:
            document["policy"] = policy
        if mapping is not None:
            document["accountMapping"] = mapping
        if attributions is not None:
            document["attributions"] = attributions
        batch.run_basis(
            _args(action="update", state=self.state, input=self._input(document))
        )

    def _reuse_document(self, period, previous=None, **extra):
        reuse = {"declaration": "本月沿用上月标准且无变化"}
        if previous is not None:
            reuse["previousPeriodId"] = previous
        document = {
            "schemaVersion": "efs/payroll-batch/v1",
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": period,
            "reusePreviousStandard": reuse,
        }
        document.update(extra)
        return document

    def test_candidate_vouchers_are_explicitly_unposted(self):
        result = self._accrue(_document(), out="posted")
        self.assertTrue(result["candidateVouchers"])
        for voucher in result["candidateVouchers"]:
            self.assertIs(voucher["posted"], False)
        file_vouchers = _load(os.path.join(self._out("posted"), "vouchers.json"))
        self.assertEqual(file_vouchers, result["candidateVouchers"])
        for voucher in file_vouchers:
            self.assertIs(voucher["posted"], False)
        row = {
            "departmentId": "dept-only",
            "expenseNature": "ADMIN",
            "expenseAccountCode": "5201",
            "grossWages": "10000.00",
        }
        single_doc = _document(
            [row],
            socialInsuranceApplicable=False,
            housingFundApplicable=False,
            accountMapping={"wagePayableCode": "2201"},
        )
        single = self._accrue(single_doc, out="posted-single")
        self.assertIs(single["candidateVouchers"][0]["posted"], False)
        self.assertIs(
            _load(os.path.join(self._out("posted-single"), "voucher.json"))[
                "posted"
            ],
            False,
        )

    def test_summary_uses_precise_personal_disclosure(self):
        self._accrue(_document(), out="summary")
        with open(
            os.path.join(self._out("summary"), "summary.md"), encoding="utf-8"
        ) as handle:
            text = handle.read()
        self.assertIn("仅在明细与下列披露性小计中列示", text)
        self.assertNotIn("仅在明细中列示", text)

    def test_reuse_gap_without_previous_month_record_is_rejected(self):
        self._save(_document(), out="dec")
        with self.assertRaises(EfsError) as caught:
            batch.run_accrue(
                _args(
                    period="2027-02",
                    out=self._out("feb"),
                    state=self.state,
                    reuse_previous_standard=True,
                )
            )
        self.assertEqual(caught.exception.code, batch.E_REUSE_SOURCE)
        self.assertIn("2027-01", caught.exception.message)
        self.assertFalse(os.path.isfile(self._period_path("2027-02")))

    def test_reuse_with_explicit_previous_period_allows_a_gap(self):
        self._save(_document(), out="dec")
        result = self._accrue(
            self._reuse_document("2027-02", previous=PERIOD),
            out="feb-gap",
            state=self.state,
        )
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["reuseSource"]["previousPeriodId"], PERIOD)
        self.assertTrue(os.path.isfile(self._period_path("2027-02")))

    def test_reuse_with_explicit_housing_fund_not_applicable_excludes_it(self):
        self._save(_document(), out="dec")
        result = self._accrue(
            self._reuse_document("2027-01", housingFundApplicable=False),
            out="jan-nohf",
            state=self.state,
        )
        self.assertEqual(result["status"], "computed")
        self.assertFalse(result["housingFundApplicable"])
        self.assertEqual(result["totals"]["employerHousingFund"], "0.00")
        self.assertEqual(result["totals"]["personalHousingFund"], "0.00")
        self.assertFalse(
            any(item["component"].endswith("-hf") for item in result["details"])
        )
        employer = result["candidateVouchers"][1]
        self.assertNotIn(
            "2203", [entry["accountCode"] for entry in employer["entries"]]
        )
        override = result["reuseSource"]["applicabilityOverrides"]["housingFund"]
        self.assertEqual(
            override["excludedAmounts"]["employerHousingFund"], "17600.00"
        )
        self.assertEqual(
            override["excludedAmounts"]["personalHousingFund"], "17600.00"
        )
        self.assertIn(
            batch.E_REUSE_APPLICABILITY_OVERRIDE,
            [warning["code"] for warning in result["warnings"]],
        )
        record = _load(self._period_path("2027-01"))
        self.assertFalse(record["applicability"]["housingFund"])
        self.assertFalse(
            any(
                "employer-hf" in row["amounts"]
                for row in record["appliedAllocations"]
            )
        )

    def test_reuse_follows_target_period_effective_configuration(self):
        self._save(_document(), out="dec")
        self._update_basis(
            "2027-01",
            policy={"scale": 2, "rounding": "HALF_EVEN"},
            mapping={"wagePayableCode": "2211"},
            attributions=[
                {
                    "departmentId": "dept-prod",
                    "expenseNature": "PRODUCTION",
                    "expenseAccountCode": "5010",
                }
            ],
        )
        reuse = self._accrue(
            None,
            out="jan-reuse-effective",
            state=self.state,
            period="2027-01",
            reuse_previous_standard=True,
        )
        self.assertEqual(reuse["policy"]["rounding"], "HALF_EVEN")
        self.assertEqual(reuse["accountMapping"]["wagePayableCode"], "2211")
        wages = reuse["candidateVouchers"][0]
        self.assertIn(
            "5010",
            [
                entry["accountCode"]
                for entry in wages["entries"]
                if entry["side"] == "debit"
            ],
        )
        self.assertIn(
            "2211",
            [
                entry["accountCode"]
                for entry in wages["entries"]
                if entry["side"] == "credit"
            ],
        )
        rows = [dict(row) for row in DEFAULT_ROWS]
        for row in rows:
            row.pop("expenseAccountCode")
        fresh = self._accrue(
            {
                "schemaVersion": "efs/payroll-batch/v1",
                "companyId": COMPANY,
                "ledgerId": LEDGER,
                "currency": CURRENCY,
                "periodId": "2027-01",
                "allocations": rows,
            },
            out="jan-new-effective",
            state=self.state,
        )
        self.assertEqual(reuse["totals"], fresh["totals"])
        self.assertEqual(reuse["candidateVouchers"], fresh["candidateVouchers"])
        self.assertEqual(
            reuse["byExpenseAttribution"], fresh["byExpenseAttribution"]
        )

    def test_future_effective_first_import_is_rejected(self):
        document = _document()
        document["effectivePeriod"] = "2027-02"
        with self.assertRaises(EfsError) as caught:
            self._accrue(document, out="future", state=self.state, save_basis=True)
        self.assertEqual(caught.exception.code, batch.E_EFFECTIVE_NOT_APPLICABLE)
        self.assertFalse(os.path.isfile(self._basis_path()))
        self.assertFalse(os.path.isfile(self._period_path(PERIOD)))

    def test_rejected_save_basis_writes_no_business_memory(self):
        source = _document()
        document = {
            key: source[key]
            for key in (
                "schemaVersion",
                "companyId",
                "ledgerId",
                "currency",
                "periodId",
                "policy",
                "accountMapping",
            )
        }
        with self.assertRaises(EfsError) as caught:
            self._accrue(document, out="no-rows", state=self.state, save_basis=True)
        self.assertEqual(caught.exception.code, batch.E_PERIOD_DATA_MISSING)
        self.assertFalse(os.path.isfile(self._basis_path()))
        self.assertFalse(os.path.isfile(self._period_path(PERIOD)))

    def test_blocked_row_reports_original_input_index(self):
        document = _document()
        document["allocations"][0]["expenseAccountCode"] = "5999"
        result = self._accrue(document, out="orig-index")
        self.assertEqual(result["status"], "partial_blocked")
        blocked = result["blockedRows"][0]
        self.assertEqual(blocked["departmentId"], "dept-prod")
        self.assertEqual(blocked["expenseNature"], "PRODUCTION")
        self.assertEqual(blocked["sourceIndex"], 0)
        self.assertIn(
            "/allocations/0/expenseAccountCode",
            [issue["path"] for issue in blocked["issues"]],
        )

    def test_missing_amount_reports_original_input_index(self):
        document = _document(list(reversed(DEFAULT_ROWS)))
        document["allocations"][0].pop("grossWages")
        with self.assertRaises(EfsError) as caught:
            self._accrue(document)
        self.assertEqual(caught.exception.path, "/allocations/0/grossWages")


class R3RegressionTests(_BatchCase):
    """Regressions for the R2 independent verification findings."""

    def test_batch_voucher_contract_and_frozen_v1_export(self):
        result = self._accrue(_document(), out="contract")
        candidates = result["candidateVouchers"]
        self.assertEqual(len(candidates), 2)
        for voucher in candidates:
            self.assertEqual(
                voucher["schemaVersion"], batch.VERSION_BATCH_VOUCHER
            )
            self.assertEqual(voucher["status"], "candidate")
            self.assertIs(voucher["posted"], False)
            with self.assertRaises(EfsError) as caught:
                parse_voucher(voucher)
            self.assertEqual(
                caught.exception.code, "EFS_STRUCT_UNKNOWN_FIELD"
            )
        self.assertEqual(
            _load(os.path.join(self._out("contract"), "vouchers.json")),
            candidates,
        )
        exported = _load(
            os.path.join(self._out("contract"), "vouchers-v1.json")
        )
        self.assertEqual(len(exported), 2)
        for batch_voucher, public in zip(candidates, exported):
            expected = dict(batch_voucher)
            expected["schemaVersion"] = "efs/voucher/v1"
            expected.pop("posted")
            self.assertEqual(public, expected)
            self.assertEqual(parse_voucher(public).to_dict(), public)

        row = {
            "departmentId": "dept-only",
            "expenseNature": "ADMIN",
            "expenseAccountCode": "5201",
            "grossWages": "10000.00",
        }
        document = _document(
            [row],
            socialInsuranceApplicable=False,
            housingFundApplicable=False,
            accountMapping={"wagePayableCode": "2201"},
        )
        single = self._accrue(document, out="contract-single")
        single_batch = _load(
            os.path.join(self._out("contract-single"), "voucher.json")
        )
        single_public = _load(
            os.path.join(self._out("contract-single"), "voucher-v1.json")
        )
        self.assertEqual(single_batch, single["candidateVouchers"][0])
        self.assertEqual(parse_voucher(single_public).to_dict(), single_public)
        self.assertNotIn("posted", single_public)
        self.assertFalse(
            os.path.isfile(
                os.path.join(self._out("contract-single"), "vouchers.json")
            )
        )

    def test_blocked_save_basis_does_not_persist_and_retry_succeeds(self):
        document = _document()
        document["periodStatus"] = "closed"
        result = self._accrue(
            document, out="blocked", state=self.state, save_basis=True
        )
        self.assertEqual(result["status"], "blocked")
        self.assertFalse(os.path.isfile(self._basis_path()))
        self.assertFalse(os.path.isfile(self._period_path(PERIOD)))
        retry = self._accrue(
            _document(), out="retry", state=self.state, save_basis=True
        )
        self.assertEqual(retry["status"], "computed")
        self.assertTrue(os.path.isfile(self._basis_path()))
        self.assertTrue(os.path.isfile(self._period_path(PERIOD)))

    def test_blocked_run_does_not_overwrite_a_computed_period(self):
        self._save(_document(), out="dec")
        basis_before = self._bytes(self._basis_path())
        period_before = self._bytes(self._period_path(PERIOD))
        closed = self._accrue(
            _document(periodStatus="closed"),
            out="closed",
            state=self.state,
            save_basis=True,
        )
        self.assertEqual(closed["status"], "blocked")
        self.assertEqual(self._bytes(self._basis_path()), basis_before)
        self.assertEqual(
            self._bytes(self._period_path(PERIOD)), period_before
        )
        reuse = self._accrue(
            None,
            out="jan",
            state=self.state,
            period="2027-01",
            reuse_previous_standard=True,
        )
        self.assertEqual(reuse["status"], "computed")

    def test_subsequent_reusable_change_requires_explicit_effective_period(self):
        self._save(_document(), out="dec")
        basis_before = self._bytes(self._basis_path())
        changed = _document(
            period="2027-01", policy={"scale": 2, "rounding": "HALF_EVEN"}
        )
        with self.assertRaises(EfsError) as caught:
            self._accrue(
                changed, out="jan-implicit", state=self.state, save_basis=True
            )
        self.assertEqual(caught.exception.code, batch.E_EFFECTIVE_REQUIRED)
        self.assertEqual(self._bytes(self._basis_path()), basis_before)
        self.assertFalse(os.path.isfile(self._period_path("2027-01")))
        changed["effectivePeriod"] = "2027-01"
        explicit = self._accrue(
            changed, out="jan-explicit", state=self.state, save_basis=True
        )
        self.assertEqual(explicit["status"], "computed")
        self.assertEqual(explicit["policy"]["rounding"], "HALF_EVEN")
        revisions = self._basis()["policyRevisions"]
        self.assertIn(
            {"effectivePeriod": "2027-01", "scale": 2, "rounding": "HALF_EVEN"},
            revisions,
        )

    def test_unchanged_resend_does_not_require_effective_period(self):
        self._save(_document(), out="dec")
        revisions = len(self._basis()["attributionRevisions"])
        result = self._accrue(
            _document(period="2027-01"),
            out="jan-same",
            state=self.state,
            save_basis=True,
        )
        self.assertEqual(result["status"], "computed")
        self.assertEqual(
            len(self._basis()["attributionRevisions"]), revisions
        )

    def test_basis_update_requires_explicit_effective_period(self):
        self._save(_document(), out="dec")
        basis_before = self._bytes(self._basis_path())
        update = {
            "schemaVersion": "efs/payroll-batch/v1",
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2027-02",
            "policy": {"scale": 2, "rounding": "HALF_EVEN"},
        }
        with self.assertRaises(EfsError) as caught:
            batch.run_basis(
                _args(
                    action="update",
                    state=self.state,
                    input=self._input(update),
                )
            )
        self.assertEqual(caught.exception.code, batch.E_EFFECTIVE_REQUIRED)
        self.assertEqual(self._bytes(self._basis_path()), basis_before)
        update["effectivePeriod"] = "2027-02"
        batch.run_basis(
            _args(
                action="update",
                state=self.state,
                input=self._input(update),
            )
        )
        self.assertIn(
            {"effectivePeriod": "2027-02", "scale": 2, "rounding": "HALF_EVEN"},
            self._basis()["policyRevisions"],
        )

    def test_gross_format_error_reports_original_input_row(self):
        document = _document(list(reversed(DEFAULT_ROWS)))
        document["allocations"][0]["grossWages"] = 100
        with self.assertRaises(EfsError) as caught:
            self._accrue(document)
        self.assertEqual(caught.exception.code, "EFS_AMOUNT_FORMAT")
        self.assertEqual(caught.exception.path, "/allocations/0/grossWages")

    def test_contribution_format_error_reports_original_input_row(self):
        document = _document(list(reversed(DEFAULT_ROWS)))
        document["allocations"][0]["employerHousingFund"] = 100
        with self.assertRaises(EfsError) as caught:
            self._accrue(document)
        self.assertEqual(caught.exception.code, "EFS_AMOUNT_FORMAT")
        self.assertEqual(
            caught.exception.path, "/allocations/0/employerHousingFund"
        )


class R4RegressionTests(_BatchCase):
    """Regressions for the R3 verification finding (attribution naming)."""

    def _versions(self, department="dept-prod", nature="PRODUCTION"):
        return [
            (
                item["effectivePeriod"],
                item.get("departmentName"),
                item["expenseAccountCode"],
            )
            for item in self._basis()["attributionRevisions"]
            if item["departmentId"] == department
            and item["expenseNature"] == nature
        ]

    def _historical_rows(self):
        rows = [dict(row) for row in DEFAULT_ROWS]
        rows[0].pop("departmentName")
        rows[0].pop("expenseAccountCode")
        return rows

    def test_attribution_rename_is_versioned_from_its_effective_period(self):
        self._save(_document(), out="dec")
        historical = _document(self._historical_rows())
        before = self._accrue(historical, out="dec-before", state=self.state)
        period_bytes = self._bytes(self._period_path(PERIOD))
        update = {
            "schemaVersion": "efs/payroll-batch/v1",
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "effectivePeriod": "2027-02",
            "attributions": [
                {
                    "departmentId": "dept-prod",
                    "expenseNature": "PRODUCTION",
                    "expenseAccountCode": "5001",
                    "departmentName": "新版部门名",
                }
            ],
        }
        batch.run_basis(
            _args(
                action="update",
                state=self.state,
                input=self._input(update),
            )
        )
        self.assertIn(
            ("2026-12", "生产部", "5001"),
            self._versions(),
        )
        self.assertIn(
            ("2027-02", "新版部门名", "5001"),
            self._versions(),
        )
        self.assertEqual(
            self._bytes(self._period_path(PERIOD)), period_bytes
        )
        after = self._accrue(historical, out="dec-after", state=self.state)
        for result in (before, after):
            row = next(
                detail
                for detail in result["details"]
                if detail["detailId"]
                == "payroll:gross:dept-prod:PRODUCTION"
            )
            self.assertEqual(row["departmentName"], "生产部")
        self.assertEqual(before, after)
        self.assertEqual(
            self._bytes(self._period_path(PERIOD)), period_bytes
        )
        february = self._accrue(
            _document(self._historical_rows(), period="2027-02"),
            out="feb",
            state=self.state,
        )
        row = next(
            detail
            for detail in february["details"]
            if detail["detailId"] == "payroll:gross:dept-prod:PRODUCTION"
        )
        self.assertEqual(row["departmentName"], "新版部门名")

    def test_attribution_rename_without_effective_period_is_rejected(self):
        self._save(_document(), out="dec")
        basis_before = self._bytes(self._basis_path())
        january = _document(period="2027-01")
        january["allocations"][0]["departmentName"] = "无生效期改名"
        with self.assertRaises(EfsError) as caught:
            self._accrue(
                january, out="jan", state=self.state, save_basis=True
            )
        self.assertEqual(caught.exception.code, batch.E_EFFECTIVE_REQUIRED)
        self.assertEqual(self._bytes(self._basis_path()), basis_before)
        self.assertFalse(os.path.isfile(self._period_path("2027-01")))
        self.assertEqual(
            self._versions(), [("2026-12", "生产部", "5001")]
        )

    def test_attribution_rename_with_explicit_effective_period_is_versioned(self):
        self._save(_document(), out="dec")
        period_bytes = self._bytes(self._period_path(PERIOD))
        january = _document(period="2027-01")
        january["allocations"][0]["departmentName"] = "一月新名"
        january["effectivePeriod"] = "2027-01"
        result = self._accrue(
            january, out="jan", state=self.state, save_basis=True
        )
        self.assertEqual(result["status"], "computed")
        self.assertIn(("2026-12", "生产部", "5001"), self._versions())
        self.assertIn(("2027-01", "一月新名", "5001"), self._versions())
        self.assertEqual(
            self._bytes(self._period_path(PERIOD)), period_bytes
        )
        replay = self._accrue(_document(), out="dec-replay", state=self.state)
        row = next(
            detail
            for detail in replay["details"]
            if detail["detailId"] == "payroll:gross:dept-prod:PRODUCTION"
        )
        self.assertEqual(row["departmentName"], "生产部")
        self.assertEqual(
            self._bytes(self._period_path(PERIOD)), period_bytes
        )

    def test_same_attribution_name_update_adds_no_version(self):
        self._save(_document(), out="dec")
        before = self._versions()
        update = {
            "schemaVersion": "efs/payroll-batch/v1",
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "effectivePeriod": "2027-02",
            "attributions": [
                {
                    "departmentId": "dept-prod",
                    "expenseNature": "PRODUCTION",
                    "expenseAccountCode": "5001",
                    "departmentName": "生产部",
                }
            ],
        }
        batch.run_basis(
            _args(
                action="update",
                state=self.state,
                input=self._input(update),
            )
        )
        self.assertEqual(self._versions(), before)


class R5RegressionTests(_BatchCase):
    """Regressions for the R4 verification findings (name resolution)."""

    def _versions(self, department="dept-prod", nature="PRODUCTION"):
        return [
            (
                item["effectivePeriod"],
                item.get("departmentName"),
                item["expenseAccountCode"],
            )
            for item in self._basis()["attributionRevisions"]
            if item["departmentId"] == department
            and item["expenseNature"] == nature
        ]

    def _row(self, *, name=None, account=None):
        row = dict(DEFAULT_ROWS[0])
        if name is None:
            row.pop("departmentName")
        else:
            row["departmentName"] = name
        if account is None:
            row.pop("expenseAccountCode")
        else:
            row["expenseAccountCode"] = account
        return row

    def _detail(self, result):
        return next(
            detail
            for detail in result["details"]
            if detail["detailId"] == "payroll:gross:dept-prod:PRODUCTION"
        )

    def test_rename_without_account_requires_and_records_effective_period(self):
        self._save(_document(), out="dec")
        basis_before = self._bytes(self._basis_path())
        january = _document(
            [self._row(name="只改名不重传科目")] + [
                dict(row) for row in DEFAULT_ROWS[1:]
            ],
            period="2027-01",
        )
        with self.assertRaises(EfsError) as caught:
            self._accrue(
                january, out="jan", state=self.state, save_basis=True
            )
        self.assertEqual(caught.exception.code, batch.E_EFFECTIVE_REQUIRED)
        self.assertEqual(self._bytes(self._basis_path()), basis_before)
        self.assertFalse(os.path.isfile(self._period_path("2027-01")))
        self.assertEqual(
            self._versions(), [("2026-12", "生产部", "5001")]
        )
        february = _document(
            [self._row(name="二月新名")] + [
                dict(row) for row in DEFAULT_ROWS[1:]
            ],
            period="2027-02",
        )
        february["effectivePeriod"] = "2027-02"
        first = self._accrue(
            february, out="feb", state=self.state, save_basis=True
        )
        self.assertEqual(self._detail(first)["departmentName"], "二月新名")
        self.assertIn(
            ("2027-02", "二月新名", "5001"), self._versions()
        )
        later = _document(
            [self._row()] + [dict(row) for row in DEFAULT_ROWS[1:]],
            period="2027-02",
        )
        repeated = self._accrue(later, out="feb-repeat", state=self.state)
        self.assertEqual(
            self._detail(repeated)["departmentName"], "二月新名"
        )

    def test_resending_same_account_inherits_saved_name(self):
        self._save(_document(), out="dec")
        update = {
            "schemaVersion": "efs/payroll-batch/v1",
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "effectivePeriod": "2027-02",
            "attributions": [
                {
                    "departmentId": "dept-prod",
                    "expenseNature": "PRODUCTION",
                    "expenseAccountCode": "5001",
                    "departmentName": "新版部门名",
                }
            ],
        }
        batch.run_basis(
            _args(
                action="update",
                state=self.state,
                input=self._input(update),
            )
        )
        omitted = _document(
            [self._row()] + [dict(row) for row in DEFAULT_ROWS[1:]],
            period="2027-02",
        )
        explicit = _document(
            [self._row(account="5001")] + [
                dict(row) for row in DEFAULT_ROWS[1:]
            ],
            period="2027-02",
        )
        first = self._accrue(omitted, out="feb-omitted", state=self.state)
        second = self._accrue(explicit, out="feb-explicit", state=self.state)
        for result in (first, second):
            self.assertEqual(
                self._detail(result)["departmentName"], "新版部门名"
            )
        self.assertEqual(first, second)

    def test_account_change_without_name_inherits_previous_name(self):
        self._save(_document(), out="dec")
        update = {
            "schemaVersion": "efs/payroll-batch/v1",
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "effectivePeriod": "2027-02",
            "attributions": [
                {
                    "departmentId": "dept-prod",
                    "expenseNature": "PRODUCTION",
                    "expenseAccountCode": "5099",
                }
            ],
        }
        batch.run_basis(
            _args(
                action="update",
                state=self.state,
                input=self._input(update),
            )
        )
        self.assertIn(("2026-12", "生产部", "5001"), self._versions())
        self.assertIn(("2027-02", "生产部", "5099"), self._versions())
        accounts = [{"code": code} for code in ACCOUNTS + ("5099",)]
        direct = self._accrue(
            _document(
                [self._row()] + [dict(row) for row in DEFAULT_ROWS[1:]],
                period="2027-02",
                accounts=accounts,
            ),
            out="feb-direct",
            state=self.state,
        )
        reuse = self._accrue(
            {
                "schemaVersion": "efs/payroll-batch/v1",
                "companyId": COMPANY,
                "ledgerId": LEDGER,
                "currency": CURRENCY,
                "periodId": "2027-02",
                "reusePreviousStandard": {
                    "declaration": "本月沿用上月标准且无变化",
                    "previousPeriodId": "2026-12",
                },
            },
            out="feb-reuse",
            state=self.state,
        )
        for result in (direct, reuse):
            detail = self._detail(result)
            self.assertEqual(detail["expenseAccountCode"], "5099")
            self.assertEqual(detail["departmentName"], "生产部")
        self.assertEqual(direct["totals"], reuse["totals"])
        self.assertEqual(
            direct["candidateVouchers"], reuse["candidateVouchers"]
        )


class R6RegressionTests(_BatchCase):
    """Regressions for the R5 same-call name/effective-version findings."""

    def _versions(self, department="dept-prod", nature="PRODUCTION"):
        return [
            (
                item["effectivePeriod"],
                item.get("departmentName"),
                item["expenseAccountCode"],
            )
            for item in self._basis()["attributionRevisions"]
            if item["departmentId"] == department
            and item["expenseNature"] == nature
        ]

    def _detail(self, result):
        return next(
            detail
            for detail in result["details"]
            if detail["detailId"] == "payroll:gross:dept-prod:PRODUCTION"
        )

    def _applied(self, period):
        record = _load(self._period_path(period))
        return next(
            item
            for item in record["appliedAllocations"]
            if item["departmentId"] == "dept-prod"
            and item["expenseNature"] == "PRODUCTION"
        )

    def _update_basis(self, effective, attributions):
        batch.run_basis(
            _args(
                action="update",
                state=self.state,
                input=self._input(
                    {
                        "schemaVersion": "efs/payroll-batch/v1",
                        "companyId": COMPANY,
                        "ledgerId": LEDGER,
                        "currency": CURRENCY,
                        "effectivePeriod": effective,
                        "attributions": attributions,
                    }
                ),
            )
        )

    def _rows(self, *, name=None, account=None):
        rows = [dict(row) for row in DEFAULT_ROWS]
        if name is None:
            rows[0].pop("departmentName")
        else:
            rows[0]["departmentName"] = name
        if account is None:
            rows[0].pop("expenseAccountCode")
        else:
            rows[0]["expenseAccountCode"] = account
        return rows

    def test_same_call_account_change_uses_inherited_name_on_first_run(self):
        self._save(_document(), out="dec")
        accounts = [{"code": code} for code in ACCOUNTS + ("5099",)]
        document = {
            "schemaVersion": "efs/payroll-batch/v1",
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2027-02",
            "effectivePeriod": "2027-02",
            "accounts": accounts,
            "attributions": [
                {
                    "departmentId": "dept-prod",
                    "expenseNature": "PRODUCTION",
                    "expenseAccountCode": "5099",
                }
            ],
            "allocations": self._rows(),
        }
        first = self._accrue(
            document, out="feb", state=self.state, save_basis=True
        )
        detail = self._detail(first)
        self.assertEqual(detail["expenseAccountCode"], "5099")
        self.assertEqual(detail["departmentName"], "生产部")
        self.assertIn(("2027-02", "生产部", "5099"), self._versions())
        self.assertEqual(self._applied("2027-02")["departmentName"], "生产部")
        second = self._accrue(
            {
                "schemaVersion": "efs/payroll-batch/v1",
                "companyId": COMPANY,
                "ledgerId": LEDGER,
                "currency": CURRENCY,
                "periodId": "2027-02",
                "accounts": accounts,
                "allocations": self._rows(),
            },
            out="feb-again",
            state=self.state,
        )
        self.assertEqual(self._detail(second)["departmentName"], "生产部")
        self.assertEqual(first["totals"], second["totals"])

    def test_backfilled_name_does_not_override_target_period_version(self):
        self._save(_document(), out="dec")
        self._update_basis(
            "2027-02",
            [
                {
                    "departmentId": "dept-prod",
                    "expenseNature": "PRODUCTION",
                    "expenseAccountCode": "5001",
                    "departmentName": "二月已排定名称",
                }
            ],
        )
        document = {
            "schemaVersion": "efs/payroll-batch/v1",
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2027-02",
            "effectivePeriod": "2027-01",
            "allocations": self._rows(name="仅一月生效名称"),
        }
        first = self._accrue(
            document, out="feb", state=self.state, save_basis=True
        )
        self.assertEqual(
            self._detail(first)["departmentName"], "二月已排定名称"
        )
        self.assertIn(
            ("2027-01", "仅一月生效名称", "5001"), self._versions()
        )
        self.assertIn(
            ("2027-02", "二月已排定名称", "5001"), self._versions()
        )
        self.assertEqual(
            self._applied("2027-02")["departmentName"], "二月已排定名称"
        )
        january = self._accrue(
            {
                "schemaVersion": "efs/payroll-batch/v1",
                "companyId": COMPANY,
                "ledgerId": LEDGER,
                "currency": CURRENCY,
                "periodId": "2027-01",
                "allocations": self._rows(),
            },
            out="jan",
            state=self.state,
        )
        self.assertEqual(
            self._detail(january)["departmentName"], "仅一月生效名称"
        )
        february = self._accrue(
            {
                "schemaVersion": "efs/payroll-batch/v1",
                "companyId": COMPANY,
                "ledgerId": LEDGER,
                "currency": CURRENCY,
                "periodId": "2027-02",
                "allocations": self._rows(),
            },
            out="feb-again",
            state=self.state,
        )
        self.assertEqual(
            self._detail(february)["departmentName"], "二月已排定名称"
        )
        self.assertEqual(first["basisDigest"], february["basisDigest"])


class R7RegressionTests(_BatchCase):
    """Regressions for the R6 verification findings."""

    def _versions(self, department="dept-prod", nature="PRODUCTION"):
        return [
            (
                item["effectivePeriod"],
                item.get("departmentName"),
                item["expenseAccountCode"],
            )
            for item in self._basis()["attributionRevisions"]
            if item["departmentId"] == department
            and item["expenseNature"] == nature
        ]

    def _detail(self, result):
        return next(
            detail
            for detail in result["details"]
            if detail["detailId"] == "payroll:gross:dept-prod:PRODUCTION"
        )

    def _applied(self, period):
        record = _load(self._period_path(period))
        return next(
            item
            for item in record["appliedAllocations"]
            if item["departmentId"] == "dept-prod"
            and item["expenseNature"] == "PRODUCTION"
        )

    def _update_basis(self, effective, attributions):
        batch.run_basis(
            _args(
                action="update",
                state=self.state,
                input=self._input(
                    {
                        "schemaVersion": "efs/payroll-batch/v1",
                        "companyId": COMPANY,
                        "ledgerId": LEDGER,
                        "currency": CURRENCY,
                        "effectivePeriod": effective,
                        "attributions": attributions,
                    }
                ),
            )
        )

    def _rows(self, *, name=..., account=...):
        rows = [dict(row) for row in DEFAULT_ROWS]
        if name is ...:
            rows[0].pop("departmentName")
        elif name is not None:
            rows[0]["departmentName"] = name
        if account is ...:
            rows[0].pop("expenseAccountCode")
        elif account is not None:
            rows[0]["expenseAccountCode"] = account
        return rows

    def test_unmerged_explicit_attribution_is_rejected_not_ignored(self):
        self._save(_document(), out="dec")
        basis_before = self._bytes(self._basis_path())
        accounts = [{"code": code} for code in ACCOUNTS + ("5099",)]
        document = {
            "schemaVersion": "efs/payroll-batch/v1",
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2027-02",
            "effectivePeriod": "2027-02",
            "accounts": accounts,
            "attributions": [
                {
                    "departmentId": "dept-prod",
                    "expenseNature": "PRODUCTION",
                    "expenseAccountCode": "5099",
                }
            ],
            "allocations": self._rows(),
        }
        with self.assertRaises(EfsError) as caught:
            self._accrue(document, out="feb", state=self.state)
        self.assertEqual(caught.exception.code, batch.E_BASIS_CONFLICT)
        self.assertEqual(self._bytes(self._basis_path()), basis_before)
        self.assertFalse(os.path.isfile(self._period_path("2027-02")))
        reuse = {
            "schemaVersion": "efs/payroll-batch/v1",
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2027-02",
            "effectivePeriod": "2027-02",
            "accounts": accounts,
            "attributions": document["attributions"],
            "reusePreviousStandard": {
                "declaration": "本月沿用上月标准且无变化",
                "previousPeriodId": PERIOD,
            },
        }
        with self.assertRaises(EfsError) as caught:
            self._accrue(reuse, out="feb-reuse", state=self.state)
        self.assertEqual(caught.exception.code, batch.E_BASIS_CONFLICT)
        self.assertFalse(os.path.isfile(self._period_path("2027-02")))
        equal = dict(document)
        equal["attributions"] = [
            {
                "departmentId": "dept-prod",
                "expenseNature": "PRODUCTION",
                "expenseAccountCode": "5001",
                "departmentName": "生产部",
            }
        ]
        allowed = self._accrue(equal, out="feb-equal", state=self.state)
        self.assertEqual(
            self._detail(allowed)["expenseAccountCode"], "5001"
        )
        invalid = dict(document)
        invalid["periodId"] = "2027-03"
        invalid["effectivePeriod"] = "2027-03"
        invalid["attributions"] = [
            {
                "departmentId": "dept-prod",
                "expenseNature": "PRODUCTION",
                "expenseAccountCode": "5998",
            }
        ]
        with self.assertRaises(EfsError) as caught:
            self._accrue(invalid, out="feb-invalid", state=self.state)
        self.assertEqual(caught.exception.code, batch.E_BASIS_CONFLICT)
        self.assertFalse(os.path.isfile(self._period_path("2027-03")))

    def test_unnamed_target_version_does_not_borrow_earlier_name(self):
        self._save(_document(self._rows(account="5001")), out="dec")
        self._update_basis(
            "2027-02",
            [
                {
                    "departmentId": "dept-prod",
                    "expenseNature": "PRODUCTION",
                    "expenseAccountCode": "5099",
                }
            ],
        )
        accounts = [{"code": code} for code in ACCOUNTS + ("5099",)]
        backfill = {
            "schemaVersion": "efs/payroll-batch/v1",
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2027-02",
            "effectivePeriod": "2027-01",
            "accounts": accounts,
            "allocations": self._rows(name="仅一月生效的名称"),
        }
        first = self._accrue(
            backfill, out="feb", state=self.state, save_basis=True
        )
        self.assertNotIn("departmentName", self._detail(first))
        self.assertNotIn("departmentName", self._applied("2027-02"))
        self.assertEqual(
            self._versions(),
            [
                (PERIOD, None, "5001"),
                ("2027-01", "仅一月生效的名称", "5001"),
                ("2027-02", None, "5099"),
            ],
        )
        january = self._accrue(
            {
                "schemaVersion": "efs/payroll-batch/v1",
                "companyId": COMPANY,
                "ledgerId": LEDGER,
                "currency": CURRENCY,
                "periodId": "2027-01",
                "accounts": accounts,
                "allocations": self._rows(),
            },
            out="jan",
            state=self.state,
        )
        self.assertEqual(
            self._detail(january)["departmentName"], "仅一月生效的名称"
        )
        plain = {
            "schemaVersion": "efs/payroll-batch/v1",
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2027-02",
            "accounts": accounts,
            "allocations": self._rows(),
        }
        replay = self._accrue(plain, out="feb-plain", state=self.state)
        self.assertNotIn("departmentName", self._detail(replay))
        self.assertEqual(first["basisDigest"], replay["basisDigest"])
        basis_before = self._bytes(self._basis_path())
        trial = dict(plain, allocations=self._rows(name="未保存的临时名称"))
        unsaved = self._accrue(trial, out="feb-trial", state=self.state)
        self.assertNotIn("departmentName", self._detail(unsaved))
        self.assertEqual(self._bytes(self._basis_path()), basis_before)

    def test_case_differing_ledger_ids_coexist(self):
        lower = _document()
        lower["ledgerId"] = "ledger-r06"
        self._accrue(lower, out="lower", state=self.state, save_basis=True)
        upper = _document()
        upper["ledgerId"] = "LEDGER-R06"
        result = self._accrue(
            upper, out="upper", state=self.state, save_basis=True
        )
        self.assertEqual(result["ledgerId"], "LEDGER-R06")
        upper_segment = batch._state_component("LEDGER-R06")
        self.assertTrue(upper_segment.startswith("~"))
        self.assertEqual(
            batch._state_component_value(upper_segment), "LEDGER-R06"
        )
        self.assertEqual(batch._state_component("ledger-r06"), "ledger-r06")
        lower_basis = os.path.join(
            self.state, COMPANY, "ledger-r06", batch.STATE_DIRNAME, batch.BASIS_NAME
        )
        upper_basis = os.path.join(
            self.state,
            COMPANY,
            upper_segment,
            batch.STATE_DIRNAME,
            batch.BASIS_NAME,
        )
        self.assertTrue(os.path.isfile(lower_basis))
        self.assertTrue(os.path.isfile(upper_basis))
        self.assertFalse(os.path.samefile(lower_basis, upper_basis))
        self.assertEqual(_load(lower_basis)["ledgerId"], "ledger-r06")
        self.assertEqual(_load(upper_basis)["ledgerId"], "LEDGER-R06")
        self.assertTrue(
            os.path.isfile(
                os.path.join(
                    self.state,
                    COMPANY,
                    upper_segment,
                    batch.STATE_DIRNAME,
                    batch.PERIODS_DIRNAME,
                    PERIOD + ".json",
                )
            )
        )
        with self.assertRaises(EfsError) as caught:
            batch._discover_identity(self.state)
        self.assertEqual(caught.exception.code, batch.E_BATCH_IDENTITY)


class R8RegressionTests(_BatchCase):
    """Regressions for the R7 verification findings."""

    def test_two_encoded_ledger_ids_coexist(self):
        for ledger_id in ("AAJ", "AAd"):
            document = _document()
            document["ledgerId"] = ledger_id
            result = self._accrue(
                document, out="acct-" + ledger_id, state=self.state, save_basis=True
            )
            self.assertEqual(result["ledgerId"], ledger_id)
        segments = [batch._state_component(item) for item in ("AAJ", "AAd")]
        for segment, ledger_id in zip(segments, ("AAJ", "AAd")):
            self.assertTrue(segment.startswith("~"))
            self.assertEqual(segment, segment.lower())
            self.assertEqual(batch._state_component_value(segment), ledger_id)
        self.assertNotEqual(segments[0], segments[1])
        bases = [
            os.path.join(directory, name)
            for directory, _dirs, files in os.walk(self.state)
            for name in files
            if name == "basis.json"
        ]
        self.assertEqual(len(bases), 2)
        self.assertFalse(os.path.samefile(bases[0], bases[1]))
        self.assertEqual(
            sorted(_load(path)["ledgerId"] for path in bases),
            ["AAJ", "AAd"],
        )

    def test_dot_identifiers_are_encoded(self):
        for raw in (".", "..", ".hidden"):
            segment = batch._state_component(raw)
            self.assertTrue(segment.startswith("~"))
            self.assertNotIn(segment, (".", ".."))
            self.assertEqual(batch._state_component_value(segment), raw)
        store = batch.StateStore(self.state, ".", "..")
        relative = os.path.relpath(store.directory, store.root)
        self.assertFalse(relative.startswith(".." + os.sep))
        self.assertFalse(
            any(part in (".", "..") for part in relative.split(os.sep))
        )

    def test_case_alias_of_installation_is_rejected(self):
        install = os.path.realpath(ROOT)
        alias = os.path.join(
            os.path.dirname(install), os.path.basename(install).upper()
        )
        if not (os.path.exists(alias) and os.path.samefile(alias, install)):
            self.skipTest("case-sensitive filesystem has no install alias")
        with self.assertRaises(EfsError) as caught:
            batch.resolve_state_root(alias)
        self.assertEqual(caught.exception.code, batch.E_BATCH_LAYOUT)

    def test_consistent_but_unmapped_attribution_is_rejected(self):
        self._save(_document(), out="dec")
        basis_before = self._bytes(self._basis_path())
        rows = [dict(row) for row in DEFAULT_ROWS[1:]]
        accounts = [{"code": code} for code in ACCOUNTS if code != "5001"]
        document = _document(rows, period="2027-01", accounts=accounts)
        document["attributions"] = [
            {
                "departmentId": "dept-prod",
                "expenseNature": "PRODUCTION",
                "expenseAccountCode": "5001",
                "effectivePeriod": "2027-01",
            }
        ]
        with self.assertRaises(EfsError) as caught:
            self._accrue(document, out="jan", state=self.state)
        self.assertEqual(caught.exception.code, batch.E_ACCOUNT_UNMAPPED)
        self.assertEqual(
            caught.exception.path, "/attributions/0/expenseAccountCode"
        )
        self.assertEqual(self._bytes(self._basis_path()), basis_before)
        self.assertFalse(os.path.isfile(self._period_path("2027-01")))
        valid = _document(rows, period="2027-01")
        valid["attributions"] = document["attributions"]
        allowed = self._accrue(valid, out="jan-valid", state=self.state)
        self.assertEqual(allowed["status"], "computed")
        self.assertTrue(os.path.isfile(self._period_path("2027-01")))


class R9RegressionTests(_BatchCase):
    """Regressions for the R8 verification findings."""

    def _module_dir(self, ledger=LEDGER):
        return os.path.join(
            self.state, COMPANY, ledger, batch.STATE_DIRNAME
        )

    def test_periods_symlink_into_installation_is_rejected(self):
        module = self._module_dir()
        os.makedirs(module)
        os.symlink(ROOT, os.path.join(module, batch.PERIODS_DIRNAME))
        with self.assertRaises(EfsError) as caught:
            self._accrue(
                _document(), out="dec", state=self.state, save_basis=True
            )
        self.assertEqual(caught.exception.code, batch.E_BATCH_LAYOUT)
        self.assertEqual(caught.exception.path, "/state")
        self.assertFalse(os.path.exists(os.path.join(ROOT, PERIOD + ".json")))

    def test_periods_symlink_to_another_ledger_is_rejected(self):
        self._save(_document(), out="dec")
        first_period = self._bytes(self._period_path(PERIOD))
        other = "other-ledger"
        other_module = self._module_dir(other)
        os.makedirs(other_module)
        os.symlink(
            self._module_dir(LEDGER) + os.sep + batch.PERIODS_DIRNAME,
            os.path.join(other_module, batch.PERIODS_DIRNAME),
        )
        document = _document()
        document["ledgerId"] = other
        with self.assertRaises(EfsError) as caught:
            self._accrue(
                document, out="other", state=self.state, save_basis=True
            )
        self.assertEqual(caught.exception.code, batch.E_BATCH_LAYOUT)
        self.assertEqual(
            self._bytes(self._period_path(PERIOD)), first_period
        )

    def test_month_file_symlink_is_rejected(self):
        self._save(_document(), out="dec")
        target = os.path.join(self.root, "external-period.json")
        period_path = self._period_path(PERIOD)
        os.replace(period_path, target)
        os.symlink(target, period_path)
        before = self._bytes(target)
        with self.assertRaises(EfsError) as caught:
            self._accrue(
                _document(), out="dec-again", state=self.state, save_basis=True
            )
        self.assertEqual(caught.exception.code, batch.E_BATCH_LAYOUT)
        self.assertEqual(self._bytes(target), before)

    def test_existing_period_identity_is_checked_before_overwrite(self):
        self._save(_document(), out="dec")
        foreign = os.path.join(self._module_dir(), batch.PERIODS_DIRNAME)
        path = os.path.join(foreign, "2027-01.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "companyId": COMPANY,
                    "ledgerId": "another-ledger",
                    "currency": CURRENCY,
                    "periodId": "2027-01",
                },
                handle,
            )
        with self.assertRaises(EfsError) as caught:
            self._accrue(
                _document(period="2027-01"),
                out="jan",
                state=self.state,
                save_basis=True,
            )
        self.assertEqual(caught.exception.code, batch.E_BATCH_IDENTITY)
        self.assertEqual(caught.exception.path, "/periods/2027-01")

    def test_basis_update_validates_explicit_attribution_accounts(self):
        self._save(_document(), out="dec")
        basis_before = self._bytes(self._basis_path())
        update = {
            "schemaVersion": "efs/payroll-batch/v1",
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "effectivePeriod": "2027-02",
            "accounts": [{"code": code} for code in ACCOUNTS],
            "attributions": [
                {
                    "departmentId": "dept-prod",
                    "expenseNature": "PRODUCTION",
                    "expenseAccountCode": "5998",
                }
            ],
        }
        with self.assertRaises(EfsError) as caught:
            batch.run_basis(
                _args(
                    action="update",
                    state=self.state,
                    input=self._input(update),
                )
            )
        self.assertEqual(caught.exception.code, batch.E_ACCOUNT_UNMAPPED)
        self.assertEqual(
            caught.exception.path, "/attributions/0/expenseAccountCode"
        )
        self.assertEqual(self._bytes(self._basis_path()), basis_before)
        update["accounts"] = [
            {"code": code} for code in ACCOUNTS + ("5998",)
        ]
        batch.run_basis(
            _args(
                action="update",
                state=self.state,
                input=self._input(update),
            )
        )
        self.assertIn(
            ("2027-02", "生产部", "5998"),
            [
                (
                    item["effectivePeriod"],
                    item.get("departmentName"),
                    item["expenseAccountCode"],
                )
                for item in self._basis()["attributionRevisions"]
                if item["departmentId"] == "dept-prod"
                and item["expenseNature"] == "PRODUCTION"
            ],
        )
        rows = [dict(row) for row in DEFAULT_ROWS]
        rows[0].pop("expenseAccountCode")
        followup = _document(rows, period="2027-02")
        followup.pop("accounts")
        result = self._accrue(followup, out="feb", state=self.state)
        self.assertIn(
            "5998",
            [
                entry["accountCode"]
                for entry in result["candidateVouchers"][0]["entries"]
                if entry["side"] == "debit"
            ],
        )


class R10RegressionTests(_BatchCase):
    """Regressions for the R9 verification findings."""

    def _versions(self):
        return [
            (
                item["effectivePeriod"],
                item.get("departmentName"),
                item["expenseAccountCode"],
            )
            for item in self._basis()["attributionRevisions"]
            if item["departmentId"] == "dept-prod"
            and item["expenseNature"] == "PRODUCTION"
        ]

    def test_cli_reuse_replay_without_currency_is_idempotent(self):
        self._save(_document(), out="dec")
        args = {
            "period": "2027-01",
            "state": self.state,
            "reuse_previous_standard": True,
            "reuse_declaration": "本月沿用上月标准且无变化",
        }
        first = self._accrue(None, out="jan", **args)
        self.assertEqual(first["status"], "computed")
        period = self._period_path("2027-01")
        before = self._bytes(period)
        mtime = os.stat(period).st_mtime_ns
        second = self._accrue(None, out="jan-again", **args)
        self.assertEqual(second["status"], "computed")
        self.assertEqual(self._bytes(period), before)
        self.assertEqual(os.stat(period).st_mtime_ns, mtime)
        with_currency = self._accrue(
            None, out="jan-currency", currency="CNY", **args
        )
        self.assertEqual(with_currency["status"], "computed")
        self.assertEqual(self._bytes(period), before)
        self.assertEqual(os.stat(period).st_mtime_ns, mtime)

    def test_rejected_period_does_not_commit_basis(self):
        module = os.path.join(
            self.state, COMPANY, LEDGER, batch.STATE_DIRNAME
        )
        periods = os.path.join(module, batch.PERIODS_DIRNAME)
        os.makedirs(periods)
        os.symlink(
            os.path.join(periods, "missing-target.json"),
            os.path.join(periods, PERIOD + ".json"),
        )
        with self.assertRaises(EfsError) as caught:
            self._accrue(
                _document(), out="dec", state=self.state, save_basis=True
            )
        self.assertEqual(caught.exception.code, batch.E_BATCH_LAYOUT)
        self.assertFalse(os.path.isfile(self._basis_path()))
        self.assertFalse(
            os.path.isfile(
                os.path.join(self._out("dec"), "payroll-batch-result.json")
            )
        )

    def test_rejected_existing_period_does_not_commit_basis(self):
        self._save(_document(), out="dec")
        basis_before = self._bytes(self._basis_path())
        foreign = os.path.join(
            self.state,
            COMPANY,
            LEDGER,
            batch.STATE_DIRNAME,
            batch.PERIODS_DIRNAME,
            "2027-02.json",
        )
        with open(foreign, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "companyId": COMPANY,
                    "ledgerId": "another-ledger",
                    "currency": CURRENCY,
                    "periodId": "2027-02",
                },
                handle,
            )
        foreign_before = self._bytes(foreign)
        changed = _document(
            period="2027-02", policy={"scale": 3, "rounding": "HALF_EVEN"}
        )
        changed["effectivePeriod"] = "2027-02"
        with self.assertRaises(EfsError) as caught:
            self._accrue(
                changed, out="feb", state=self.state, save_basis=True
            )
        self.assertEqual(caught.exception.code, batch.E_BATCH_IDENTITY)
        self.assertEqual(caught.exception.path, "/periods/2027-02")
        self.assertEqual(self._bytes(self._basis_path()), basis_before)
        self.assertEqual(self._bytes(foreign), foreign_before)

    def test_future_attribution_requires_valid_accounts(self):
        self._save(_document(), out="dec")
        basis_before = self._bytes(self._basis_path())
        update = {
            "schemaVersion": "efs/payroll-batch/v1",
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "effectivePeriod": "2027-02",
            "accounts": [{"code": code} for code in ACCOUNTS],
            "attributions": [
                {
                    "departmentId": "dept-prod",
                    "expenseNature": "PRODUCTION",
                    "expenseAccountCode": "5998",
                    "effectivePeriod": "2027-03",
                }
            ],
        }
        with self.assertRaises(EfsError) as caught:
            batch.run_basis(
                _args(
                    action="update",
                    state=self.state,
                    input=self._input(update),
                )
            )
        self.assertEqual(caught.exception.code, batch.E_ACCOUNT_UNMAPPED)
        self.assertEqual(
            caught.exception.path, "/attributions/0/expenseAccountCode"
        )
        self.assertEqual(self._bytes(self._basis_path()), basis_before)
        update["accounts"] = [
            {"code": code} for code in ACCOUNTS + ("5998",)
        ]
        batch.run_basis(
            _args(
                action="update",
                state=self.state,
                input=self._input(update),
            )
        )
        self.assertIn(("2027-03", "生产部", "5998"), self._versions())
        rows = [dict(row) for row in DEFAULT_ROWS]
        rows[0].pop("expenseAccountCode")
        followup = _document(rows, period="2027-03")
        followup.pop("accounts")
        result = self._accrue(followup, out="mar", state=self.state)
        self.assertIn(
            "5998",
            [
                entry["accountCode"]
                for entry in result["candidateVouchers"][0]["entries"]
                if entry["side"] == "debit"
            ],
        )

    def test_reuse_source_embedded_period_is_checked(self):
        self._save(_document(), out="dec")
        period = self._period_path(PERIOD)
        data = _load(period)
        data["periodId"] = "2026-11"
        with open(period, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False)
        with self.assertRaises(EfsError) as caught:
            batch.run_accrue(
                _args(
                    period="2027-01",
                    out=self._out("jan"),
                    state=self.state,
                    reuse_previous_standard=True,
                    reuse_declaration="本月沿用上月标准且无变化",
                )
            )
        self.assertEqual(caught.exception.code, batch.E_BATCH_IDENTITY)
        self.assertEqual(caught.exception.path, "/periods/2026-12")

    def test_reuse_source_embedded_currency_is_checked(self):
        self._save(_document(), out="dec")
        period = self._period_path(PERIOD)
        data = _load(period)
        data["currency"] = "USD"
        with open(period, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False)
        with self.assertRaises(EfsError) as caught:
            batch.run_accrue(
                _args(
                    period="2027-01",
                    out=self._out("jan"),
                    state=self.state,
                    reuse_previous_standard=True,
                    reuse_declaration="本月沿用上月标准且无变化",
                )
            )
        self.assertEqual(caught.exception.code, batch.E_BATCH_IDENTITY)
        self.assertEqual(caught.exception.path, "/periods/2026-12")

    def test_discovery_rejects_symlinked_basis(self):
        self._save(_document(), out="dec")
        external = os.path.join(self.root, "external-not-json.txt")
        with open(external, "w", encoding="utf-8") as handle:
            handle.write("not json\n")
        alias = os.path.join(
            self.state, COMPANY, "discovery-alias", batch.STATE_DIRNAME
        )
        os.makedirs(alias)
        os.symlink(
            external, os.path.join(alias, batch.BASIS_NAME)
        )
        with self.assertRaises(EfsError) as caught:
            batch.run_basis(
                _args(action="show", state=self.state)
            )
        self.assertEqual(caught.exception.code, batch.E_BATCH_LAYOUT)
        self.assertEqual(caught.exception.path, "/state")
        self.assertEqual(
            open(external, encoding="utf-8").read(), "not json\n"
        )
        batch.run_basis(
            _args(
                action="show",
                state=self.state,
                company=COMPANY,
                ledger=LEDGER,
            )
        )


class R11RegressionTests(_BatchCase):
    """Regressions for the R10 verification findings."""

    def test_period_target_directory_is_rejected_without_rewriting_basis(self):
        self._save(_document(), out="dec")
        basis_path = self._basis_path()
        basis_before = self._bytes(basis_path)
        info_before = os.stat(basis_path)
        target = os.path.join(
            self.state,
            COMPANY,
            LEDGER,
            batch.STATE_DIRNAME,
            batch.PERIODS_DIRNAME,
            "2027-02.json",
        )
        os.makedirs(target)
        changed = _document(
            period="2027-02", policy={"scale": 3, "rounding": "HALF_EVEN"}
        )
        changed["effectivePeriod"] = "2027-02"
        with self.assertRaises(EfsError) as caught:
            self._accrue(
                changed, out="feb", state=self.state, save_basis=True
            )
        self.assertEqual(caught.exception.code, batch.E_BATCH_LAYOUT)
        self.assertEqual(caught.exception.path, "/periods/2027-02")
        self.assertEqual(self._bytes(basis_path), basis_before)
        info_after = os.stat(basis_path)
        self.assertEqual(info_after.st_ino, info_before.st_ino)
        self.assertEqual(info_after.st_mtime_ns, info_before.st_mtime_ns)
        self.assertFalse(
            os.path.isfile(
                os.path.join(self._out("feb"), "payroll-batch-result.json")
            )
        )
        with self.assertRaises(EfsError) as caught:
            batch.run_basis(
                _args(
                    action="show",
                    state=self.state,
                    company=COMPANY,
                    ledger=LEDGER,
                )
            )
        self.assertEqual(caught.exception.code, batch.E_BATCH_LAYOUT)
        self.assertEqual(caught.exception.path, "/periods/2027-02")

    def test_reused_source_missing_required_amount_is_rejected(self):
        self._save(_document(), out="dec")
        period = self._period_path(PERIOD)
        data = _load(period)
        data["appliedAllocations"][0]["amounts"].pop("employer-hf")
        with open(period, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False)
        with self.assertRaises(EfsError) as caught:
            batch.run_accrue(
                _args(
                    period="2027-01",
                    out=self._out("jan"),
                    state=self.state,
                    reuse_previous_standard=True,
                    reuse_declaration="本月沿用上月标准且无变化",
                )
            )
        self.assertEqual(caught.exception.code, batch.E_BATCH_STATE)
        self.assertEqual(
            caught.exception.path,
            "/periods/2026-12/appliedAllocations/0/amounts/employer-hf",
        )
        self.assertFalse(os.path.isfile(self._period_path("2027-01")))
        self.assertFalse(
            os.path.isfile(
                os.path.join(self._out("jan"), "payroll-batch-result.json")
            )
        )

    def test_basis_update_rejects_invalid_payable_mapping(self):
        self._save(_document(), out="dec")
        basis_before = self._bytes(self._basis_path())
        update = {
            "schemaVersion": "efs/payroll-batch/v1",
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "effectivePeriod": "2027-02",
            "accounts": [{"code": code} for code in ACCOUNTS],
            "accountMapping": {"wagePayableCode": "2299"},
        }
        with self.assertRaises(EfsError) as caught:
            batch.run_basis(
                _args(
                    action="update",
                    state=self.state,
                    input=self._input(update),
                )
            )
        self.assertEqual(caught.exception.code, batch.E_ACCOUNT_UNMAPPED)
        self.assertEqual(
            caught.exception.path, "/accountMapping/wagePayableCode"
        )
        self.assertEqual(self._bytes(self._basis_path()), basis_before)
        update["accounts"] = [
            {"code": code} for code in ACCOUNTS + ("2299",)
        ]
        batch.run_basis(
            _args(
                action="update",
                state=self.state,
                input=self._input(update),
            )
        )

    def test_basis_init_rejects_invalid_row_expense_account(self):
        document = _document()
        document["accounts"] = [
            {"code": code} for code in ACCOUNTS if code != "5998"
        ]
        document["allocations"][0]["expenseAccountCode"] = "5998"
        with self.assertRaises(EfsError) as caught:
            batch.run_basis(
                _args(
                    action="init",
                    state=self.state,
                    input=self._input(document),
                )
            )
        self.assertEqual(caught.exception.code, batch.E_ACCOUNT_UNMAPPED)
        self.assertEqual(
            caught.exception.path, "/allocations/0/expenseAccountCode"
        )
        self.assertFalse(os.path.isfile(self._basis_path()))

    def test_discovery_does_not_enumerate_symlinked_company_directory(self):
        from unittest import mock

        self._save(_document(), out="dec")
        external = os.path.join(self.root, "external-company")
        os.makedirs(os.path.join(external, "fake-ledger", "payroll-accrual"))
        os.symlink(
            external, os.path.join(self.state, "company-alias")
        )
        real_listdir = os.listdir
        seen = []

        def counting_listdir(path):
            seen.append(os.path.realpath(path))
            return real_listdir(path)

        with mock.patch("os.listdir", side_effect=counting_listdir):
            with self.assertRaises(EfsError) as caught:
                batch.run_basis(
                    _args(action="show", state=self.state)
                )
        self.assertEqual(caught.exception.code, batch.E_BATCH_LAYOUT)
        self.assertEqual(caught.exception.path, "/state")
        self.assertFalse(
            any(path == os.path.realpath(external) for path in seen)
        )
        batch.run_basis(
            _args(
                action="show",
                state=self.state,
                company=COMPANY,
                ledger=LEDGER,
            )
        )


class R12RegressionTests(_BatchCase):
    """Regressions for the R11 verification findings."""

    def _periods(self):
        return os.path.join(
            self.state,
            COMPANY,
            LEDGER,
            batch.STATE_DIRNAME,
            batch.PERIODS_DIRNAME,
        )

    @unittest.skipIf(os.geteuid() == 0, "root bypasses directory permissions")
    def test_period_write_io_failure_is_controlled(self):
        self._save(_document(), out="dec")
        basis = self._basis_path()
        before = self._bytes(basis)
        info_before = os.stat(basis)
        periods = self._periods()
        mode = os.stat(periods).st_mode
        os.chmod(periods, 0o555)
        try:
            changed = _document(
                period="2027-01",
                policy={"scale": 3, "rounding": "HALF_EVEN"},
            )
            changed["effectivePeriod"] = "2027-01"
            with self.assertRaises(EfsError) as caught:
                self._accrue(
                    changed, out="jan", state=self.state, save_basis=True
                )
        finally:
            os.chmod(periods, mode)
        self.assertEqual(caught.exception.code, batch.E_STATE_IO)
        self.assertEqual(caught.exception.path, "/state")
        self.assertEqual(self._bytes(basis), before)
        info_after = os.stat(basis)
        self.assertEqual(info_after.st_ino, info_before.st_ino)
        self.assertEqual(info_after.st_mtime_ns, info_before.st_mtime_ns)
        self.assertFalse(
            os.path.isfile(self._period_path("2027-01"))
        )
        self.assertFalse(
            os.path.isfile(
                os.path.join(self._out("jan"), "payroll-batch-result.json")
            )
        )

    @unittest.skipIf(os.geteuid() == 0, "root bypasses file permissions")
    def test_basis_write_io_failure_restores_period(self):
        self._save(_document(), out="dec")
        self._accrue(_document(period="2027-01"), out="jan-first", state=self.state)
        period = self._period_path("2027-01")
        period_before = self._bytes(period)
        period_info = os.stat(period)
        basis = self._basis_path()
        basis_before = self._bytes(basis)
        basis_info = os.stat(basis)
        os.chmod(basis, 0o444)
        try:
            changed = _document(
                period="2027-01",
                policy={"scale": 3, "rounding": "HALF_EVEN"},
            )
            changed["effectivePeriod"] = "2027-01"
            with self.assertRaises(EfsError) as caught:
                self._accrue(
                    changed, out="jan-second", state=self.state, save_basis=True
                )
        finally:
            os.chmod(basis, 0o644)
        self.assertEqual(caught.exception.code, batch.E_STATE_IO)
        self.assertEqual(self._bytes(period), period_before)
        period_after = os.stat(period)
        self.assertEqual(period_after.st_ino, period_info.st_ino)
        self.assertEqual(period_after.st_mtime_ns, period_info.st_mtime_ns)
        self.assertEqual(self._bytes(basis), basis_before)
        basis_after = os.stat(basis)
        self.assertEqual(basis_after.st_ino, basis_info.st_ino)
        self.assertEqual(basis_after.st_mtime_ns, basis_info.st_mtime_ns)

    def test_reused_source_applicability_must_be_boolean(self):
        self._save(_document(), out="dec")
        period = self._period_path(PERIOD)
        data = _load(period)
        data["applicability"]["housingFund"] = None
        with open(period, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False)
        with self.assertRaises(EfsError) as caught:
            batch.run_accrue(
                _args(
                    period="2027-01",
                    out=self._out("jan"),
                    state=self.state,
                    reuse_previous_standard=True,
                    reuse_declaration="本月沿用上月标准且无变化",
                )
            )
        self.assertEqual(caught.exception.code, batch.E_BATCH_STATE)
        self.assertEqual(
            caught.exception.path,
            "/periods/2026-12/applicability/housingFund",
        )
        self.assertFalse(os.path.isfile(self._period_path("2027-01")))

    def test_reused_source_not_applicable_nonzero_is_rejected(self):
        self._save(_document(), out="dec")
        period = self._period_path(PERIOD)
        data = _load(period)
        data["applicability"]["housingFund"] = False
        with open(period, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False)
        with self.assertRaises(EfsError) as caught:
            batch.run_accrue(
                _args(
                    period="2027-01",
                    out=self._out("jan"),
                    state=self.state,
                    reuse_previous_standard=True,
                    reuse_declaration="本月沿用上月标准且无变化",
                )
            )
        self.assertEqual(caught.exception.code, batch.E_BATCH_STATE)
        self.assertEqual(
            caught.exception.path,
            "/periods/2026-12/appliedAllocations/0/amounts/employer-hf",
        )
        self.assertFalse(os.path.isfile(self._period_path("2027-01")))

    def test_basis_update_validates_inherited_payable(self):
        self._save(_document(), out="dec")
        basis_before = self._bytes(self._basis_path())
        update = {
            "schemaVersion": "efs/payroll-batch/v1",
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "effectivePeriod": "2027-01",
            "accounts": [
                {"code": code}
                for code in ACCOUNTS
                if code != "2202"
            ]
            + [{"code": "2299"}],
            "accountMapping": {"wagePayableCode": "2299"},
        }
        with self.assertRaises(EfsError) as caught:
            batch.run_basis(
                _args(
                    action="update",
                    state=self.state,
                    input=self._input(update),
                )
            )
        self.assertEqual(caught.exception.code, batch.E_ACCOUNT_UNMAPPED)
        self.assertEqual(
            caught.exception.path,
            "/accountMapping/socialInsurancePayableCode",
        )
        self.assertEqual(self._bytes(self._basis_path()), basis_before)

    def test_basis_update_validates_inherited_expense_account(self):
        self._save(_document(), out="dec")
        basis_before = self._bytes(self._basis_path())
        document = _document()
        document["effectivePeriod"] = "2027-01"
        document["allocations"][0].pop("expenseAccountCode")
        document["allocations"][0]["departmentName"] = "新部门名称"
        document["accounts"] = [
            {"code": code} for code in ACCOUNTS if code != "5001"
        ]
        with self.assertRaises(EfsError) as caught:
            batch.run_basis(
                _args(
                    action="update",
                    state=self.state,
                    input=self._input(document),
                )
            )
        self.assertEqual(caught.exception.code, batch.E_ACCOUNT_UNMAPPED)
        self.assertEqual(
            caught.exception.path, "/allocations/0/expenseAccountCode"
        )
        self.assertEqual(self._bytes(self._basis_path()), basis_before)


class R13RegressionTests(_BatchCase):
    """Regressions for the R12b verification findings."""

    def test_existing_state_update_replaces_inode_atomically(self):
        self._save(_document(), out="dec")
        self._accrue(_document(period="2027-01"), out="jan", state=self.state)
        basis = self._basis_path()
        period = self._period_path("2027-01")
        basis_alias = os.path.join(self.root, "basis-alias.json")
        period_alias = os.path.join(self.root, "period-alias.json")
        os.link(basis, basis_alias)
        os.link(period, period_alias)
        basis_before = self._bytes(basis_alias)
        period_before = self._bytes(period_alias)
        december = self._bytes(self._period_path(PERIOD))
        changed = _document(
            period="2027-01", policy={"scale": 3, "rounding": "HALF_EVEN"}
        )
        changed["effectivePeriod"] = "2027-01"
        changed["allocations"][0]["grossWages"] = "90000.00"
        self._accrue(
            changed, out="jan-changed", state=self.state, save_basis=True
        )
        self.assertNotEqual(os.stat(basis).st_ino, os.stat(basis_alias).st_ino)
        self.assertEqual(self._bytes(basis_alias), basis_before)
        self.assertNotEqual(os.stat(period).st_ino, os.stat(period_alias).st_ino)
        self.assertEqual(self._bytes(period_alias), period_before)
        self.assertEqual(self._bytes(self._period_path(PERIOD)), december)

    @unittest.skipIf(os.geteuid() == 0, "root bypasses directory permissions")
    def test_module_directory_readonly_update_is_rejected(self):
        self._save(_document(), out="dec")
        self._accrue(_document(period="2027-01"), out="jan", state=self.state)
        module = os.path.join(
            self.state, COMPANY, LEDGER, batch.STATE_DIRNAME
        )
        basis = self._basis_path()
        period = self._period_path("2027-01")
        basis_before = (self._bytes(basis), os.stat(basis).st_ino,
                        os.stat(basis).st_mtime_ns)
        period_before = (self._bytes(period), os.stat(period).st_ino,
                         os.stat(period).st_mtime_ns)
        mode = os.stat(module).st_mode
        os.chmod(module, 0o555)
        try:
            changed = _document(
                period="2027-01",
                policy={"scale": 3, "rounding": "HALF_EVEN"},
            )
            changed["effectivePeriod"] = "2027-01"
            with self.assertRaises(EfsError) as caught:
                self._accrue(
                    changed, out="jan-ro", state=self.state, save_basis=True
                )
        finally:
            os.chmod(module, mode)
        self.assertEqual(caught.exception.code, batch.E_STATE_IO)
        self.assertEqual(
            (self._bytes(basis), os.stat(basis).st_ino,
             os.stat(basis).st_mtime_ns),
            basis_before,
        )
        self.assertEqual(
            (self._bytes(period), os.stat(period).st_ino,
             os.stat(period).st_mtime_ns),
            period_before,
        )

    def test_basis_effective_only_init(self):
        document = _document()
        document.pop("periodId")
        document["effectivePeriod"] = "2026-12"
        batch.run_basis(
            _args(
                action="init",
                state=self.state,
                input=self._input(document),
            )
        )
        self.assertTrue(os.path.isfile(self._basis_path()))

    def test_basis_effective_only_update(self):
        self._save(_document(), out="dec")
        document = _document()
        document.pop("periodId")
        document["effectivePeriod"] = "2027-01"
        document["allocations"][0].pop("expenseAccountCode")
        document["allocations"][0]["departmentName"] = "新部门名称"
        batch.run_basis(
            _args(
                action="update",
                state=self.state,
                input=self._input(document),
            )
        )
        self.assertTrue(os.path.isfile(self._basis_path()))

    def test_basis_uses_effective_period_for_inherited_accounts(self):
        self._save(_document(), out="dec")
        batch.run_basis(
            _args(
                action="update",
                state=self.state,
                input=self._input(
                    {
                        "schemaVersion": "efs/payroll-batch/v1",
                        "companyId": COMPANY,
                        "ledgerId": LEDGER,
                        "currency": CURRENCY,
                        "effectivePeriod": "2027-03",
                        "accounts": [
                            {"code": code} for code in ACCOUNTS + ("5099",)
                        ],
                        "attributions": [
                            {
                                "departmentId": "dept-prod",
                                "expenseNature": "PRODUCTION",
                                "expenseAccountCode": "5099",
                            }
                        ],
                    }
                ),
            )
        )
        basis_before = self._bytes(self._basis_path())
        document = _document()
        document["effectivePeriod"] = "2027-01"
        document["periodId"] = "2027-03"
        document["allocations"][0].pop("expenseAccountCode")
        document["allocations"][0]["departmentName"] = "新部门名称"
        document["accounts"] = [
            {"code": code} for code in ACCOUNTS if code != "5001"
        ] + [{"code": "5099"}]
        with self.assertRaises(EfsError) as caught:
            batch.run_basis(
                _args(
                    action="update",
                    state=self.state,
                    input=self._input(document),
                )
            )
        self.assertEqual(caught.exception.code, batch.E_ACCOUNT_UNMAPPED)
        self.assertEqual(
            caught.exception.path, "/allocations/0/expenseAccountCode"
        )
        self.assertEqual(self._bytes(self._basis_path()), basis_before)


class R14RegressionTests(_BatchCase):
    """Regressions for the R13 verification findings."""

    def test_accrue_save_rejects_unmapped_effective_version(self):
        self._save(_document(), out="dec")
        batch.run_basis(
            _args(
                action="update",
                state=self.state,
                input=self._input(
                    {
                        "schemaVersion": "efs/payroll-batch/v1",
                        "companyId": COMPANY,
                        "ledgerId": LEDGER,
                        "currency": CURRENCY,
                        "effectivePeriod": "2027-03",
                        "accounts": [
                            {"code": code} for code in ACCOUNTS + ("5099",)
                        ],
                        "attributions": [
                            {
                                "departmentId": "dept-prod",
                                "expenseNature": "PRODUCTION",
                                "expenseAccountCode": "5099",
                            }
                        ],
                    }
                ),
            )
        )
        basis_before = self._bytes(self._basis_path())
        document = _document()
        document["periodId"] = "2027-03"
        document["effectivePeriod"] = "2027-01"
        document["allocations"][0].pop("expenseAccountCode")
        document["allocations"][0]["departmentName"] = "新部门名称"
        document["accounts"] = [
            {"code": code} for code in ACCOUNTS if code != "5001"
        ] + [{"code": "5099"}]
        with self.assertRaises(EfsError) as caught:
            self._accrue(
                document, out="mar", state=self.state, save_basis=True
            )
        self.assertEqual(caught.exception.code, batch.E_ACCOUNT_UNMAPPED)
        self.assertEqual(
            caught.exception.path, "/allocations/0/expenseAccountCode"
        )
        self.assertEqual(self._bytes(self._basis_path()), basis_before)
        self.assertFalse(os.path.isfile(self._period_path("2027-03")))
        self.assertFalse(
            os.path.isfile(
                os.path.join(self._out("mar"), "payroll-batch-result.json")
            )
        )

    @unittest.skipIf(os.geteuid() == 0, "root bypasses file permissions")
    def test_atomic_replace_preserves_mode(self):
        self._save(_document(), out="dec")
        basis = self._basis_path()
        period = self._period_path(PERIOD)
        os.chmod(basis, 0o600)
        os.chmod(period, 0o600)
        changed = _document(period=PERIOD)
        changed["effectivePeriod"] = PERIOD
        changed["allocations"][0]["grossWages"] = "90000.00"
        changed["attributions"] = [
            {
                "departmentId": "dept-other",
                "expenseNature": "PRODUCTION",
                "expenseAccountCode": "5099",
                "effectivePeriod": PERIOD,
            }
        ]
        changed["accounts"] = [
            {"code": code} for code in ACCOUNTS + ("5099",)
        ]
        self._accrue(
            changed, out="dec-changed", state=self.state, save_basis=True
        )
        self.assertEqual(os.stat(basis).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(period).st_mode & 0o777, 0o600)

    @unittest.skipIf(os.geteuid() == 0, "root bypasses directory permissions")
    def test_unchanged_replay_succeeds_with_readonly_periods(self):
        self._save(_document(), out="dec")
        basis = self._basis_path()
        period = self._period_path(PERIOD)
        basis_before = (self._bytes(basis), os.stat(basis).st_ino,
                        os.stat(basis).st_mtime_ns)
        period_before = (self._bytes(period), os.stat(period).st_ino,
                         os.stat(period).st_mtime_ns)
        periods = os.path.join(
            self.state, COMPANY, LEDGER, batch.STATE_DIRNAME, batch.PERIODS_DIRNAME
        )
        mode = os.stat(periods).st_mode
        os.chmod(periods, 0o555)
        try:
            replay = self._accrue(
                _document(), out="dec-replay", state=self.state, save_basis=True
            )
        finally:
            os.chmod(periods, mode)
        self.assertEqual(replay["status"], "computed")
        self.assertEqual(
            (self._bytes(basis), os.stat(basis).st_ino,
             os.stat(basis).st_mtime_ns),
            basis_before,
        )
        self.assertEqual(
            (self._bytes(period), os.stat(period).st_ino,
             os.stat(period).st_mtime_ns),
            period_before,
        )
        self.assertFalse(
            any(
                name.endswith(".bak")
                or ".bak." in name
                for directory, _dirs, files in os.walk(self.state)
                for name in files
            )
        )

    @unittest.skipIf(os.geteuid() == 0, "root bypasses file permissions")
    def test_failed_basis_write_restores_only_replaced_period(self):
        from unittest import mock

        self._save(_document(), out="dec")
        self._accrue(_document(period="2027-01"), out="jan", state=self.state)
        basis = self._basis_path()
        period = self._period_path("2027-01")
        period_before = (self._bytes(period), os.stat(period).st_ino,
                         os.stat(period).st_mtime_ns)
        basis_before = self._bytes(basis)
        os.chmod(basis, 0o444)
        changed = _document(period="2027-01")
        changed["effectivePeriod"] = "2027-01"
        changed["allocations"][0]["grossWages"] = "90000.00"
        changed["attributions"] = [
            {
                "departmentId": "dept-other",
                "expenseNature": "PRODUCTION",
                "expenseAccountCode": "5099",
                "effectivePeriod": "2027-01",
            }
        ]
        changed["accounts"] = [
            {"code": code} for code in ACCOUNTS + ("5099",)
        ]
        original = batch._restore_backup
        restored = []

        def tracking(path, backup, existed):
            restored.append(path)
            return original(path, backup, existed)

        try:
            with mock.patch.object(
                batch, "_restore_backup", side_effect=tracking
            ):
                with self.assertRaises(EfsError) as caught:
                    self._accrue(
                        changed, out="jan-basis-fail", state=self.state,
                        save_basis=True,
                    )
        finally:
            os.chmod(basis, 0o644)
        self.assertEqual(caught.exception.code, batch.E_STATE_IO)
        self.assertEqual(len(restored), 1)
        self.assertEqual(
            os.path.realpath(restored[0]), os.path.realpath(period)
        )
        self.assertEqual(
            (self._bytes(period), os.stat(period).st_ino,
             os.stat(period).st_mtime_ns),
            period_before,
        )
        self.assertEqual(self._bytes(basis), basis_before)

    @unittest.skipIf(os.geteuid() == 0, "root bypasses file permissions")
    def test_failed_update_restores_only_changed_targets(self):
        from unittest import mock

        self._save(_document(), out="dec")
        basis = self._basis_path()
        period = self._period_path(PERIOD)
        basis_before = (self._bytes(basis), os.stat(basis).st_ino,
                        os.stat(basis).st_mtime_ns)
        period_before = (self._bytes(period), os.stat(period).st_ino,
                         os.stat(period).st_mtime_ns)
        os.chmod(basis, 0o444)
        future = _document(period=PERIOD)
        future["effectivePeriod"] = PERIOD
        future["attributions"] = [
            {
                "departmentId": "dept-other",
                "expenseNature": "PRODUCTION",
                "expenseAccountCode": "5099",
                "effectivePeriod": PERIOD,
            }
        ]
        future["accounts"] = [
            {"code": code} for code in ACCOUNTS + ("5099",)
        ]
        original = batch._restore_backup
        restored = []

        def tracking(path, backup, existed):
            restored.append(path)
            return original(path, backup, existed)

        try:
            with mock.patch.object(
                batch, "_restore_backup", side_effect=tracking
            ):
                with self.assertRaises(EfsError) as caught:
                    self._accrue(
                        future, out="dec-future", state=self.state,
                        save_basis=True,
                    )
        finally:
            os.chmod(basis, 0o644)
        self.assertEqual(caught.exception.code, batch.E_STATE_IO)
        # Neither file was replaced (the period was unchanged and the basis
        # write failed before replacing), so no restore must be attempted.
        self.assertEqual(restored, [])
        self.assertEqual(
            (self._bytes(basis), os.stat(basis).st_ino,
             os.stat(basis).st_mtime_ns),
            basis_before,
        )
        self.assertEqual(
            (self._bytes(period), os.stat(period).st_ino,
             os.stat(period).st_mtime_ns),
            period_before,
        )


class R15RegressionTests(_BatchCase):
    """Regressions for the R14b verification findings."""

    def test_atomic_write_temp_uses_target_mode_before_write(self):
        from unittest import mock

        for mode in (0o600, 0o640):
            path = os.path.join(self.root, "mode-%o.json" % mode)
            with open(path, "wb") as handle:
                handle.write(b"old")
            os.chmod(path, mode)
            seen = {}
            original = os.replace

            def spy(source, target):
                seen["mode"] = os.stat(source).st_mode & 0o777
                with open(source, "rb") as handle:
                    seen["content"] = handle.read()
                return original(source, target)

            with mock.patch.object(batch.os, "replace", side_effect=spy):
                batch._atomic_write(path, b"new", mode)
            self.assertEqual(seen["mode"], mode)
            self.assertEqual(seen["content"], b"new")
            self.assertEqual(os.stat(path).st_mode & 0o777, mode)
            self.assertEqual(self._bytes(path), b"new")

    def test_explicit_non_applicable_skips_historical_payable(self):
        self._save(_document(), out="dec")
        document = _document(period="2027-01")
        document["housingFundApplicable"] = False
        for row in document["allocations"]:
            row.pop("employerHousingFund", None)
            row.pop("personalHousingFund", None)
        document["accounts"] = [
            {"code": code} for code in ACCOUNTS if code != "2203"
        ]
        result = self._accrue(
            document, out="jan", state=self.state, save_basis=True
        )
        self.assertEqual(result["status"], "computed")
        self.assertTrue(os.path.isfile(self._period_path("2027-01")))
        versioned = _document(period="2027-01")
        versioned["housingFundApplicable"] = False
        for row in versioned["allocations"]:
            row.pop("employerHousingFund", None)
            row.pop("personalHousingFund", None)
        versioned["effectivePeriod"] = "2027-01"
        versioned["policy"] = {"scale": 3, "rounding": "HALF_EVEN"}
        versioned["allocations"][0]["departmentName"] = "新部门名称"
        versioned["accounts"] = [
            {"code": code} for code in ACCOUNTS if code != "2203"
        ]
        versioned_result = self._accrue(
            versioned, out="jan-versioned", state=self.state, save_basis=True
        )
        self.assertEqual(versioned_result["status"], "computed")
        self.assertEqual(
            len(self._basis()["policyRevisions"]), 2
        )

    def test_first_batch_bad_row_is_partial_blocked_with_save(self):
        document = _document()
        document["allocations"][0]["expenseAccountCode"] = "5999"
        result = self._accrue(
            document, out="first", state=self.state, save_basis=True
        )
        self.assertEqual(result["status"], "partial_blocked")
        self.assertEqual(result["blockedRows"][0]["sourceIndex"], 0)
        self.assertEqual(result["candidateVouchers"], [])
        self.assertEqual(len(result["details"]), 15)
        self.assertFalse(os.path.isfile(self._basis_path()))
        self.assertFalse(os.path.isfile(self._period_path(PERIOD)))


class CliTests(_BatchCase):
    def test_accrue_subcommand_runs_from_an_unrelated_cwd(self):
        script = os.path.join(SCRIPTS, "payroll_accrual.py")
        input_path = self._input(_document())
        out = os.path.join(self.root, "cli-out")
        cwd = os.path.join(self.root, "cwd")
        os.makedirs(cwd)
        environment = dict(os.environ)
        environment.pop("PYTHONPATH", None)
        environment.pop("PYTHONHOME", None)
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-S",
                script,
                "accrue",
                "--period",
                PERIOD,
                "--input",
                input_path,
                "--save-basis",
                "--state",
                os.path.join(self.root, "cli-state"),
                "--out",
                out,
            ],
            cwd=cwd,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(os.path.isfile(os.path.join(out, "payroll-batch-result.json")))
        self.assertEqual(os.listdir(cwd), [])
        self.assertIn("status=computed", result.stdout)

    def test_legacy_input_verify_entry_is_preserved(self):
        script = os.path.join(SCRIPTS, "payroll_accrual.py")
        example = os.path.join(
            ROOT, "skills", "enterprise-month-end", "references",
            "payroll-accrual-example",
        )
        cwd = os.path.join(self.root, "cwd")
        os.makedirs(cwd)
        environment = dict(os.environ)
        environment.pop("PYTHONPATH", None)
        environment.pop("PYTHONHOME", None)
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-S",
                script,
                "--input",
                example,
                "--verify",
                os.path.join(example, "result.json"),
            ],
            cwd=cwd,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("verification: OK", result.stdout)


if __name__ == "__main__":
    unittest.main()

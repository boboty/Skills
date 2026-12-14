"""EFS-R08 batch profit close: one-call closing, memory, blocking and vouchers.

Every company, ledger, account and amount below is fictional and exists only
for these tests. The batch documents are independent inputs; no test builds
them from a previous result.
"""

import copy
import importlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from decimal import Decimal, localcontext

from tests import test_profit_close_support as support

pcb = importlib.import_module("profit_close_batch")

COMPANY = "demo-pc-01"
LEDGER = "ledger-pc-001"
CURRENCY = "CNY"
PROFIT = "4103"

ACCOUNTS = [
    {"code": "1001", "name": "库存现金", "category": "balanceSheet"},
    {"code": "4103", "name": "本年利润", "category": "balanceSheet"},
    {
        "code": "6001",
        "name": "主营业务收入",
        "category": "revenue",
        "abnormalDirection": "mirror",
    },
    {
        "code": "6051",
        "name": "其他业务收入",
        "category": "revenue",
        "abnormalDirection": "mirror",
    },
    {
        "code": "6401",
        "name": "主营业务成本",
        "category": "expense",
        "abnormalDirection": "block",
    },
    {
        "code": "6601",
        "name": "销售费用",
        "category": "expense",
        "abnormalDirection": "mirror",
    },
    {
        "code": "6602",
        "name": "管理费用",
        "category": "expense",
        "abnormalDirection": "block",
    },
]

BALANCES = [
    {"accountCode": "1001", "side": "debit", "amount": "1000.00"},
    {"accountCode": "4103", "side": "credit", "amount": "300.00"},
    {"accountCode": "6001", "side": "credit", "amount": "1000.00"},
    {"accountCode": "6051", "side": "credit", "amount": "250.00"},
    {"accountCode": "6401", "side": "debit", "amount": "400.00"},
    {"accountCode": "6601", "side": "debit", "amount": "100.00"},
    {"accountCode": "6602", "side": "debit", "amount": "50.00"},
]

BALANCES_SECOND_MONTH = [
    {"accountCode": "1001", "side": "debit", "amount": "1600.00"},
    {"accountCode": "4103", "side": "credit", "amount": "800.00"},
    {"accountCode": "6001", "side": "credit", "amount": "1200.00"},
    {"accountCode": "6051", "side": "credit", "amount": "300.00"},
    {"accountCode": "6401", "side": "debit", "amount": "500.00"},
    {"accountCode": "6601", "side": "debit", "amount": "150.00"},
    {"accountCode": "6602", "side": "debit", "amount": "50.00"},
]


def make_document(
    period_id="2026-12",
    balances=None,
    accounts=None,
    policy=None,
    profit=PROFIT,
    company=COMPANY,
    ledger=LEDGER,
    currency=CURRENCY,
    **extra
):
    document = {
        "schemaVersion": pcb.DOCUMENT_VERSION,
        "companyId": company,
        "ledgerId": ledger,
        "currency": currency,
        "periodId": period_id,
        "policy": policy if policy is not None else {"scale": 2, "rounding": "HALF_UP"},
        "profitAccountCode": profit,
        "accounts": accounts if accounts is not None else copy.deepcopy(ACCOUNTS),
        "balances": balances if balances is not None else copy.deepcopy(BALANCES),
    }
    document.update(extra)
    return document


class BatchTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="efs08-profit-close-batch-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.unrelated = os.path.join(self.tmp, "unrelated")
        os.makedirs(self.unrelated)
        self.state = os.path.join(self.tmp, "state")
        self.out = os.path.join(self.tmp, "out")

    def write_json(self, name, obj):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(obj, handle, ensure_ascii=False)
        return path

    def run_cli(self, *args, cwd=None):
        return subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-S",
                os.path.join(support.SCRIPTS, "profit_close.py"),
                *args
            ],
            cwd=cwd or self.unrelated,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def close(self, document, state=None, out=None, extra=(), save_basis=False):
        path = self.write_json("input-%d.json" % len(os.listdir(self.tmp)), document)
        args = ["close", "--period", document["periodId"], "--input", path]
        if state is not None:
            args.extend(["--state", state])
        if save_basis:
            args.append("--save-basis")
        args.extend(["--company", document["companyId"], "--ledger", document["ledgerId"]])
        args.extend(["--out", out or self.out])
        args.extend(extra)
        return self.run_cli(*args)

    def result(self, out=None):
        with open(
            os.path.join(out or self.out, "profit-close-batch-result.json"),
            "r",
            encoding="utf-8",
        ) as handle:
            return json.load(handle)

    def run_basis(self, action, document, out=None):
        path = self.write_json(
            "basis-%d.json" % len(os.listdir(self.tmp)), document
        )
        args = ["basis", "--action", action, "--state", self.state, "--input", path]
        if out is not None:
            args.extend(["--out", out])
        return self.run_cli(*args)

    def assert_blocked(self, result, issue_code=None):
        self.assertEqual(result["status"], "blocked")
        self.assertEqual([], result["candidateVouchers"])
        self.assertFalse(result["posted"])
        self.assertTrue(result["blockingIssues"])
        if issue_code is not None:
            self.assertIn(
                issue_code, {issue["code"] for issue in result["blockingIssues"]}
            )


class OneCallAndMemoryTest(BatchTestCase):
    def test_first_call_saves_basis_computes_and_emits_aggregated_vouchers(self):
        completed = self.close(make_document(), state=self.state, save_basis=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("status=computed", completed.stdout)
        result = self.result()
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["voucherStatus"], "candidate")
        self.assertFalse(result["posted"])
        self.assertEqual(result["basis"]["source"], "state")
        self.assertTrue(result["basis"]["persisted"])
        self.assertEqual(len(result["details"]), 5)
        self.assertEqual(
            [voucher["slot"] for voucher in result["candidateVouchers"]],
            ["revenue", "expense"],
        )
        for voucher in result["candidateVouchers"]:
            debit = sum(
                pcb.parse_amount_text(entry["amount"], "/")
                for entry in voucher["entries"]
                if entry["side"] == "debit"
            )
            credit = sum(
                pcb.parse_amount_text(entry["amount"], "/")
                for entry in voucher["entries"]
                if entry["side"] == "credit"
            )
            self.assertEqual(debit, credit)
            self.assertTrue(all(entry["amount"] != "0.00" for entry in voucher["entries"]))
            self.assertIn(PROFIT, {entry["accountCode"] for entry in voucher["entries"]})
            self.assertEqual(voucher["status"], "candidate")
            self.assertIs(voucher["posted"], False)
        for name in (
            "profit-close-batch-result.json",
            "summary.md",
            "details.csv",
            "vouchers.json",
        ):
            self.assertTrue(os.path.isfile(os.path.join(self.out, name)), name)
        self.assertFalse(os.path.isfile(os.path.join(self.out, "voucher.json")))
        with open(
            os.path.join(self.out, "vouchers.json"), "r", encoding="utf-8"
        ) as handle:
            file_vouchers = json.load(handle)
        self.assertTrue(file_vouchers)
        for voucher in file_vouchers:
            self.assertIs(voucher["posted"], False)
        basis_path = os.path.join(
            self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME, pcb.BASIS_NAME
        )
        with open(basis_path, "r", encoding="utf-8") as handle:
            basis = json.load(handle)
        self.assertNotIn("balances", basis)
        self.assertNotIn("balances", json.dumps(basis["versions"]))

    def test_second_month_reads_saved_basis_without_resending_classification(self):
        first = self.close(make_document(), state=self.state, save_basis=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        basis_path = os.path.join(
            self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME, pcb.BASIS_NAME
        )
        with open(basis_path, "rb") as handle:
            basis_before = handle.read()
        document = {
            "schemaVersion": pcb.DOCUMENT_VERSION,
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2027-01",
            "balances": BALANCES_SECOND_MONTH,
        }
        second = self.close(
            document, state=self.state, out=os.path.join(self.tmp, "out-2027-01")
        )
        self.assertEqual(second.returncode, 0, second.stderr)
        result = self.result(os.path.join(self.tmp, "out-2027-01"))
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["basis"]["source"], "state")
        self.assertEqual(result["basis"]["effectivePeriod"], "2026-12")
        self.assertEqual(len(result["details"]), 5)
        with open(basis_path, "rb") as handle:
            self.assertEqual(handle.read(), basis_before)

    def test_input_category_can_classify_new_account_without_persisting(self):
        first = self.close(make_document(), state=self.state, save_basis=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        basis_path = os.path.join(
            self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME, pcb.BASIS_NAME
        )
        with open(basis_path, "rb") as handle:
            basis_before = handle.read()
        accounts = [dict(spec) for spec in ACCOUNTS]
        accounts.append(
            {
                "code": "6101",
                "name": "其他收入",
                "category": "revenue",
                "abnormalDirection": "mirror",
            }
        )
        balances = [dict(row) for row in BALANCES]
        for row in balances:
            if row["accountCode"] == "1001":
                row["amount"] = "1100.00"
        balances.append({"accountCode": "6101", "side": "credit", "amount": "100.00"})
        document = {
            "schemaVersion": pcb.DOCUMENT_VERSION,
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2027-01",
            "accounts": accounts,
            "balances": balances,
        }
        second = self.close(
            document, state=self.state, out=os.path.join(self.tmp, "out-2027-01")
        )
        self.assertEqual(second.returncode, 0, second.stderr)
        result = self.result(os.path.join(self.tmp, "out-2027-01"))
        self.assertEqual(result["status"], "computed")
        self.assertEqual(len(result["details"]), 6)
        self.assertTrue(any("6101" in warning for warning in result["warnings"]))
        with open(basis_path, "rb") as handle:
            self.assertEqual(handle.read(), basis_before)

    def test_state_and_period_without_trial_balance_is_rejected(self):
        first = self.close(make_document(), state=self.state, save_basis=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        run_path = os.path.join(
            self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME, pcb.RUNS_DIRNAME, "2026-12.json"
        )
        with open(run_path, "rb") as handle:
            archive_before = handle.read()
        completed = self.run_cli(
            "close",
            "--period",
            "2027-02",
            "--state",
            self.state,
            "--company",
            COMPANY,
            "--ledger",
            LEDGER,
            "--out",
            os.path.join(self.tmp, "out-no-input"),
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["decision"], "rejected")
        self.assertFalse(
            os.path.isdir(os.path.join(self.tmp, "out-no-input"))
        )
        self.assertFalse(os.path.isfile(os.path.join(
            self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME, pcb.RUNS_DIRNAME, "2027-02.json"
        )))
        with open(run_path, "rb") as handle:
            self.assertEqual(handle.read(), archive_before)

    def test_stateless_one_off_does_not_write_state(self):
        completed = self.close(make_document())
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result()
        self.assertEqual(result["status"], "computed")
        self.assertFalse(result["basis"]["persisted"])
        self.assertFalse(os.path.exists(self.state))

    def test_repeat_close_is_idempotent(self):
        first = self.close(make_document(), state=self.state, save_basis=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        result_path = os.path.join(self.out, "profit-close-batch-result.json")
        with open(result_path, "rb") as handle:
            first_bytes = handle.read()
        run_path = os.path.join(
            self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME, pcb.RUNS_DIRNAME, "2026-12.json"
        )
        with open(run_path, "rb") as handle:
            first_archive = handle.read()
        second = self.close(
            make_document(),
            state=self.state,
            out=os.path.join(self.tmp, "out-second"),
        )
        self.assertEqual(second.returncode, 0, second.stderr)
        with open(
            os.path.join(self.tmp, "out-second", "profit-close-batch-result.json"), "rb"
        ) as handle:
            self.assertEqual(handle.read(), first_bytes)
        with open(run_path, "rb") as handle:
            self.assertEqual(handle.read(), first_archive)

    def test_single_voucher_class_writes_voucher_json(self):
        accounts = [
            spec
            for spec in ACCOUNTS
            if spec["code"] in ("1001", "4103", "6001")
        ]
        balances = [
            {"accountCode": "1001", "side": "debit", "amount": "1000.00"},
            {"accountCode": "4103", "side": "credit", "amount": "500.00"},
            {"accountCode": "6001", "side": "credit", "amount": "500.00"},
        ]
        completed = self.close(
            make_document(balances=balances, accounts=accounts)
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result()
        self.assertEqual(len(result["candidateVouchers"]), 1)
        self.assertTrue(os.path.isfile(os.path.join(self.out, "voucher.json")))
        self.assertFalse(os.path.isfile(os.path.join(self.out, "vouchers.json")))
        with open(os.path.join(self.out, "voucher.json"), "r", encoding="utf-8") as handle:
            voucher = json.load(handle)
        self.assertEqual(voucher, result["candidateVouchers"][0])


class ClassificationAndBlockingTest(BatchTestCase):
    def assert_blocked(self, result, issue_code=None):
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["candidateVouchers"], [])
        self.assertFalse(result["posted"])
        self.assertTrue(result["blockingIssues"])
        if issue_code is not None:
            self.assertIn(
                issue_code, {issue["code"] for issue in result["blockingIssues"]}
            )

    def test_unclassified_non_zero_account_blocks_with_no_vouchers(self):
        accounts = [spec for spec in ACCOUNTS if spec["code"] != "6051"]
        balances = [
            {"accountCode": "1001", "side": "debit", "amount": "1000.00"},
            {"accountCode": "4103", "side": "credit", "amount": "1200.00"},
            {"accountCode": "6501", "side": "debit", "amount": "200.00"},
        ]
        completed = self.close(make_document(accounts=accounts, balances=balances))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result()
        self.assert_blocked(result, pcb.pc.ISSUE_CLASSIFICATION_MISSING)
        self.assertEqual(result["voucherStatus"], "classification_incomplete")
        self.assertIn(
            "6501",
            {item["accountCode"] for item in result["unclassifiedAccounts"]},
        )
        self.assertFalse(os.path.isfile(os.path.join(self.out, "voucher.json")))
        self.assertFalse(os.path.isfile(os.path.join(self.out, "vouchers.json")))

    def test_accounts_complete_false_blocks_and_lists_missing_pl_accounts(self):
        balances = [
            dict(row) for row in BALANCES if row["accountCode"] != "6602"
        ]
        for row in balances:
            if row["accountCode"] == "4103":
                row["amount"] = "250.00"
        document = make_document(balances=balances, accountsComplete=False)
        completed = self.close(document)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result()
        self.assert_blocked(result, pcb.ISSUE_CLASSIFICATION_INCOMPLETE)
        self.assertIn(
            "6602",
            {item["accountCode"] for item in result["unclassifiedAccounts"]},
        )

    def test_conflicting_category_blocks(self):
        first = self.close(make_document(), state=self.state, save_basis=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        accounts = [dict(spec) for spec in ACCOUNTS]
        for spec in accounts:
            if spec["code"] == "6001":
                spec["category"] = "expense"
        document = make_document(accounts=accounts)
        document["policy"] = {"scale": 2, "rounding": "HALF_UP"}
        completed = self.close(document, state=self.state)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result()
        self.assert_blocked(result, pcb.pc.ISSUE_MAPPING_CONFLICT)
        self.assertEqual(result["voucherStatus"], "classification_incomplete")

    def test_disabled_account_blocks(self):
        accounts = [dict(spec) for spec in ACCOUNTS]
        for spec in accounts:
            if spec["code"] == "6601":
                spec["enabled"] = False
        completed = self.close(make_document(accounts=accounts))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result()
        self.assert_blocked(result, pcb.pc.ISSUE_ACCOUNT_DISABLED)
        self.assertEqual(result["voucherStatus"], "blocked")

    def test_unbalanced_trial_balance_blocks(self):
        accounts = [
            spec
            for spec in ACCOUNTS
            if spec["code"] in ("1001", "4103")
        ]
        balances = [
            {"accountCode": "1001", "side": "debit", "amount": "1000.00"},
            {"accountCode": "4103", "side": "credit", "amount": "900.00"},
        ]
        completed = self.close(
            make_document(balances=balances, accounts=accounts)
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result()
        self.assert_blocked(result, pcb.pc.ISSUE_TRIAL_BALANCE_UNBALANCED)

    def test_amount_not_at_policy_scale_blocks(self):
        balances = [
            {"accountCode": "1001", "side": "debit", "amount": "1000.001"},
            {"accountCode": "4103", "side": "credit", "amount": "1000.001"},
        ]
        completed = self.close(make_document(balances=balances))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result()
        self.assert_blocked(result, pcb.pc.ISSUE_ROUNDING_REQUIRED)

    def test_closed_period_blocks(self):
        completed = self.close(make_document(periodStatus="closed"))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result()
        self.assert_blocked(result, pcb.E.E_PERIOD_CLOSED)

    def test_abnormal_mirror_is_disclosed_and_balanced(self):
        accounts = [
            spec
            for spec in ACCOUNTS
            if spec["code"] in ("4103", "6001")
        ]
        balances = [
            {"accountCode": "6001", "side": "debit", "amount": "500.00"},
            {"accountCode": "4103", "side": "credit", "amount": "500.00"},
        ]
        completed = self.close(
            make_document(balances=balances, accounts=accounts)
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result()
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["voucherStatus"], "candidate")
        detail = result["details"][0]
        self.assertTrue(detail["abnormal"])
        self.assertEqual(detail["abnormalDirection"], "mirror")
        self.assertTrue(result["warnings"])
        self.assertEqual(len(result["candidateVouchers"]), 1)
        self.assertTrue(result["totals"]["balanced"])

    def test_abnormal_undefined_blocks(self):
        accounts = [dict(spec) for spec in ACCOUNTS]
        for spec in accounts:
            if spec["code"] == "6001":
                spec.pop("abnormalDirection", None)
        balances = [
            {"accountCode": "6001", "side": "debit", "amount": "500.00"},
            {"accountCode": "4103", "side": "credit", "amount": "500.00"},
        ]
        completed = self.close(make_document(accounts=accounts, balances=balances))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result()
        self.assert_blocked(result, pcb.pc.ISSUE_ABNORMAL_UNDEFINED)

    def test_abnormal_block_mode_blocks(self):
        accounts = [dict(spec) for spec in ACCOUNTS]
        for spec in accounts:
            if spec["code"] == "6001":
                spec["abnormalDirection"] = "block"
        balances = [
            {"accountCode": "6001", "side": "debit", "amount": "500.00"},
            {"accountCode": "4103", "side": "credit", "amount": "500.00"},
        ]
        completed = self.close(make_document(accounts=accounts, balances=balances))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result()
        self.assert_blocked(result, pcb.pc.ISSUE_ABNORMAL_BLOCKED)

    def test_no_profit_accounts_emits_no_voucher(self):
        accounts = [
            spec
            for spec in ACCOUNTS
            if spec["code"] in ("1001", "4103", "6001", "6401")
        ]
        balances = [
            {"accountCode": "1001", "side": "debit", "amount": "1000.00"},
            {"accountCode": "4103", "side": "credit", "amount": "1000.00"},
            {"accountCode": "6001", "side": "credit", "amount": "0.00"},
            {"accountCode": "6401", "side": "debit", "amount": "0.00"},
        ]
        completed = self.close(
            make_document(balances=balances, accounts=accounts)
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result()
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["voucherStatus"], "no_profit_accounts")
        self.assertEqual(result["candidateVouchers"], [])
        self.assertEqual(result["details"], [])
        self.assertFalse(os.path.isfile(os.path.join(self.out, "voucher.json")))
        self.assertFalse(os.path.isfile(os.path.join(self.out, "vouchers.json")))


class BasisLifecycleTest(BatchTestCase):
    def basis_path(self, state=None):
        return os.path.join(
            (state or self.state), COMPANY, LEDGER, pcb.STATE_DIRNAME, pcb.BASIS_NAME
        )

    def test_basis_init_and_show(self):
        path = self.write_json("basis.json", make_document(balances=[]))
        completed = self.run_cli(
            "basis",
            "--action",
            "init",
            "--state",
            self.state,
            "--input",
            path,
            "--out",
            self.out,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertTrue(os.path.isfile(self.basis_path()))
        self.assertTrue(os.path.isfile(os.path.join(self.out, "basis-update-result.json")))
        shown = self.run_cli(
            "basis",
            "--action",
            "show",
            "--state",
            self.state,
            "--company",
            COMPANY,
            "--ledger",
            LEDGER,
            "--out",
            self.out,
        )
        self.assertEqual(shown.returncode, 0, shown.stderr)
        with open(os.path.join(self.out, "basis-summary.json"), "r", encoding="utf-8") as handle:
            summary = json.load(handle)
        self.assertEqual(summary["versionCount"], 1)
        self.assertEqual(summary["profitAccountCode"], PROFIT)

    def test_basis_init_replay_is_idempotent(self):
        path = self.write_json("basis.json", make_document(balances=[]))
        first = self.run_cli(
            "basis", "--action", "init", "--state", self.state, "--input", path
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        second = self.run_cli(
            "basis", "--action", "init", "--state", self.state, "--input", path
        )
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("unchanged", second.stdout)

    def test_conflicting_init_rejected(self):
        path = self.write_json("basis.json", make_document(balances=[]))
        first = self.run_cli(
            "basis", "--action", "init", "--state", self.state, "--input", path
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        changed = make_document(balances=[])
        changed["accounts"] = [dict(spec) for spec in ACCOUNTS]
        for spec in changed["accounts"]:
            if spec["code"] == "6001":
                spec["category"] = "expense"
        other = self.write_json("basis-conflict.json", changed)
        second = self.run_cli(
            "basis", "--action", "init", "--state", self.state, "--input", other
        )
        self.assertEqual(second.returncode, 2, second.stdout)
        self.assertEqual(json.loads(second.stdout)["decision"], "rejected")

    def test_basis_update_appends_version_and_keeps_history(self):
        path = self.write_json("basis.json", make_document(balances=[]))
        self.assertEqual(
            self.run_cli(
                "basis", "--action", "init", "--state", self.state, "--input", path
            ).returncode,
            0,
        )
        first = self.close(make_document(), state=self.state)
        self.assertEqual(first.returncode, 0, first.stderr)
        with open(self.basis_path(), "rb") as handle:
            before = handle.read()

        update = {
            "schemaVersion": pcb.DOCUMENT_VERSION,
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2027-01",
            "effectivePeriod": "2027-01",
            "accounts": [
                {"code": "6602", "category": "expense", "abnormalDirection": "mirror"}
            ],
        }
        update_path = self.write_json("update.json", update)
        updated = self.run_cli(
            "basis", "--action", "update", "--state", self.state, "--input", update_path
        )
        self.assertEqual(updated.returncode, 0, updated.stderr)
        with open(self.basis_path(), "rb") as handle:
            after = handle.read()
        self.assertNotEqual(before, after)

        abnormal = [
            {"accountCode": "1001", "side": "debit", "amount": "1600.00"},
            {"accountCode": "4103", "side": "credit", "amount": "800.00"},
            {"accountCode": "6001", "side": "credit", "amount": "1000.00"},
            {"accountCode": "6051", "side": "credit", "amount": "250.00"},
            {"accountCode": "6401", "side": "debit", "amount": "400.00"},
            {"accountCode": "6601", "side": "debit", "amount": "100.00"},
            {"accountCode": "6602", "side": "credit", "amount": "50.00"},
        ]
        january = self.close(
            make_document(period_id="2027-01", balances=abnormal),
            state=self.state,
            out=os.path.join(self.tmp, "out-jan"),
        )
        self.assertEqual(january.returncode, 0, january.stderr)
        self.assertEqual(self.result(os.path.join(self.tmp, "out-jan"))["status"], "computed")
        # The archived 2026-12 result still uses the original block rule and is
        # therefore not silently recomputed with the new mirror rule.
        run_path = os.path.join(
            self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME, pcb.RUNS_DIRNAME, "2026-12.json"
        )
        with open(run_path, "r", encoding="utf-8") as handle:
            archived = json.load(handle)
        self.assertEqual(archived["basis"]["effectivePeriod"], "2026-12")

    def test_basis_update_cannot_rewrite_period_with_archived_run(self):
        path = self.write_json("basis.json", make_document(balances=[]))
        self.assertEqual(
            self.run_cli(
                "basis", "--action", "init", "--state", self.state, "--input", path
            ).returncode,
            0,
        )
        self.assertEqual(self.close(make_document(), state=self.state).returncode, 0)
        update = {
            "schemaVersion": pcb.DOCUMENT_VERSION,
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2026-12",
            "effectivePeriod": "2026-12",
            "accounts": [
                {"code": "6602", "category": "expense", "abnormalDirection": "mirror"}
            ],
        }
        update_path = self.write_json("update-in-place.json", update)
        completed = self.run_cli(
            "basis", "--action", "update", "--state", self.state, "--input", update_path
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual(json.loads(completed.stdout)["decision"], "rejected")

    def test_basis_update_in_place_allowed_before_any_run(self):
        path = self.write_json("basis.json", make_document(balances=[]))
        self.assertEqual(
            self.run_cli(
                "basis", "--action", "init", "--state", self.state, "--input", path
            ).returncode,
            0,
        )
        update = {
            "schemaVersion": pcb.DOCUMENT_VERSION,
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2026-12",
            "effectivePeriod": "2026-12",
            "accounts": [
                {"code": "6602", "category": "expense", "abnormalDirection": "mirror"}
            ],
        }
        update_path = self.write_json("update-in-place.json", update)
        completed = self.run_cli(
            "basis", "--action", "update", "--state", self.state, "--input", update_path
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        with open(self.basis_path(), "r", encoding="utf-8") as handle:
            basis = json.load(handle)
        self.assertEqual(len(basis["versions"]), 1)
        self.assertEqual(basis["versions"][0]["revision"], 1)


class IsolationAndCliTest(BatchTestCase):
    def test_ledgers_are_isolated(self):
        other_ledger = "ledger-pc-002"
        first_out = os.path.join(self.tmp, "out-first")
        second_out = os.path.join(self.tmp, "out-second")
        first = self.close(
            make_document(), state=self.state, out=first_out, save_basis=True
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        second_doc = make_document(ledger=other_ledger)
        second = self.close(
            second_doc, state=self.state, out=second_out, save_basis=True
        )
        self.assertEqual(second.returncode, 0, second.stderr)
        for ledger in (LEDGER, other_ledger):
            basis = os.path.join(
                self.state, COMPANY, ledger, pcb.STATE_DIRNAME, pcb.BASIS_NAME
            )
            self.assertTrue(os.path.isfile(basis), ledger)
        first_result = self.result(first_out)
        self.assertEqual(first_result["ledgerId"], LEDGER)
        second_result = self.result(second_out)
        self.assertEqual(second_result["ledgerId"], other_ledger)
        self.assertEqual(
            [entry["accountCode"] for entry in first_result["candidateVouchers"][0]["entries"]][:1],
            ["4103"],
        )

    def test_state_inside_installation_rejected(self):
        document = make_document()
        path = self.write_json("input.json", document)
        completed = self.run_cli(
            "close",
            "--period",
            document["periodId"],
            "--input",
            path,
            "--state",
            os.path.join(support.ROOT, "build", "forbidden-state"),
            "--out",
            self.out,
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["error"]["code"], pcb.ISSUE_STATE_LAYOUT)

    def test_company_mismatch_rejected(self):
        document = make_document()
        path = self.write_json("input.json", document)
        completed = self.run_cli(
            "close",
            "--period",
            document["periodId"],
            "--input",
            path,
            "--company",
            "another-company",
            "--out",
            self.out,
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual(json.loads(completed.stdout)["decision"], "rejected")

    def test_profit_account_classified_as_pl_rejected(self):
        accounts = [dict(spec) for spec in ACCOUNTS]
        for spec in accounts:
            if spec["code"] == PROFIT:
                spec["category"] = "revenue"
        completed = self.close(make_document(accounts=accounts))
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual(json.loads(completed.stdout)["decision"], "rejected")

    def test_basis_command_is_advertised_and_legacy_flags_still_work(self):
        help_output = self.run_cli("--help")
        self.assertEqual(help_output.returncode, 0, help_output.stderr)
        example = self.run_cli("--example")
        self.assertEqual(example.returncode, 0, example.stderr)
        payload = json.loads(example.stdout)
        self.assertEqual(payload["monthEndResult"]["executionRecord"]["status"], "success")
        self.assertEqual(len(payload["monthEndResult"]["candidateVouchers"]), 5)


class InstalledPackageTest(BatchTestCase):
    def test_new_entry_runs_from_installed_package_in_unrelated_cwd(self):
        tools = os.path.join(support.ROOT, "tools")
        if tools not in sys.path:
            sys.path.insert(0, tools)
        import build_package as BP

        _status, package, _manifest = BP.build(os.path.join(self.tmp, "pkg"), "2.2.1")
        self.assertEqual(BP.verify_package(package), [])
        self.assertTrue(os.path.isfile(os.path.join(package, "scripts", pcb.__name__ + ".py")))
        path = self.write_json("input.json", make_document())
        completed = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-S",
                os.path.join(package, "scripts", "profit_close.py"),
                "close",
                "--period",
                "2026-12",
                "--input",
                path,
                "--state",
                os.path.join(self.tmp, "pkg-state"),
                "--save-basis",
                "--out",
                os.path.join(self.tmp, "pkg-out"),
            ],
            cwd=self.unrelated,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result(os.path.join(self.tmp, "pkg-out"))
        self.assertEqual(result["status"], "computed")
        self.assertEqual(len(result["candidateVouchers"]), 2)


class RcRegressionTest(BatchTestCase):
    """Regressions for the R1 independent-verification RC findings."""

    def basis_path(self):
        return os.path.join(
            self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME, pcb.BASIS_NAME
        )

    def update_document(self, **overrides):
        document = {
            "schemaVersion": pcb.DOCUMENT_VERSION,
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2027-01",
            "effectivePeriod": "2027-01",
        }
        document.update(overrides)
        return document

    def second_month_document(self, balances=None, **overrides):
        document = {
            "schemaVersion": pcb.DOCUMENT_VERSION,
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2027-01",
            "balances": (
                copy.deepcopy(BALANCES_SECOND_MONTH)
                if balances is None
                else balances
            ),
        }
        document.update(overrides)
        return document

    # R1: a saved profit-and-loss account missing from the trial balance must
    # block even when accountsComplete is not declared false.
    def test_saved_pl_account_missing_from_trial_balance_blocks(self):
        self.assertEqual(
            self.close(make_document(), state=self.state, save_basis=True).returncode,
            0,
        )
        balances = [
            copy.deepcopy(row)
            for row in BALANCES_SECOND_MONTH
            if row["accountCode"] != "6051"
        ]
        for row in balances:
            if row["accountCode"] == "1001":
                row["amount"] = "1300.00"
        out = os.path.join(self.tmp, "out-missing")
        completed = self.close(
            self.second_month_document(balances=balances),
            state=self.state,
            out=out,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result(out)
        self.assert_blocked(result, pcb.ISSUE_CLASSIFICATION_INCOMPLETE)
        self.assertEqual(result["voucherStatus"], "classification_incomplete")
        self.assertIn(
            "6051", {item["accountCode"] for item in result["unclassifiedAccounts"]}
        )
        self.assertFalse(os.path.isfile(os.path.join(out, "vouchers.json")))
        self.assertFalse(os.path.isfile(os.path.join(out, "voucher.json")))

    # R2: a balance-row category conflicting with the saved class must block.
    def test_balance_row_category_conflict_blocks(self):
        self.assertEqual(
            self.close(make_document(), state=self.state, save_basis=True).returncode,
            0,
        )
        balances = copy.deepcopy(BALANCES_SECOND_MONTH)
        for row in balances:
            if row["accountCode"] == "6051":
                row["category"] = "balanceSheet"
        out = os.path.join(self.tmp, "out-conflict")
        completed = self.close(
            self.second_month_document(balances=balances),
            state=self.state,
            out=out,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result(out)
        self.assert_blocked(result, pcb.pc.ISSUE_MAPPING_CONFLICT)
        self.assertEqual(result["voucherStatus"], "classification_incomplete")
        self.assertIn(
            "6051", {item["accountCode"] for item in result["unclassifiedAccounts"]}
        )
        self.assertEqual(
            [], result["candidateVouchers"]
        )

    # R4: entirely unclassified input must yield a structured blocked result,
    # not an entry-level generic /accounts rejection.
    def test_all_unclassified_input_produces_structured_block(self):
        document = make_document()
        # Keep only the (valid) profit account: everything else is unclassified.
        document["accounts"] = [{"code": "4103", "category": "balanceSheet"}]
        completed = self.close(document)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result()
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["voucherStatus"], "classification_incomplete")
        disclosed = {item["accountCode"] for item in result["unclassifiedAccounts"]}
        for code in ("1001", "6001", "6051", "6401", "6601", "6602"):
            self.assertIn(code, disclosed)
        self.assertEqual([], result["candidateVouchers"])
        self.assertTrue(os.path.isfile(
            os.path.join(self.out, "profit-close-batch-result.json")
        ))

    # R4: a non-zero balance-sheet account that is not postable/disabled/unknown
    # must block instead of being skipped before the checks.
    def test_nonpostable_balance_sheet_account_blocks(self):
        accounts = copy.deepcopy(ACCOUNTS)
        for spec in accounts:
            if spec["code"] == "1001":
                spec["postable"] = False
        completed = self.close(make_document(accounts=accounts))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result()
        self.assert_blocked(result, pcb.pc.ISSUE_ACCOUNT_NOT_POSTABLE)
        self.assertEqual([], result["candidateVouchers"])

    def test_unknown_nonzero_balance_sheet_account_blocks(self):
        document = make_document()
        document["accounts"] = [
            spec for spec in copy.deepcopy(ACCOUNTS) if spec["code"] != "1001"
        ]
        completed = self.close(document)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result()
        self.assert_blocked(result, pcb.pc.ISSUE_CLASSIFICATION_MISSING)
        self.assertIn(
            "1001", {item["accountCode"] for item in result["unclassifiedAccounts"]}
        )

    # R5: extra zero fractional digits beyond the policy scale must block.
    def test_excess_zero_precision_blocks(self):
        balances = copy.deepcopy(BALANCES)
        for row in balances:
            if row["accountCode"] == "1001":
                row["amount"] = "1000.000"
        completed = self.close(make_document(balances=balances))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result()
        self.assert_blocked(result, pcb.pc.ISSUE_ROUNDING_REQUIRED)
        self.assertEqual([], result["candidateVouchers"])

    # R5: a supported wide scale must compute exactly, without EFS_AMOUNT_SCALE.
    def test_supported_wide_scale_computes_exactly(self):
        precise = "1000." + "0" * 29 + "1"
        balances = copy.deepcopy(BALANCES)
        for row in balances:
            if row["accountCode"] == "1001":
                row["amount"] = precise
            elif row["accountCode"] == "6001":
                row["amount"] = precise
        completed = self.close(
            make_document(
                balances=balances,
                policy={"scale": 30, "rounding": "HALF_UP"},
            )
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result()
        self.assertEqual(result["status"], "computed")
        self.assertTrue(result["totals"]["balanced"])
        self.assertEqual(2, len(result["candidateVouchers"]))
        for voucher in result["candidateVouchers"]:
            for entry in voucher["entries"]:
                self.assertEqual(30, len(entry["amount"].split(".")[1]))
        expected_total = "1800." + "0" * 29 + "1"
        self.assertEqual(result["totals"]["totalDebit"], expected_total)
        self.assertEqual(result["totals"]["totalCredit"], expected_total)
        self.assertEqual(
            result["totals"]["profitNetChange"], "700." + "0" * 29 + "1"
        )
        with localcontext() as ctx:
            ctx.prec = 100
            debit = sum(
                Decimal(entry["amount"])
                for voucher in result["candidateVouchers"]
                for entry in voucher["entries"]
                if entry["side"] == "debit"
            )
            credit = sum(
                Decimal(entry["amount"])
                for voucher in result["candidateVouchers"]
                for entry in voucher["entries"]
                if entry["side"] == "credit"
            )
            self.assertEqual(debit, credit)
            self.assertEqual(debit, Decimal(expected_total))

    # R6: replaying an identical update for an already-archived effective
    # month must be idempotent, not a conflict.
    def test_identical_basis_update_replay_is_idempotent(self):
        self.assertEqual(
            self.close(make_document(), state=self.state, save_basis=True).returncode,
            0,
        )
        update = self.update_document(
            accounts=[
                {"code": "6602", "category": "expense", "abnormalDirection": "mirror"}
            ]
        )
        first = self.run_basis("update", update)
        self.assertEqual(first.returncode, 0, first.stderr)
        january = self.close(
            self.second_month_document(),
            state=self.state,
            out=os.path.join(self.tmp, "out-january"),
        )
        self.assertEqual(january.returncode, 0, january.stderr)
        replay = self.run_basis("update", update)
        self.assertEqual(replay.returncode, 0, replay.stdout + replay.stderr)
        self.assertIn("unchanged", replay.stdout)

    # R6: a rules-only update (category omitted) must really take effect.
    def test_rules_only_basis_update_takes_effect(self):
        self.assertEqual(
            self.close(make_document(), state=self.state, save_basis=True).returncode,
            0,
        )
        mirror = self.update_document(
            accounts=[
                {"code": "6602", "category": "expense", "abnormalDirection": "mirror"}
            ]
        )
        self.assertEqual(self.run_basis("update", mirror).returncode, 0)
        rules_only = {
            "schemaVersion": pcb.DOCUMENT_VERSION,
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2027-02",
            "effectivePeriod": "2027-02",
            "accounts": [{"code": "6602", "abnormalDirection": "block"}],
        }
        written = self.run_basis("update", rules_only)
        self.assertEqual(written.returncode, 0, written.stderr)
        with open(self.basis_path(), "r", encoding="utf-8") as handle:
            basis = json.load(handle)
        latest = basis["versions"][-1]
        self.assertEqual("2027-02", latest["effectivePeriod"])
        self.assertEqual("block", latest["accounts"][-1]["abnormalDirection"])

        abnormal = copy.deepcopy(BALANCES_SECOND_MONTH)
        for row in abnormal:
            if row["accountCode"] == "6602":
                row["side"] = "credit"
            elif row["accountCode"] == "1001":
                row["amount"] = "1700.00"
        out = os.path.join(self.tmp, "out-2027-02")
        completed = self.close(
            self.second_month_document(balances=abnormal, periodId="2027-02"),
            state=self.state,
            out=out,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result(out)
        self.assert_blocked(result, pcb.pc.ISSUE_ABNORMAL_BLOCKED)

    # R7: two account sets must not silently overwrite one output directory.
    def test_output_directory_ownership_is_enforced(self):
        first = self.close(make_document(), state=self.state, save_basis=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        result_path = os.path.join(self.out, "profit-close-batch-result.json")
        vouchers_path = os.path.join(self.out, "vouchers.json")
        with open(result_path, "rb") as handle:
            result_before = handle.read()
        with open(vouchers_path, "rb") as handle:
            vouchers_before = handle.read()

        other = make_document(ledger="ledger-pc-002")
        completed = self.run_cli(
            "close",
            "--period",
            "2026-12",
            "--input",
            self.write_json("other-ledger.json", other),
            "--state",
            self.state,
            "--out",
            self.out,
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        payload = json.loads(completed.stdout)
        self.assertEqual(pcb.ISSUE_OUTPUT_OWNERSHIP, payload["error"]["code"])
        with open(result_path, "rb") as handle:
            self.assertEqual(handle.read(), result_before)
        with open(vouchers_path, "rb") as handle:
            self.assertEqual(handle.read(), vouchers_before)

    def test_same_out_other_period_is_rejected(self):
        self.assertEqual(
            self.close(make_document(), state=self.state, save_basis=True).returncode,
            0,
        )
        completed = self.close(
            self.second_month_document(), state=self.state, out=self.out
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual(
            pcb.ISSUE_OUTPUT_OWNERSHIP,
            json.loads(completed.stdout)["error"]["code"],
        )

    # R7: a CLI rejection leaves previous files, but warns loudly and clearly.
    def test_cli_rejection_warns_about_stale_output(self):
        self.assertEqual(
            self.close(make_document(), state=self.state, save_basis=True).returncode,
            0,
        )
        result_path = os.path.join(self.out, "profit-close-batch-result.json")
        with open(result_path, "rb") as handle:
            before = handle.read()
        completed = self.run_cli(
            "close",
            "--period",
            "2027-02",
            "--state",
            self.state,
            "--out",
            self.out,
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertIn("EFS_PROFIT_CLOSE_STALE_OUTPUT", completed.stderr)
        with open(result_path, "rb") as handle:
            self.assertEqual(handle.read(), before)

    # A structured block in the same directory must remove stale voucher files.
    def test_structured_block_removes_stale_voucher_files(self):
        self.assertEqual(
            self.close(make_document(), state=self.state, save_basis=True).returncode,
            0,
        )
        self.assertTrue(os.path.isfile(os.path.join(self.out, "vouchers.json")))
        balances = copy.deepcopy(BALANCES)
        for row in balances:
            if row["accountCode"] == "6051":
                row["accountCode"] = "unknown-6051"
        blocked = self.close(
            make_document(balances=balances), state=self.state, out=self.out
        )
        self.assertEqual(blocked.returncode, 0, blocked.stderr)
        result = self.result()
        self.assertEqual("blocked", result["status"])
        self.assertFalse(os.path.isfile(os.path.join(self.out, "vouchers.json")))
        self.assertFalse(os.path.isfile(os.path.join(self.out, "voucher.json")))


class R2RcRegressionTest(BatchTestCase):
    """Regressions for the R2 independent-verification RC findings."""

    def basis_path(self):
        return os.path.join(
            self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME, pcb.BASIS_NAME
        )

    def second_month_document(self, balances=None, **overrides):
        document = {
            "schemaVersion": pcb.DOCUMENT_VERSION,
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2027-01",
            "balances": (
                copy.deepcopy(BALANCES_SECOND_MONTH)
                if balances is None
                else balances
            ),
        }
        document.update(overrides)
        return document

    def update_document(self, **overrides):
        document = {
            "schemaVersion": pcb.DOCUMENT_VERSION,
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2027-01",
            "effectivePeriod": "2027-01",
        }
        document.update(overrides)
        return document

    def run_basis(self, action, document, out=None):
        path = self.write_json(
            "basis-%d.json" % len(os.listdir(self.tmp)), document
        )
        args = ["basis", "--action", action, "--state", self.state, "--input", path]
        if out is not None:
            args.extend(["--out", out])
        return self.run_cli(*args)

    # Problem 1: a first/stateless run must also block when the input chart
    # explicitly classifies a P&L account that is absent from the balances.
    def test_first_and_stateless_known_pl_missing_blocks_without_partial_basis(self):
        balances = [
            copy.deepcopy(row) for row in BALANCES if row["accountCode"] != "6051"
        ]
        for row in balances:
            if row["accountCode"] == "1001":
                row["amount"] = "750.00"
        document = make_document(balances=balances)

        stateless_out = os.path.join(self.tmp, "out-stateless")
        stateless = self.close(document, out=stateless_out)
        self.assertEqual(stateless.returncode, 0, stateless.stderr)
        result = self.result(stateless_out)
        self.assertEqual("blocked", result["status"])
        self.assertEqual("classification_incomplete", result["voucherStatus"])
        self.assertIn(
            "6051", {item["accountCode"] for item in result["unclassifiedAccounts"]}
        )
        self.assertEqual([], result["candidateVouchers"])

        first_out = os.path.join(self.tmp, "out-first")
        first = self.close(
            document, state=self.state, out=first_out, save_basis=True
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        first_result = self.result(first_out)
        self.assertEqual("blocked", first_result["status"])
        self.assertIn(
            "6051",
            {item["accountCode"] for item in first_result["unclassifiedAccounts"]},
        )
        self.assertFalse(os.path.isfile(self.basis_path()))
        self.assertFalse(first_result["basis"]["persisted"])

        # The corrected first input must succeed with the same one-call command
        # (no partial basis may have been written by the blocked attempt).
        corrected = self.close(
            make_document(), state=self.state, out=first_out, save_basis=True
        )
        self.assertEqual(corrected.returncode, 0, corrected.stderr)
        corrected_result = self.result(first_out)
        self.assertEqual("computed", corrected_result["status"])
        self.assertTrue(os.path.isfile(self.basis_path()))

    # Problem 2: wide-scale totals must be exact, not just the vouchers.
    def test_wide_scale_totals_and_profit_are_exact(self):
        precise = "1000." + "0" * 29 + "1"
        balances = copy.deepcopy(BALANCES)
        for row in balances:
            if row["accountCode"] == "1001":
                row["amount"] = precise
            elif row["accountCode"] == "6001":
                row["amount"] = precise
        completed = self.close(
            make_document(
                balances=balances,
                policy={"scale": 30, "rounding": "HALF_UP"},
            )
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result()
        expected_total = "1800." + "0" * 29 + "1"
        self.assertEqual(result["totals"]["totalDebit"], expected_total)
        self.assertEqual(result["totals"]["totalCredit"], expected_total)
        self.assertEqual(
            result["totals"]["profitNetChange"], "700." + "0" * 29 + "1"
        )

    # Problem 3: batch vouchers must not claim the frozen efs/voucher/v1 id.
    def test_batch_voucher_uses_batch_contract_identifier(self):
        completed = self.close(make_document())
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result()
        self.assertTrue(result["candidateVouchers"])
        for voucher in result["candidateVouchers"]:
            self.assertEqual(pcb.BATCH_VOUCHER_VERSION, voucher["schemaVersion"])
            self.assertIs(False, voucher["posted"])
            self.assertEqual("candidate", voucher["status"])
        with open(
            os.path.join(self.out, "vouchers.json"), "r", encoding="utf-8"
        ) as handle:
            file_vouchers = json.load(handle)
        for voucher in file_vouchers:
            self.assertEqual(pcb.BATCH_VOUCHER_VERSION, voucher["schemaVersion"])
            self.assertIs(False, voucher["posted"])
        legacy = self.run_cli("--example")
        self.assertEqual(legacy.returncode, 0, legacy.stderr)
        payload = json.loads(legacy.stdout)["monthEndResult"]
        for voucher in payload["candidateVouchers"]:
            self.assertEqual("efs/voucher/v1", voucher["schemaVersion"])
            self.assertNotIn("posted", voucher)

    # Problem 4a: a disabled flag declared on the chart row must survive when
    # the reliable category comes from the balance row, and must block.
    def test_disabled_chart_marker_survives_row_category_and_no_partial_basis(self):
        document = make_document()
        account = next(
            spec for spec in document["accounts"] if spec["code"] == "1001"
        )
        account.pop("category")
        account["enabled"] = False
        for row in document["balances"]:
            if row["accountCode"] == "1001":
                row["category"] = "balanceSheet"
        out = os.path.join(self.tmp, "out-disabled")
        completed = self.close(
            document, state=self.state, out=out, save_basis=True
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result(out)
        self.assertEqual("blocked", result["status"])
        self.assertIn(
            pcb.pc.ISSUE_ACCOUNT_DISABLED,
            {issue["code"] for issue in result["blockingIssues"]},
        )
        self.assertFalse(os.path.isfile(self.basis_path()))

        # Without a saved basis, the next month must not silently compute.
        following = self.close(
            self.second_month_document(),
            state=self.state,
            out=os.path.join(self.tmp, "out-following"),
        )
        self.assertEqual(following.returncode, 2, following.stdout)
        self.assertEqual(
            pcb.ISSUE_BASIS_MISSING,
            json.loads(following.stdout)["error"]["code"],
        )

        # A corrected first call can still persist and compute.
        corrected = self.close(
            make_document(), state=self.state, out=out, save_basis=True
        )
        self.assertEqual(corrected.returncode, 0, corrected.stderr)
        self.assertEqual("computed", self.result(out)["status"])
        self.assertTrue(os.path.isfile(self.basis_path()))

    # Problem 4b: a new balance-row account must keep postable=false declared
    # in the chart instead of defaulting to postable=true.
    def test_nonpostable_new_row_account_is_not_defaulted_to_postable(self):
        self.assertEqual(
            self.close(make_document(), state=self.state, save_basis=True).returncode,
            0,
        )
        document = self.second_month_document()
        document["accounts"] = [{"code": "1002", "postable": False}]
        document["balances"][0].update(
            {"accountCode": "1002", "category": "balanceSheet"}
        )
        out = os.path.join(self.tmp, "out-nonpostable-row")
        completed = self.close(document, state=self.state, out=out)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result(out)
        self.assertEqual("blocked", result["status"])
        self.assertIn(
            pcb.pc.ISSUE_ACCOUNT_NOT_POSTABLE,
            {issue["code"] for issue in result["blockingIssues"]},
        )

    # Problem 5: a basis version used by any later archived month must not be
    # replaced in place, even if its own effective month has no run.
    def test_basis_update_protects_version_used_by_later_archive(self):
        self.assertEqual(
            self.close(make_document(), state=self.state, save_basis=True).returncode,
            0,
        )
        mirror = self.update_document(
            accounts=[
                {"code": "6602", "category": "expense", "abnormalDirection": "mirror"}
            ]
        )
        self.assertEqual(self.run_basis("update", mirror).returncode, 0)
        abnormal = copy.deepcopy(BALANCES_SECOND_MONTH)
        for row in abnormal:
            if row["accountCode"] == "6602":
                row["side"] = "credit"
            elif row["accountCode"] == "1001":
                row["amount"] = "1700.00"
        february = self.second_month_document(
            balances=abnormal, periodId="2027-02"
        )
        feb_out = os.path.join(self.tmp, "out-feb")
        first_feb = self.close(february, state=self.state, out=feb_out)
        self.assertEqual(first_feb.returncode, 0, first_feb.stderr)
        first_result = self.result(feb_out)
        self.assertEqual("computed", first_result["status"])
        archive = os.path.join(
            self.state,
            COMPANY,
            LEDGER,
            pcb.STATE_DIRNAME,
            pcb.RUNS_DIRNAME,
            "2027-02.json",
        )
        with open(archive, "rb") as handle:
            archive_before = handle.read()

        replacement = self.update_document(
            accounts=[
                {"code": "6602", "abnormalDirection": "block"}
            ]
        )
        rejected = self.run_basis("update", replacement)
        self.assertEqual(rejected.returncode, 2, rejected.stdout)
        self.assertEqual(
            pcb.ISSUE_BASIS_CONFLICT,
            json.loads(rejected.stdout)["error"]["code"],
        )
        with open(archive, "rb") as handle:
            self.assertEqual(handle.read(), archive_before)
        replay = self.close(february, state=self.state, out=feb_out)
        self.assertEqual(replay.returncode, 0, replay.stderr)
        self.assertEqual(self.result(feb_out), first_result)

    # Problem 6: concurrent first writers to the same fresh --out must not
    # overwrite each other; exactly one atomically claims the directory.
    def test_concurrent_other_ledger_cannot_overwrite_new_output(self):
        out = os.path.join(self.tmp, "race-out")
        script = os.path.join(support.SCRIPTS, "profit_close.py")
        for round_index in range(2):
            directory = os.path.join(self.tmp, "race-%d" % round_index)
            os.makedirs(directory)
            documents = []
            for label, ledger in (("a", LEDGER), ("b", "other-race-ledger")):
                document = make_document(ledger=ledger)
                path = os.path.join(directory, label + ".json")
                with open(path, "w", encoding="utf-8") as handle:
                    json.dump(document, handle, ensure_ascii=False)
                documents.append(
                    (
                        label,
                        document,
                        path,
                        [
                            sys.executable,
                            "-I",
                            "-B",
                            "-S",
                            script,
                            "close",
                            "--period",
                            document["periodId"],
                            "--input",
                            path,
                            "--state",
                            self.state,
                            "--save-basis",
                            "--out",
                            out,
                        ],
                    )
                )
            processes = [
                subprocess.Popen(
                    command,
                    cwd=self.unrelated,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                for _label, _doc, _path, command in documents
            ]
            outputs = [process.communicate() for process in processes]
            codes = sorted(process.returncode for process in processes)
            self.assertEqual([0, 2], codes, outputs)
            winners = [
                documents[index][1]
                for index, process in enumerate(processes)
                if process.returncode == 0
            ]
            losers = [
                index
                for index, process in enumerate(processes)
                if process.returncode != 0
            ]
            self.assertEqual(1, len(winners))
            self.assertEqual(
                pcb.ISSUE_OUTPUT_OWNERSHIP,
                json.loads(outputs[losers[0]][0])["error"]["code"],
            )
            result = self.result(out)
            self.assertEqual(winners[0]["ledgerId"], result["ledgerId"])
            with open(
                os.path.join(out, "vouchers.json"), "r", encoding="utf-8"
            ) as handle:
                vouchers = json.load(handle)
            self.assertTrue(vouchers)
            for voucher in vouchers:
                self.assertEqual(winners[0]["ledgerId"], voucher["ledgerId"])
            # Clear the race directory for the next round.
            shutil.rmtree(out)


class R3RcRegressionTest(BatchTestCase):
    """Regressions for the R3 independent-verification RC findings."""

    def second_month_document(self, balances=None, **overrides):
        document = {
            "schemaVersion": pcb.DOCUMENT_VERSION,
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2027-01",
            "balances": (
                copy.deepcopy(BALANCES_SECOND_MONTH)
                if balances is None
                else balances
            ),
        }
        document.update(overrides)
        return document

    # RC1: with a real last digit on both legs the profit net must cancel.
    def test_wide_scale_both_legs_profit_cancels_exactly(self):
        document = make_document(
            policy={"scale": 30, "rounding": "HALF_UP"}
        )
        for row in document["balances"]:
            if row["accountCode"] == "6401":
                row["amount"] = "400." + "0" * 29 + "1"
            elif row["accountCode"] == "6001":
                row["amount"] = "1000." + "0" * 29 + "1"
        completed = self.close(document)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result()
        self.assertEqual("computed", result["status"])
        self.assertEqual(
            "700." + "0" * 30, result["totals"]["profitNetChange"]
        )
        with localcontext() as ctx:
            ctx.prec = 100
            profit = [
                entry
                for voucher in result["candidateVouchers"]
                for entry in voucher["entries"]
                if entry["accountCode"] == PROFIT
            ]
            credit = sum(
                Decimal(entry["amount"])
                for entry in profit
                if entry["side"] == "credit"
            )
            debit = sum(
                Decimal(entry["amount"])
                for entry in profit
                if entry["side"] == "debit"
            )
            self.assertEqual(credit - debit, Decimal("700"))
            self.assertEqual(
                Decimal(result["totals"]["profitNetChange"]), credit - debit
            )

    # RC2: with a saved basis, a new chart P&L account absent from the table must
    # also block.
    def test_saved_state_new_chart_pl_account_missing_blocks(self):
        self.assertEqual(
            self.close(make_document(), state=self.state, save_basis=True).returncode,
            0,
        )
        document = self.second_month_document()
        document["accounts"] = [{"code": "6011", "category": "revenue"}]
        out = os.path.join(self.tmp, "out-new-chart")
        completed = self.close(document, state=self.state, out=out)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result(out)
        self.assertEqual("blocked", result["status"])
        self.assertEqual("classification_incomplete", result["voucherStatus"])
        self.assertIn(
            "6011",
            {item["accountCode"] for item in result["unclassifiedAccounts"]},
        )
        self.assertEqual([], result["candidateVouchers"])

    # RC3: a first run that legitimately ignores an unclassified zero-balance
    # chart row must replay the same command successfully.
    def test_unclassified_zero_balance_chart_row_replays_idempotently(self):
        document = make_document()
        document["accounts"].append(
            {"code": "7777", "name": "零余额科目，类别未知"}
        )
        document["balances"].append(
            {"accountCode": "7777", "side": "credit", "amount": "0.00"}
        )
        first = self.close(document, state=self.state, save_basis=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual("computed", self.result()["status"])
        replay = self.close(document, state=self.state, save_basis=True)
        self.assertEqual(replay.returncode, 0, replay.stdout + replay.stderr)
        self.assertEqual("computed", self.result()["status"])

    # RC4: same-owner concurrent writers must leave a self-consistent result and
    # voucher set (the output lock serializes the whole publication).
    def test_same_owner_concurrent_runs_publish_consistently(self):
        out = os.path.join(self.tmp, "same-owner-race")
        script = os.path.join(support.SCRIPTS, "profit_close.py")
        computed_path = self.write_json("race-a.json", make_document())
        blocked_path = self.write_json(
            "race-b.json", make_document(periodStatus="closed")
        )
        hook = (
            "import runpy, sys\n"
            "def hook(event, args):\n"
            "    if event == 'os.rename' and str(args[1]).endswith('/vouchers.json'):\n"
            "        print('PAUSED_BEFORE_VOUCHER_PUBLISH', flush=True)\n"
            "        sys.stdin.readline()\n"
            "sys.addaudithook(hook)\n"
            "script, *rest = sys.argv[1:]\n"
            "sys.argv = [script, *rest]\n"
            "runpy.run_path(script, run_name='__main__')\n"
        )
        base = [
            sys.executable,
            "-I",
            "-B",
            "-S",
            script,
            "close",
            "--period",
            "2026-12",
            "--out",
            out,
        ]
        a_command = (
            [sys.executable, "-I", "-B", "-S", "-c", hook, script]
            + base[5:]
            + ["--input", computed_path]
        )
        b_command = base + ["--input", blocked_path]
        with subprocess.Popen(
            a_command,
            cwd=self.unrelated,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ) as a:
            marker = a.stdout.readline()
            self.assertEqual("PAUSED_BEFORE_VOUCHER_PUBLISH", marker.strip())
            b = subprocess.Popen(
                b_command,
                cwd=self.unrelated,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            # B must wait for A's output lock instead of interleaving files.
            a_stdout, a_stderr = a.communicate("\n", timeout=30)
            b_stdout, b_stderr = b.communicate(timeout=30)
        self.assertEqual(0, a.returncode, a_stdout + a_stderr)
        self.assertEqual(0, b.returncode, b_stdout + b_stderr)
        result = self.result(out)
        voucher_path = os.path.join(out, "vouchers.json")
        if result["status"] == "blocked":
            self.assertEqual([], result["candidateVouchers"])
            self.assertFalse(os.path.isfile(voucher_path))
        else:
            self.assertEqual("computed", result["status"])
            self.assertTrue(os.path.isfile(voucher_path))
            with open(voucher_path, "r", encoding="utf-8") as handle:
                self.assertEqual(
                    result["candidateVouchers"], json.load(handle)
                )

    # RC5: an entry rejection before state validation must not claim --out.
    def test_rejected_invalid_state_leaves_output_untouched(self):
        out = os.path.join(self.tmp, "rejected-out")
        path = self.write_json("rejected.json", make_document())
        completed = self.run_cli(
            "close",
            "--period",
            "2026-12",
            "--input",
            path,
            "--save-basis",
            "--state",
            os.path.join(support.ROOT, "build", "forbidden-state"),
            "--out",
            out,
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual(
            pcb.ISSUE_STATE_LAYOUT,
            json.loads(completed.stdout)["error"]["code"],
        )
        self.assertFalse(os.path.exists(out))
        # A valid writer may then use the still-empty directory.
        other = make_document(ledger="other-after-rejection")
        valid = self.close(other, out=out)
        self.assertEqual(valid.returncode, 0, valid.stderr)
        self.assertEqual("computed", self.result(out)["status"])

    # RC6: reversed input rows must not mislabel the disabled account.
    def test_reversed_balances_discloses_the_right_account(self):
        document = make_document()
        document["balances"].reverse()
        for spec in document["accounts"]:
            if spec["code"] == "1001":
                spec["enabled"] = False
        original_index = next(
            index
            for index, row in enumerate(document["balances"])
            if row["accountCode"] == "1001"
        )
        completed = self.close(document)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result()
        self.assertEqual("blocked", result["status"])
        disabled = [
            issue
            for issue in result["blockingIssues"]
            if issue["code"] == pcb.pc.ISSUE_ACCOUNT_DISABLED
        ]
        self.assertEqual(1, len(disabled))
        self.assertEqual("1001", disabled[0].get("accountCode"))
        self.assertEqual(
            "/document/balances/%d/accountCode" % original_index,
            disabled[0]["path"],
        )


class R4RcRegressionTest(BatchTestCase):
    """Regressions for the R4 independent-verification RC findings."""

    def basis_path(self):
        return os.path.join(
            self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME, pcb.BASIS_NAME
        )

    def run_basis(self, action, document, out=None):
        path = self.write_json(
            "basis-%d.json" % len(os.listdir(self.tmp)), document
        )
        args = ["basis", "--action", action, "--state", self.state, "--input", path]
        if out is not None:
            args.extend(["--out", out])
        return self.run_cli(*args)

    def second_month_document(self, balances=None, **overrides):
        document = {
            "schemaVersion": pcb.DOCUMENT_VERSION,
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2027-01",
            "balances": (
                copy.deepcopy(BALANCES_SECOND_MONTH)
                if balances is None
                else balances
            ),
        }
        document.update(overrides)
        return document

    # 1: an exit-2 aggregate rejection must not touch --out at all.
    def test_aggregate_rejection_leaves_output_untouched(self):
        large = "9" * 2048
        balances = [
            {"accountCode": "1001", "side": "debit", "amount": large},
            {"accountCode": "4103", "side": "debit", "amount": large},
            {"accountCode": "6001", "side": "credit", "amount": large},
            {"accountCode": "6051", "side": "credit", "amount": large},
            {"accountCode": "6401", "side": "debit", "amount": "0"},
            {"accountCode": "6601", "side": "debit", "amount": "0"},
            {"accountCode": "6602", "side": "debit", "amount": "0"},
        ]
        out = os.path.join(self.tmp, "range-out")
        completed = self.close(
            make_document(
                balances=balances,
                policy={"scale": 0, "rounding": "HALF_UP"},
            ),
            out=out,
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertIn("EFS_AMOUNT_RANGE", completed.stdout)
        self.assertFalse(os.path.exists(out))
        other = make_document(ledger="other-after-range")
        valid = self.close(other, out=out)
        self.assertEqual(valid.returncode, 0, valid.stderr)
        self.assertEqual("computed", self.result(out)["status"])

    # 1: an owner-only legacy layout must be rejected read-only (no new lock).
    def test_marker_only_foreign_output_is_rejected_without_new_lock(self):
        self.assertEqual(self.close(make_document(), out=self.out).returncode, 0)
        owner_path = os.path.join(self.out, pcb.OUTPUT_CLAIM_NAME)
        with open(owner_path, "rb") as handle:
            owner_before = handle.read()
        for name in (
            "profit-close-batch-result.json",
            "summary.md",
            "details.csv",
            "vouchers.json",
            "voucher.json",
            pcb.OUTPUT_LOCK_NAME,
        ):
            path = os.path.join(self.out, name)
            if os.path.isfile(path):
                os.remove(path)
        other = make_document(ledger="other-marker-only")
        completed = self.close(other, out=self.out)
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual(
            pcb.ISSUE_OUTPUT_OWNERSHIP,
            json.loads(completed.stdout)["error"]["code"],
        )
        self.assertFalse(
            os.path.isfile(os.path.join(self.out, pcb.OUTPUT_LOCK_NAME))
        )
        with open(owner_path, "rb") as handle:
            self.assertEqual(handle.read(), owner_before)

    # 2a: a first/stateless close with a future effectivePeriod is rejected
    # consistently on replay.
    def test_future_effective_period_rejected_on_first_and_replay(self):
        document = make_document(effectivePeriod="2027-01")
        stateless = self.close(document)
        self.assertEqual(stateless.returncode, 2, stateless.stdout)
        self.assertEqual(
            pcb.ISSUE_BASIS_NOT_EFFECTIVE,
            json.loads(stateless.stdout)["error"]["code"],
        )
        first = self.close(document, state=self.state, save_basis=True)
        self.assertEqual(first.returncode, 2, first.stdout)
        self.assertFalse(os.path.isfile(self.basis_path()))
        replay = self.close(document, state=self.state, save_basis=True)
        self.assertEqual(replay.returncode, 2, replay.stdout)
        self.assertEqual(
            pcb.ISSUE_BASIS_NOT_EFFECTIVE,
            json.loads(replay.stdout)["error"]["code"],
        )

    # 2b: appending a backdated version that would rewrite an archived month is
    # rejected and the archive keeps its bytes.
    def test_backdated_version_cannot_rewrite_archived_month(self):
        self.assertEqual(
            self.close(make_document(), state=self.state, save_basis=True).returncode,
            0,
        )
        february = self.second_month_document(periodId="2027-02")
        feb_out = os.path.join(self.tmp, "out-feb")
        first = self.close(february, state=self.state, out=feb_out)
        self.assertEqual(first.returncode, 0, first.stderr)
        first_result = self.result(feb_out)
        self.assertEqual("computed", first_result["status"])
        archive = os.path.join(
            self.state,
            COMPANY,
            LEDGER,
            pcb.STATE_DIRNAME,
            pcb.RUNS_DIRNAME,
            "2027-02.json",
        )
        with open(archive, "rb") as handle:
            archive_before = handle.read()
        backdated = {
            "schemaVersion": pcb.DOCUMENT_VERSION,
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2027-01",
            "effectivePeriod": "2027-01",
            "accounts": [{"code": "6602", "category": "balanceSheet"}],
        }
        rejected = self.run_basis("update", backdated)
        self.assertEqual(rejected.returncode, 2, rejected.stdout)
        self.assertEqual(
            pcb.ISSUE_BASIS_CONFLICT,
            json.loads(rejected.stdout)["error"]["code"],
        )
        with open(archive, "rb") as handle:
            self.assertEqual(handle.read(), archive_before)
        replay = self.close(february, state=self.state, out=feb_out)
        self.assertEqual(replay.returncode, 0, replay.stderr)
        self.assertEqual(self.result(feb_out), first_result)

    # 3: a fallback lock left by a killed process is recoverable.
    def test_fallback_lock_recovers_after_killed_holder(self):
        out = os.path.join(self.tmp, "fallback-out")
        script = os.path.join(support.SCRIPTS, "profit_close.py")
        path = self.write_json("fallback-input.json", make_document())
        wrapper = (
            "import runpy, sys\n"
            "sys.modules['fcntl'] = None\n"
            "mode, script, *rest = sys.argv[1:]\n"
            "def hook(event, args):\n"
            "    if mode == 'pause' and event == 'os.link' and "
            "str(args[1]).endswith('.profit-close-output-owner.json'):\n"
            "        print('EXCL_READY', flush=True)\n"
            "        sys.stdin.readline()\n"
            "sys.addaudithook(hook)\n"
            "sys.argv = [script, *rest]\n"
            "runpy.run_path(script, run_name='__main__')\n"
        )
        base = [
            sys.executable,
            "-I",
            "-B",
            "-S",
            "-c",
            wrapper,
            "pause",
            script,
            "close",
            "--period",
            "2026-12",
            "--input",
            path,
            "--out",
            out,
        ]
        process = subprocess.Popen(
            base,
            cwd=self.unrelated,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            marker = process.stdout.readline()
            self.assertEqual("EXCL_READY", marker.strip())
        finally:
            process.kill()
            process.communicate(timeout=10)
        retry = subprocess.run(
            base[:6] + ["go"] + base[7:],
            cwd=self.unrelated,
            capture_output=True,
            text=True,
            timeout=40,
        )
        self.assertEqual(retry.returncode, 0, retry.stdout + retry.stderr)
        self.assertEqual("computed", self.result(out)["status"])

    # 4: reversed accounts[] must disclose the original chart row.
    def test_reversed_accounts_discloses_the_right_row(self):
        self.assertEqual(
            self.close(make_document(), state=self.state, save_basis=True).returncode,
            0,
        )
        accounts = copy.deepcopy(ACCOUNTS)
        accounts.reverse()
        for spec in accounts:
            if spec["code"] == "1001":
                spec["enabled"] = False
        original_index = next(
            index
            for index, spec in enumerate(accounts)
            if spec["code"] == "1001"
        )
        document = self.second_month_document(accounts=accounts)
        out = os.path.join(self.tmp, "out-reversed-accounts")
        completed = self.close(document, state=self.state, out=out)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result(out)
        self.assertEqual("blocked", result["status"])
        disabled = [
            issue
            for issue in result["blockingIssues"]
            if issue["code"] == pcb.pc.ISSUE_ACCOUNT_DISABLED
        ]
        self.assertEqual(1, len(disabled))
        self.assertEqual("1001", disabled[0].get("accountCode"))
        self.assertEqual(
            "/document/accounts/%d/enabled" % original_index,
            disabled[0]["path"],
        )


class R5RcRegressionTest(BatchTestCase):
    """Regressions for the R5 independent-verification RC findings."""

    def basis_path(self):
        return os.path.join(
            self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME, pcb.BASIS_NAME
        )

    def run_basis(self, action, document, out=None):
        path = self.write_json(
            "basis-%d.json" % len(os.listdir(self.tmp)), document
        )
        args = ["basis", "--action", action, "--state", self.state, "--input", path]
        if out is not None:
            args.extend(["--out", out])
        return self.run_cli(*args)

    # RC1: a profit account absent from the chart must not be synthesized.
    def test_unknown_profit_account_rejected_without_basis(self):
        document = make_document(profit="999999")
        out = os.path.join(self.tmp, "out-unknown-profit")
        completed = self.close(
            document, state=self.state, out=out, save_basis=True
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual(
            pcb.pc.ISSUE_PROFIT_ACCOUNT_INVALID,
            json.loads(completed.stdout)["error"]["code"],
        )
        self.assertFalse(os.path.isfile(self.basis_path()))
        self.assertFalse(os.path.exists(out))

    def test_basis_update_unknown_profit_account_rejected(self):
        self.assertEqual(
            self.close(make_document(), state=self.state, save_basis=True).returncode,
            0,
        )
        document = {
            "schemaVersion": pcb.DOCUMENT_VERSION,
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2027-01",
            "effectivePeriod": "2027-01",
            "profitAccountCode": "999999",
        }
        completed = self.run_basis("update", document)
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual(
            pcb.pc.ISSUE_PROFIT_ACCOUNT_INVALID,
            json.loads(completed.stdout)["error"]["code"],
        )

    # RC2: a publish failure must preserve the previous result/vouchers/archive.
    def test_publish_failure_preserves_output_and_archive(self):
        first = self.close(make_document(), state=self.state, out=self.out, save_basis=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        result_path = os.path.join(self.out, "profit-close-batch-result.json")
        vouchers_path = os.path.join(self.out, "vouchers.json")
        with open(result_path, "rb") as handle:
            result_before = handle.read()
        with open(vouchers_path, "rb") as handle:
            vouchers_before = handle.read()
        archive = os.path.join(
            self.state,
            COMPANY,
            LEDGER,
            pcb.STATE_DIRNAME,
            pcb.RUNS_DIRNAME,
            "2026-12.json",
        )
        with open(archive, "rb") as handle:
            archive_before = handle.read()
        summary_path = os.path.join(self.out, "summary.md")
        os.remove(summary_path)
        os.mkdir(summary_path)
        blocked = self.close(
            make_document(periodStatus="closed"), state=self.state, out=self.out
        )
        self.assertEqual(blocked.returncode, 2, blocked.stdout)
        self.assertEqual("EFS_IO_ERROR", json.loads(blocked.stdout)["error"]["code"])
        with open(result_path, "rb") as handle:
            self.assertEqual(handle.read(), result_before)
        with open(vouchers_path, "rb") as handle:
            self.assertEqual(handle.read(), vouchers_before)
        with open(archive, "rb") as handle:
            self.assertEqual(handle.read(), archive_before)
        self.assertTrue(os.path.isdir(summary_path))

    # RC3: sharing --state and --out on a rejecting input leaves nothing.
    def test_shared_state_out_rejection_leaves_nothing(self):
        large = "9" * 2048
        balances = [
            {"accountCode": "1001", "side": "debit", "amount": large},
            {"accountCode": "4103", "side": "debit", "amount": large},
            {"accountCode": "6001", "side": "credit", "amount": large},
            {"accountCode": "6051", "side": "credit", "amount": large},
            {"accountCode": "6401", "side": "debit", "amount": "0"},
            {"accountCode": "6601", "side": "debit", "amount": "0"},
            {"accountCode": "6602", "side": "debit", "amount": "0"},
        ]
        shared = os.path.join(self.tmp, "shared-state-out")
        path = self.write_json(
            "shared.json",
            make_document(
                balances=balances,
                policy={"scale": 0, "rounding": "HALF_UP"},
            ),
        )
        completed = self.run_cli(
            "close",
            "--period",
            "2026-12",
            "--input",
            path,
            "--save-basis",
            "--state",
            shared,
            "--out",
            shared,
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertIn("EFS_AMOUNT_RANGE", completed.stdout)
        self.assertFalse(os.path.exists(shared))

    # RC3: malformed owner/result JSON must be a clear ownership rejection.
    def test_malformed_owner_and_result_rejected(self):
        os.makedirs(self.out)
        owner_path = os.path.join(self.out, pcb.OUTPUT_CLAIM_NAME)
        with open(owner_path, "w", encoding="utf-8") as handle:
            handle.write("[]\n")
        completed = self.close(make_document(), out=self.out)
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual(
            pcb.ISSUE_OUTPUT_OWNERSHIP,
            json.loads(completed.stdout)["error"]["code"],
        )
        os.remove(owner_path)
        result_path = os.path.join(self.out, "profit-close-batch-result.json")
        with open(result_path, "w", encoding="utf-8") as handle:
            handle.write("[]\n")
        completed = self.close(make_document(), out=self.out)
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual(
            pcb.ISSUE_OUTPUT_OWNERSHIP,
            json.loads(completed.stdout)["error"]["code"],
        )

    # RC4: a stale fallback state lock from a dead process is recovered.
    def test_state_fallback_stale_marker_recovered(self):
        state_dir = os.path.join(
            self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME
        )
        os.makedirs(state_dir)
        marker = os.path.join(state_dir, ".lock.excl")
        with open(marker, "w", encoding="utf-8") as handle:
            json.dump(
                {"pid": 999999, "token": "stale", "createdAt": 0}, handle
            )
        script = os.path.join(support.SCRIPTS, "profit_close.py")
        path = self.write_json("state-fallback.json", make_document())
        wrapper = (
            "import runpy, sys\n"
            "sys.modules['fcntl'] = None\n"
            "script, *rest = sys.argv[1:]\n"
            "sys.argv = [script, *rest]\n"
            "runpy.run_path(script, run_name='__main__')\n"
        )
        completed = subprocess.run(
            [sys.executable, "-I", "-B", "-S", "-c", wrapper, script,
             "close", "--period", "2026-12", "--input", path,
             "--save-basis", "--state", self.state, "--out", self.out],
            cwd=self.unrelated,
            capture_output=True,
            text=True,
            timeout=40,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual("computed", self.result()["status"])

    # RC4: the fcntl lock file is persistent and not unlinked by a later run.
    def test_output_lock_file_is_persistent(self):
        out = os.path.join(self.tmp, "persistent-lock-out")
        first = self.close(make_document(), out=out)
        self.assertEqual(first.returncode, 0, first.stderr)
        lock_path = os.path.join(out, pcb.OUTPUT_LOCK_NAME)
        self.assertTrue(os.path.isfile(lock_path))
        second = self.close(make_document(), out=out)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertTrue(os.path.isfile(lock_path))


class R6RcRegressionTest(BatchTestCase):
    """Regressions for the R6 independent-verification RC findings."""

    def basis_path(self):
        return os.path.join(
            self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME, pcb.BASIS_NAME
        )

    def run_basis(self, action, document):
        path = self.write_json(
            "basis-%d.json" % len(os.listdir(self.tmp)), document
        )
        return self.run_cli(
            "basis", "--action", action, "--state", self.state, "--input", path
        )

    # RC1: disabled/non-postable profit accounts are rejected by basis init.
    def test_basis_init_rejects_disabled_profit_account(self):
        document = make_document()
        for spec in document["accounts"]:
            if spec["code"] == PROFIT:
                spec["enabled"] = False
        completed = self.run_basis("init", document)
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual(
            pcb.pc.ISSUE_PROFIT_ACCOUNT_INVALID,
            json.loads(completed.stdout)["error"]["code"],
        )
        self.assertFalse(os.path.isfile(self.basis_path()))

    def test_basis_init_unknown_profit_leaves_no_state_files(self):
        document = make_document(profit="999999")
        completed = self.run_basis("init", document)
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertFalse(os.path.exists(self.state))

    # RC1: balance-row categories cannot substitute for explicit profit config.
    def test_row_only_profit_configuration_is_rejected(self):
        document = make_document()
        for spec in document["accounts"]:
            if spec.get("category") is not None:
                for row in document["balances"]:
                    if row["accountCode"] == spec["code"]:
                        row["category"] = spec["category"]
        document["accounts"] = []
        out = os.path.join(self.tmp, "out-row-only")
        completed = self.close(document, out=out)
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual(
            pcb.pc.ISSUE_PROFIT_ACCOUNT_INVALID,
            json.loads(completed.stdout)["error"]["code"],
        )
        self.assertFalse(os.path.exists(out))

    # RC2: an immutable target is rejected before anything is replaced.
    def test_immutable_target_preserves_output_and_archive(self):
        if not hasattr(os, "chflags"):
            self.skipTest("chflags is not available on this platform")
        first = self.close(make_document(), state=self.state, out=self.out, save_basis=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        result_path = os.path.join(self.out, "profit-close-batch-result.json")
        vouchers_path = os.path.join(self.out, "vouchers.json")
        summary_path = os.path.join(self.out, "summary.md")
        with open(result_path, "rb") as handle:
            result_before = handle.read()
        with open(vouchers_path, "rb") as handle:
            vouchers_before = handle.read()
        archive = os.path.join(
            self.state,
            COMPANY,
            LEDGER,
            pcb.STATE_DIRNAME,
            pcb.RUNS_DIRNAME,
            "2026-12.json",
        )
        with open(archive, "rb") as handle:
            archive_before = handle.read()
        flags = os.stat(summary_path).st_flags | 0x00000002  # UF_IMMUTABLE
        os.chflags(summary_path, flags)
        self.addCleanup(lambda: os.chflags(summary_path, 0))

        completed = self.close(
            make_document(periodStatus="closed"), state=self.state, out=self.out
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual("EFS_IO_ERROR", json.loads(completed.stdout)["error"]["code"])
        with open(result_path, "rb") as handle:
            self.assertEqual(handle.read(), result_before)
        with open(vouchers_path, "rb") as handle:
            self.assertEqual(handle.read(), vouchers_before)
        with open(archive, "rb") as handle:
            self.assertEqual(handle.read(), archive_before)

    # RC2: a publish preflight failure must not persist a first basis.
    def test_publish_preflight_failure_writes_no_basis(self):
        out = os.path.join(self.tmp, "preflight-out")
        os.makedirs(out)
        os.mkdir(os.path.join(out, "summary.md"))
        completed = self.close(
            make_document(), state=self.state, out=out, save_basis=True
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual("EFS_IO_ERROR", json.loads(completed.stdout)["error"]["code"])
        self.assertFalse(os.path.isfile(self.basis_path()))

    # RC3: an owner path that is a directory is rejected without creating locks.
    def test_owner_directory_rejection_creates_no_locks(self):
        os.makedirs(self.state)
        out = os.path.join(self.tmp, "owner-dir-out")
        os.makedirs(out)
        os.mkdir(os.path.join(out, pcb.OUTPUT_CLAIM_NAME))
        completed = self.close(
            make_document(), state=self.state, out=out, save_basis=True
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual(
            pcb.ISSUE_OUTPUT_OWNERSHIP,
            json.loads(completed.stdout)["error"]["code"],
        )
        self.assertFalse(
            os.path.exists(os.path.join(out, pcb.OUTPUT_LOCK_NAME))
        )
        state_dir = os.path.join(
            self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME
        )
        self.assertFalse(os.path.isfile(os.path.join(state_dir, ".lock")))

    # RC4: an empty fallback marker directory (crash before publish) recovers.
    def test_fallback_empty_marker_directory_recovers(self):
        state_dir = os.path.join(
            self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME
        )
        os.makedirs(state_dir)
        marker = os.path.join(state_dir, ".lock.excl")
        os.mkdir(marker)
        script = os.path.join(support.SCRIPTS, "profit_close.py")
        path = self.write_json("empty-marker.json", make_document())
        wrapper = (
            "import runpy, sys\n"
            "sys.modules['fcntl'] = None\n"
            "script, *rest = sys.argv[1:]\n"
            "sys.argv = [script, *rest]\n"
            "runpy.run_path(script, run_name='__main__')\n"
        )
        completed = subprocess.run(
            [sys.executable, "-I", "-B", "-S", "-c", wrapper, script,
             "close", "--period", "2026-12", "--input", path,
             "--save-basis", "--state", self.state, "--out", self.out],
            cwd=self.unrelated,
            capture_output=True,
            text=True,
            timeout=40,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)


class R7RcRegressionTest(BatchTestCase):
    """Regressions for the R7 independent-verification RC findings."""

    def basis_path(self):
        return os.path.join(
            self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME, pcb.BASIS_NAME
        )

    def state_dir(self):
        return os.path.join(self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME)

    def run_basis(self, action, document, out=None):
        path = self.write_json(
            "basis-%d.json" % len(os.listdir(self.tmp)), document
        )
        args = ["basis", "--action", action, "--state", self.state, "--input", path]
        if out is not None:
            args.extend(["--out", out])
        return self.run_cli(*args)

    def second_month_document(self, **overrides):
        document = {
            "schemaVersion": pcb.DOCUMENT_VERSION,
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2027-01",
            "balances": copy.deepcopy(BALANCES_SECOND_MONTH),
        }
        document.update(overrides)
        return document

    # RC1: a balance-row-derived account can never be promoted to profit target.
    def test_row_provenance_profit_update_rejected(self):
        document = make_document()
        categories = {spec["code"]: spec["category"] for spec in document["accounts"]}
        document["accounts"] = [
            spec for spec in document["accounts"] if spec["code"] == PROFIT
        ]
        for row in document["balances"]:
            row["category"] = categories[row["accountCode"]]
        self.assertEqual(self.run_basis("init", document).returncode, 0)
        with open(self.basis_path(), "rb") as handle:
            basis_before = handle.read()
        with open(self.basis_path(), "r", encoding="utf-8") as handle:
            stored = json.load(handle)
        by_code = {
            spec["code"]: spec for spec in stored["versions"][0]["accounts"]
        }
        self.assertEqual("explicit", by_code[PROFIT]["source"])
        self.assertEqual("balanceRow", by_code["1001"]["source"])
        update = {
            "schemaVersion": pcb.DOCUMENT_VERSION,
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2027-01",
            "effectivePeriod": "2027-01",
            "profitAccountCode": "1001",
        }
        rejected = self.run_basis("update", update)
        self.assertEqual(rejected.returncode, 2, rejected.stdout)
        self.assertEqual(
            pcb.pc.ISSUE_PROFIT_ACCOUNT_INVALID,
            json.loads(rejected.stdout)["error"]["code"],
        )
        with open(self.basis_path(), "rb") as handle:
            self.assertEqual(handle.read(), basis_before)
        out = os.path.join(self.tmp, "out-provenance")
        completed = self.close(self.second_month_document(), state=self.state, out=out)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result(out)
        self.assertEqual("computed", result["status"])
        self.assertTrue(
            all(
                any(
                    entry["accountCode"] == PROFIT
                    for entry in voucher["entries"]
                )
                for voucher in result["candidateVouchers"]
            )
        )

    # RC2b: a failing basis --out rolls back the state and stays controlled.
    def test_basis_out_failure_rolls_back_basis(self):
        out = os.path.join(self.tmp, "basis-out")
        os.makedirs(out)
        os.mkdir(os.path.join(out, "basis-update-result.json"))
        completed = self.run_basis("init", make_document(), out=out)
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual("EFS_IO_ERROR", json.loads(completed.stdout)["error"]["code"])
        self.assertFalse(os.path.isfile(self.basis_path()))

    # RC2a: archive failure preserves a symlinked voucher file layout.
    def test_archive_failure_preserves_symlink_layout(self):
        if not hasattr(os, "chflags"):
            self.skipTest("chflags is not available on this platform")
        first = self.close(make_document(), state=self.state, out=self.out, save_basis=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        vouchers_path = os.path.join(self.out, "vouchers.json")
        original = os.path.join(self.tmp, "original-vouchers.json")
        os.replace(vouchers_path, original)
        os.symlink(original, vouchers_path)
        archive = os.path.join(self.state_dir(), "runs", "2026-12.json")
        with open(archive, "rb") as handle:
            archive_before = handle.read()
        flags = os.stat(archive).st_flags | 0x00000002
        os.chflags(archive, flags)
        self.addCleanup(lambda: os.chflags(archive, 0))
        result_path = os.path.join(self.out, "profit-close-batch-result.json")
        with open(result_path, "rb") as handle:
            result_before = handle.read()
        completed = self.close(
            make_document(periodStatus="closed"), state=self.state, out=self.out
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual("EFS_IO_ERROR", json.loads(completed.stdout)["error"]["code"])
        self.assertTrue(os.path.islink(vouchers_path))
        with open(vouchers_path, "rb") as handle:
            with open(original, "rb") as expected:
                self.assertEqual(handle.read(), expected.read())
        with open(result_path, "rb") as handle:
            self.assertEqual(handle.read(), result_before)
        with open(archive, "rb") as handle:
            self.assertEqual(handle.read(), archive_before)

    # RC3a: an archive target that is a directory is rejected before any lock.
    def test_archive_directory_leaves_no_locks(self):
        run_dir = os.path.join(self.state_dir(), "runs", "2026-12.json")
        os.makedirs(run_dir)
        out = os.path.join(self.tmp, "out-archive-dir")
        completed = self.close(
            make_document(), state=self.state, out=out, save_basis=True
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual("EFS_IO_ERROR", json.loads(completed.stdout)["error"]["code"])
        self.assertFalse(os.path.isfile(os.path.join(self.state_dir(), ".lock")))
        self.assertFalse(os.path.exists(out))

    # RC3b: inherited disabled profit is rejected before creating a state lock.
    def test_inherited_disabled_profit_rejected_without_new_lock(self):
        self.assertEqual(self.run_basis("init", make_document()).returncode, 0)
        lock_path = os.path.join(self.state_dir(), ".lock")
        if os.path.isfile(lock_path):
            os.remove(lock_path)
        with open(self.basis_path(), "rb") as handle:
            basis_before = handle.read()
        update = {
            "schemaVersion": pcb.DOCUMENT_VERSION,
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2027-04",
            "effectivePeriod": "2027-04",
            "accounts": [{"code": PROFIT, "enabled": False}],
        }
        completed = self.run_basis("update", update)
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertFalse(os.path.isfile(lock_path))
        with open(self.basis_path(), "rb") as handle:
            self.assertEqual(handle.read(), basis_before)

    # RC4: kernel fallback is mutually exclusive and auto-released on kill.
    def test_kernel_fallback_released_on_kill(self):
        out = os.path.join(self.tmp, "kernel-fallback-out")
        script = os.path.join(support.SCRIPTS, "profit_close.py")
        path = self.write_json("kernel-fallback.json", make_document())
        wrapper = (
            "import runpy, sys\n"
            "sys.modules['fcntl'] = None\n"
            "mode, script, *rest = sys.argv[1:]\n"
            "def hook(event, args):\n"
            "    if mode == 'pause' and event == 'os.link' and "
            "str(args[1]).endswith('.profit-close-output-owner.json'):\n"
            "        print('LOCKED', flush=True)\n"
            "        sys.stdin.readline()\n"
            "sys.addaudithook(hook)\n"
            "sys.argv = [script, *rest]\n"
            "runpy.run_path(script, run_name='__main__')\n"
        )
        holder = subprocess.Popen(
            [sys.executable, "-I", "-B", "-S", "-c", wrapper, "pause", script,
             "close", "--period", "2026-12", "--input", path, "--out", out],
            cwd=self.unrelated, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            self.assertEqual("LOCKED", holder.stdout.readline().strip())
            waiter = subprocess.Popen(
                [sys.executable, "-I", "-B", "-S", "-c", wrapper, "go", script,
                 "close", "--period", "2026-12", "--input", path, "--out", out],
                cwd=self.unrelated, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True,
            )
            time.sleep(0.4)
            self.assertIsNone(waiter.poll())
            holder.kill()
            holder.communicate(timeout=10)
            waiter_out, waiter_err = waiter.communicate(timeout=40)
        finally:
            if holder.poll() is None:
                holder.kill()
                holder.communicate()
        self.assertEqual(0, waiter.returncode, waiter_out + waiter_err)
        self.assertEqual("computed", self.result(out)["status"])


class R8RcRegressionTest(BatchTestCase):
    """Regressions for the R8 independent-verification RC findings."""

    def basis_path(self):
        return os.path.join(
            self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME, pcb.BASIS_NAME
        )

    def state_dir(self):
        return os.path.join(self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME)

    def second_month_document(self, **overrides):
        document = {
            "schemaVersion": pcb.DOCUMENT_VERSION,
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2027-01",
            "balances": copy.deepcopy(BALANCES_SECOND_MONTH),
        }
        document.update(overrides)
        return document

    def make_legacy_basis(self):
        self.assertEqual(
            self.close(make_document(), state=self.state, out=self.out, save_basis=True).returncode,
            0,
        )
        with open(self.basis_path(), "r", encoding="utf-8") as handle:
            basis = json.load(handle)
        for version in basis["versions"]:
            for spec in version["accounts"]:
                spec.pop("source", None)
        with open(self.basis_path(), "w", encoding="utf-8") as handle:
            json.dump(basis, handle, ensure_ascii=False, indent=2)
        return basis

    # RC1: legacy accounts without source cannot be promoted to profit target.
    def test_legacy_basis_cannot_promote_row_account_to_profit(self):
        self.make_legacy_basis()
        with open(self.basis_path(), "rb") as handle:
            basis_before = handle.read()
        update = {
            "schemaVersion": pcb.DOCUMENT_VERSION,
            "companyId": COMPANY,
            "ledgerId": LEDGER,
            "currency": CURRENCY,
            "periodId": "2027-01",
            "effectivePeriod": "2027-01",
            "profitAccountCode": "1001",
        }
        path = self.write_json("legacy-update.json", update)
        completed = self.run_cli(
            "basis", "--action", "update", "--state", self.state, "--input", path
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual(
            pcb.pc.ISSUE_PROFIT_ACCOUNT_INVALID,
            json.loads(completed.stdout)["error"]["code"],
        )
        with open(self.basis_path(), "rb") as handle:
            self.assertEqual(handle.read(), basis_before)
        out = os.path.join(self.tmp, "out-legacy")
        closed = self.close(self.second_month_document(), state=self.state, out=out)
        self.assertEqual(closed.returncode, 0, closed.stderr)
        result = self.result(out)
        self.assertEqual("computed", result["status"])
        self.assertTrue(
            all(
                any(e["accountCode"] == PROFIT for e in voucher["entries"])
                for voucher in result["candidateVouchers"]
            )
        )

    # RC2: legacy basis normalization must keep replay byte-identical.
    def test_legacy_basis_replay_keeps_archive_identity(self):
        self.make_legacy_basis()
        with open(self.basis_path(), "rb") as handle:
            basis_before = handle.read()
        first = self.close(make_document(), state=self.state, out=self.out, save_basis=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        result_path = os.path.join(self.out, "profit-close-batch-result.json")
        archive = os.path.join(self.state_dir(), "runs", "2026-12.json")
        with open(result_path, "rb") as handle:
            result_before = handle.read()
        with open(archive, "rb") as handle:
            archive_before = handle.read()
        replay = self.close(make_document(), state=self.state, out=self.out, save_basis=True)
        self.assertEqual(replay.returncode, 0, replay.stderr)
        with open(result_path, "rb") as handle:
            self.assertEqual(handle.read(), result_before)
        with open(archive, "rb") as handle:
            self.assertEqual(handle.read(), archive_before)
        with open(self.basis_path(), "rb") as handle:
            self.assertEqual(handle.read(), basis_before)

    # RC3a: a runs parent that is a file is rejected before any lock/out.
    def test_runs_parent_file_leaves_no_locks(self):
        os.makedirs(self.state_dir())
        with open(os.path.join(self.state_dir(), "runs"), "w", encoding="utf-8") as handle:
            handle.write("not a directory\n")
        out = os.path.join(self.tmp, "out-runs-file")
        completed = self.close(
            make_document(), state=self.state, out=out, save_basis=True
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual("EFS_IO_ERROR", json.loads(completed.stdout)["error"]["code"])
        self.assertFalse(os.path.isfile(os.path.join(self.state_dir(), ".lock")))
        self.assertFalse(os.path.exists(out))

    # RC3b: a FIFO output target is rejected without touching it.
    def test_fifo_output_target_is_rejected_untouched(self):
        first = self.close(make_document(), state=self.state, out=self.out, save_basis=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        summary = os.path.join(self.out, "summary.md")
        os.remove(summary)
        os.mkfifo(summary)
        try:
            result_path = os.path.join(self.out, "profit-close-batch-result.json")
            with open(result_path, "rb") as handle:
                result_before = handle.read()
            completed = self.close(
                make_document(periodStatus="closed"), state=self.state, out=self.out
            )
            self.assertEqual(completed.returncode, 2, completed.stdout)
            self.assertEqual("EFS_IO_ERROR", json.loads(completed.stdout)["error"]["code"])
            info = os.stat(summary)
            self.assertTrue(stat.S_ISFIFO(info.st_mode))
            with open(result_path, "rb") as handle:
                self.assertEqual(handle.read(), result_before)
        finally:
            os.remove(summary)

    # RC3c: a basis.json directory and a file used as --out root are controlled.
    def test_basis_target_directory_and_out_root_file(self):
        os.makedirs(self.state_dir())
        os.mkdir(self.basis_path())
        completed = self.run_cli(
            "basis", "--action", "init", "--state", self.state,
            "--input", self.write_json("basis-doc.json", make_document()),
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual("EFS_IO_ERROR", json.loads(completed.stdout)["error"]["code"])
        self.assertFalse(os.path.isfile(os.path.join(self.state_dir(), ".lock")))
        out_root = os.path.join(self.tmp, "out-root-file")
        with open(out_root, "w", encoding="utf-8") as handle:
            handle.write("file\n")
        completed = self.run_cli(
            "basis", "--action", "init", "--state", os.path.join(self.tmp, "state2"),
            "--input", self.write_json("basis-doc2.json", make_document()),
            "--out", out_root,
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual("EFS_IO_ERROR", json.loads(completed.stdout)["error"]["code"])
        self.assertFalse(os.path.isdir(os.path.join(self.tmp, "state2")))

    # RC5: the inline first example in the main document must run successfully.
    def test_main_document_inline_example_runs(self):
        path = os.path.join(
            support.ROOT,
            "skills",
            "enterprise-month-end",
            "references",
            "batch-profit-close.md",
        )
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        match = re.search(r"```json\n(.*?)\n```", text, re.S)
        self.assertIsNotNone(match)
        document = json.loads(match.group(1))
        completed = self.close(document)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        result = self.result()
        self.assertEqual("computed", result["status"])
        self.assertEqual("700.00", result["totals"]["profitNetChange"])
        self.assertEqual(2, len(result["candidateVouchers"]))


class R9RcRegressionTest(BatchTestCase):
    """Regressions for the R9 independent-verification RC findings."""

    def state_dir(self):
        return os.path.join(self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME)

    def run_basis(self, action, document, out=None):
        path = self.write_json(
            "basis-%d.json" % len(os.listdir(self.tmp)), document
        )
        args = ["basis", "--action", action, "--state", self.state, "--input", path]
        if out is not None:
            args.extend(["--out", out])
        return self.run_cli(*args)

    # RC-1a: append-only output target is rejected before taking any lock.
    def test_append_only_basis_out_rejected_before_lock(self):
        if not hasattr(os, "chflags"):
            self.skipTest("chflags is not available on this platform")
        out = os.path.join(self.tmp, "append-out")
        os.makedirs(out)
        target = os.path.join(out, "basis-update-result.json")
        with open(target, "w", encoding="utf-8") as handle:
            handle.write("old\n")
        os.chflags(target, 0x00000004)  # UF_APPEND
        self.addCleanup(lambda: os.chflags(target, 0))
        completed = self.run_basis("init", make_document(), out=out)
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual("EFS_IO_ERROR", json.loads(completed.stdout)["error"]["code"])
        self.assertFalse(os.path.exists(self.state))

    # RC-1b: a lock path that is a directory is rejected before the state lock.
    def test_output_lock_directory_rejected_before_state_lock(self):
        out = os.path.join(self.tmp, "lock-dir-out")
        os.makedirs(out)
        os.mkdir(os.path.join(out, pcb.OUTPUT_LOCK_NAME))
        completed = self.close(
            make_document(), state=self.state, out=out, save_basis=True
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual("EFS_IO_ERROR", json.loads(completed.stdout)["error"]["code"])
        self.assertFalse(os.path.exists(self.state))

    # RC-2: append-only archive preflight keeps symlink/mode/xattr layout intact.
    def test_append_only_archive_preserves_output_layout(self):
        if not (hasattr(os, "chflags") and pcb._xattr_supported()):
            self.skipTest("chflags/xattrs not available")
        first = self.close(make_document(), state=self.state, out=self.out, save_basis=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        summary = os.path.join(self.out, "summary.md")
        vouchers = os.path.join(self.out, "vouchers.json")
        details = os.path.join(self.out, "details.csv")
        original = os.path.join(self.tmp, "original-vouchers.json")
        os.replace(vouchers, original)
        os.symlink(original, vouchers)
        os.chmod(details, 0o640)
        try:
            pcb._apply_xattrs(summary, {"user.efs-verifier": b"preserve-me"})
        except OSError:
            self.skipTest("user xattrs are not supported here")
        archive = os.path.join(self.state_dir(), "runs", "2026-12.json")
        with open(archive, "rb") as handle:
            archive_before = handle.read()
        os.chflags(archive, 0x00000004)  # UF_APPEND
        self.addCleanup(lambda: os.chflags(archive, 0))
        completed = self.close(
            make_document(periodStatus="closed"), state=self.state, out=self.out
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual("EFS_IO_ERROR", json.loads(completed.stdout)["error"]["code"])
        self.assertTrue(os.path.islink(vouchers))
        self.assertEqual(0o640, stat.S_IMODE(os.stat(details).st_mode))
        self.assertEqual(
            b"preserve-me",
            pcb._read_xattrs(summary).get("user.efs-verifier"),
        )
        with open(archive, "rb") as handle:
            self.assertEqual(handle.read(), archive_before)

    # RC-2: snapshot/restore preserves xattr and mode directly.
    def test_snapshot_restore_preserves_xattr_and_mode(self):
        if not pcb._xattr_supported():
            self.skipTest("xattrs not available")
        path = os.path.join(self.tmp, "xattr-file")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("old\n")
        os.chmod(path, 0o640)
        try:
            pcb._apply_xattrs(path, {"user.efs-r9": b"keep"})
        except OSError:
            self.skipTest("user xattrs are not supported here")
        snapshot = pcb._snapshot_path(path)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("new\n")
        os.chmod(path, 0o600)
        pcb._restore_path(path, snapshot)
        self.assertEqual(0o640, stat.S_IMODE(os.stat(path).st_mode))
        self.assertEqual(b"keep", pcb._read_xattrs(path).get("user.efs-r9"))
        with open(path, "r", encoding="utf-8") as handle:
            self.assertEqual("old\n", handle.read())

    # RC-3: a company/ledger symlink that resolves into the install is rejected.
    def test_nested_state_symlink_into_install_rejected(self):
        inside = tempfile.mkdtemp(prefix="efs-r9-inside-")
        self.addCleanup(shutil.rmtree, inside, True)
        os.makedirs(self.state)
        company_dir = os.path.join(self.state, COMPANY)
        os.makedirs(company_dir)
        os.symlink(inside, os.path.join(company_dir, LEDGER))
        out = os.path.join(self.tmp, "nested-out")
        completed = self.close(
            make_document(), state=self.state, out=out, save_basis=True
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertIn("PROFIT_CLOSE_STATE_LAYOUT", completed.stdout)
        self.assertFalse(os.path.exists(os.path.join(inside, "profit-close")))

    def test_module_directory_symlink_into_install_rejected(self):
        inside = tempfile.mkdtemp(prefix="efs-r9-inside-module-")
        self.addCleanup(shutil.rmtree, inside, True)
        ledger_dir = os.path.join(self.state, COMPANY, LEDGER)
        os.makedirs(ledger_dir)
        os.symlink(inside, os.path.join(ledger_dir, pcb.STATE_DIRNAME))
        completed = self.close(
            make_document(), state=self.state, out=self.out, save_basis=True
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertIn("PROFIT_CLOSE_STATE_LAYOUT", completed.stdout)
        self.assertFalse(os.listdir(inside))


class R10RcRegressionTest(BatchTestCase):
    """Regressions for the R10 independent-verification RC findings."""

    def state_dir(self):
        return os.path.join(self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME)

    def other_ledger_document(self, ledger_id):
        document = make_document()
        document["ledgerId"] = ledger_id
        return document

    # RC-1: one ledger's runs directory must not redirect into another ledger.
    def test_cross_ledger_runs_symlink_rejected(self):
        other = "ledger-verifier-b"
        self.assertEqual(
            self.close(make_document(), state=self.state, out=self.out, save_basis=True).returncode,
            0,
        )
        archive_a = os.path.join(self.state_dir(), "runs", "2026-12.json")
        with open(archive_a, "rb") as handle:
            before = handle.read()
        document_b = self.other_ledger_document(other)
        path_b = self.write_json("ledger-b.json", document_b)
        self.assertEqual(
            self.run_cli(
                "basis", "--action", "init", "--input", path_b, "--state", self.state
            ).returncode,
            0,
        )
        runs_b = os.path.join(self.state, COMPANY, other, pcb.STATE_DIRNAME, "runs")
        os.symlink(os.path.dirname(archive_a), runs_b)
        completed = self.close(document_b, state=self.state, out=os.path.join(self.tmp, "b-out"))
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertIn("PROFIT_CLOSE_STATE_LAYOUT", completed.stdout)
        with open(archive_a, "rb") as handle:
            self.assertEqual(handle.read(), before)

    # RC-1: a company link into the installation plus a ledger link back out is rejected.
    def test_company_link_into_install_then_out_rejected(self):
        cache = os.path.join(support.ROOT, ".cache")
        os.makedirs(cache, exist_ok=True)
        inside = tempfile.mkdtemp(prefix="efs-r10-inside-", dir=cache)
        outside = tempfile.mkdtemp(prefix="efs-r10-outside-")
        self.addCleanup(shutil.rmtree, inside, True)
        self.addCleanup(shutil.rmtree, outside, True)
        os.symlink(outside, os.path.join(inside, LEDGER))
        os.makedirs(self.state)
        os.symlink(inside, os.path.join(self.state, COMPANY))
        completed = self.close(
            make_document(), state=self.state, out=os.path.join(self.tmp, "bounce-out"), save_basis=True
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertIn("PROFIT_CLOSE_STATE_LAYOUT", completed.stdout)
        self.assertEqual([], os.listdir(outside))

    # RC-2a: an existing read-only output lock is rejected before state creation.
    def test_read_only_output_lock_rejected_before_state(self):
        out = os.path.join(self.tmp, "readonly-out")
        os.makedirs(out)
        lock = os.path.join(out, pcb.OUTPUT_LOCK_NAME)
        with open(lock, "w", encoding="utf-8"):
            pass
        os.chmod(lock, 0o400)
        completed = self.close(
            make_document(), state=self.state, out=out, save_basis=True
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual("EFS_IO_ERROR", json.loads(completed.stdout)["error"]["code"])
        self.assertFalse(os.path.exists(self.state))

    # RC-2b: an append-only runs parent is rejected before any publication.
    def test_append_only_runs_parent_rejected(self):
        if not hasattr(os, "chflags"):
            self.skipTest("chflags is not available")
        self.assertEqual(
            self.close(make_document(), state=self.state, out=self.out, save_basis=True).returncode,
            0,
        )
        runs = os.path.join(self.state_dir(), "runs")
        os.chflags(runs, 0x00000004)  # UF_APPEND
        self.addCleanup(lambda: os.chflags(runs, 0))
        result_path = os.path.join(self.out, "profit-close-batch-result.json")
        with open(result_path, "rb") as handle:
            before = handle.read()
        completed = self.close(
            make_document(periodStatus="closed"), state=self.state, out=self.out
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual("EFS_IO_ERROR", json.loads(completed.stdout)["error"]["code"])
        with open(result_path, "rb") as handle:
            self.assertEqual(handle.read(), before)

    # RC-2b: snapshot/restore keeps ACL text and symlink flags.
    def test_snapshot_restore_keeps_acl_and_symlink_flags(self):
        if not pcb._acl_supported():
            self.skipTest("ACL API is not available")
        summary = os.path.join(self.tmp, "acl-summary.md")
        with open(summary, "w", encoding="utf-8") as handle:
            handle.write("old\n")
        subprocess.run(
            ["/bin/chmod", "+a", "everyone allow read", summary],
            check=True,
            capture_output=True,
        )
        link = os.path.join(self.tmp, "acl-link")
        os.symlink(summary, link)
        if hasattr(os, "chflags"):
            try:
                os.chflags(link, 0x8000, follow_symlinks=False)  # UF_HIDDEN
            except (OSError, TypeError):
                pass
        snapshot = pcb._snapshot_path(summary)
        link_snapshot = pcb._snapshot_path(link)
        self.assertIsNotNone(snapshot.get("acl"))
        with open(summary, "w", encoding="utf-8") as handle:
            handle.write("new\n")
        pcb._restore_path(summary, snapshot)
        pcb._restore_path(link, link_snapshot)
        self.assertEqual(snapshot["acl"], pcb._read_acl(summary))
        with open(summary, "r", encoding="utf-8") as handle:
            self.assertEqual("old\n", handle.read())
        if hasattr(os, "chflags"):
            self.assertEqual(
                link_snapshot.get("flags", 0) & 0x8000,
                os.lstat(link).st_flags & 0x8000,
            )


class R11RcRegressionTest(BatchTestCase):
    """Regressions for the R11 independent-verification RC findings."""

    def state_dir(self):
        return os.path.join(self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME)

    def other_ledger(self, ledger_id):
        document = make_document()
        document["ledgerId"] = ledger_id
        return document

    # RC-1: a different case of the same ledger id must not reuse its files.
    def test_case_alias_ledger_is_rejected(self):
        self.assertEqual(
            self.close(make_document(), state=self.state, out=self.out, save_basis=True).returncode,
            0,
        )
        archive = os.path.join(self.state_dir(), "runs", "2026-12.json")
        with open(archive, "rb") as handle:
            before = handle.read()
        alias = LEDGER.upper()
        if alias == LEDGER:
            self.skipTest("ledger id has no case variant")
        original = os.path.join(self.state, COMPANY, LEDGER)
        candidate = os.path.join(self.state, COMPANY, alias)
        if not (os.path.exists(candidate) and os.path.samefile(candidate, original)):
            self.skipTest("case spellings are physically independent on this volume")
        document = self.other_ledger(alias)
        path = self.write_json("case-alias.json", document)
        completed = self.run_cli(
            "basis", "--action", "init", "--input", path, "--state", self.state
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertIn("PROFIT_CLOSE_STATE_IDENTITY", completed.stdout)
        completed = self.close(document, state=self.state, out=os.path.join(self.tmp, "case-out"))
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertIn("PROFIT_CLOSE_STATE_IDENTITY", completed.stdout)
        with open(archive, "rb") as handle:
            self.assertEqual(handle.read(), before)

    # RC-1: a case alias of the installation root is still inside the install.
    def test_case_alias_install_state_is_rejected(self):
        root = support.ROOT
        alias = root.upper()
        if os.path.realpath(alias) == root:
            self.skipTest("filesystem is case-sensitive")
        if not os.path.samefile(alias, root):
            self.skipTest("case spelling is a physically independent directory")
        state = os.path.join(alias, ".cache", "case-install-state")
        completed = self.close(make_document(), state=state, out=os.path.join(self.tmp, "case-install-out"))
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertIn("EFS_IO_ERROR", completed.stdout)
        self.assertFalse(os.path.exists(state))

    # RC-2: symlink ACL is captured and restored.
    def test_snapshot_restore_keeps_link_acl(self):
        if not pcb._acl_supported():
            self.skipTest("ACL API is not available")
        target = os.path.join(self.tmp, "link-target")
        with open(target, "w", encoding="utf-8") as handle:
            handle.write("x\n")
        link = os.path.join(self.tmp, "link-acl")
        os.symlink(target, link)
        result = subprocess.run(
            ["/bin/chmod", "-h", "+a", "everyone allow read", link],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            self.skipTest("link ACL could not be set")
        snapshot = pcb._snapshot_path(link)
        self.assertIsNotNone(snapshot.get("acl"))
        os.unlink(link)
        os.symlink(target, link)
        pcb._restore_path(link, snapshot)
        self.assertEqual(snapshot["acl"], pcb._read_link_acl(link))

    # RC-2/RC-3: a real late failure restores layout and does not report a
    # cleanup failure for temporaries that were already renamed into place.
    def test_late_failure_restores_layout_and_reports_cleanup_accurately(self):
        if not pcb._acl_supported():
            self.skipTest("ACL API is not available")
        first = self.close(make_document(), state=self.state, out=self.out, save_basis=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        vouchers = os.path.join(self.out, "vouchers.json")
        original = os.path.join(self.tmp, "late-original-vouchers.json")
        os.replace(vouchers, original)
        os.symlink(original, vouchers)
        set_link = subprocess.run(
            ["/bin/chmod", "-h", "+a", "everyone allow read", vouchers],
            capture_output=True,
            text=True,
        )
        if set_link.returncode != 0:
            self.skipTest("link ACL could not be set")
        if hasattr(os, "chflags"):
            os.chflags(vouchers, 0x8000, follow_symlinks=False)
        link_acl = pcb._read_link_acl(vouchers)
        link_snapshot = pcb._snapshot_path(vouchers)
        summary = os.path.join(self.out, "summary.md")
        deny = subprocess.run(
            ["/bin/chmod", "+a", "everyone deny delete", summary],
            capture_output=True,
            text=True,
        )
        if deny.returncode != 0:
            self.skipTest("summary ACL could not be set")
        try:
            completed = self.close(
                make_document(periodStatus="closed"), state=self.state, out=self.out
            )
            self.assertEqual(completed.returncode, 2, completed.stdout)
            self.assertNotIn("temporary files remain", completed.stderr)
            self.assertTrue(os.path.islink(vouchers))
            self.assertEqual(link_acl, pcb._read_link_acl(vouchers))
            if hasattr(os, "chflags"):
                self.assertTrue(os.lstat(vouchers).st_flags & 0x8000)
            leftovers = [
                name
                for name in os.listdir(self.out)
                if ".tmp." in name or ".restore." in name
            ]
            self.assertEqual([], leftovers)
        finally:
            subprocess.run(
                ["/bin/chmod", "-N", summary],
                capture_output=True,
                text=True,
            )
        pcb._restore_path(vouchers, link_snapshot)


class R12RcRegressionTest(BatchTestCase):
    """Regressions for the R12 independent-verification RC findings."""

    def state_dir(self):
        return os.path.join(self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME)

    def case_sensitive_volume(self):
        probe = os.path.join(self.tmp, "CaseProbe")
        open(probe, "w", encoding="utf-8").close()
        return not os.path.exists(os.path.join(self.tmp, "caseprobe"))

    # RC-1: independent case spellings on a case-sensitive volume are legal.
    def test_case_sensitive_independent_ledgers_allowed(self):
        if not self.case_sensitive_volume():
            self.skipTest("volume is case-insensitive")
        lower = dict(make_document(), ledgerId="ledger-lower")
        upper = dict(make_document(), ledgerId="LEDGER-LOWER")
        first = self.close(lower, state=self.state, out=os.path.join(self.tmp, "lower-out"), save_basis=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        second = self.close(upper, state=self.state, out=os.path.join(self.tmp, "upper-out"), save_basis=True)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertTrue(
            os.path.isfile(os.path.join(self.state, COMPANY, "ledger-lower", pcb.STATE_DIRNAME, pcb.BASIS_NAME))
        )
        self.assertTrue(
            os.path.isfile(os.path.join(self.state, COMPANY, "LEDGER-LOWER", pcb.STATE_DIRNAME, pcb.BASIS_NAME))
        )

    # RC-2: an archived run with another currency must not be overwritten.
    def test_archive_currency_mismatch_refused(self):
        first = self.close(
            make_document(periodStatus="closed"), state=self.state, out=self.out, save_basis=True
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        archive = os.path.join(self.state_dir(), "runs", "2026-12.json")
        with open(archive, "rb") as handle:
            before = handle.read()
        document = make_document(periodStatus="closed")
        document["currency"] = "USD"
        completed = self.close(
            document, state=self.state, out=os.path.join(self.tmp, "usd-out"), save_basis=True
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual(
            "PROFIT_CLOSE_STATE_IDENTITY",
            json.loads(completed.stdout)["error"]["code"],
        )
        with open(archive, "rb") as handle:
            self.assertEqual(handle.read(), before)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "usd-out")))

    # RC-2: a malformed existing archive is a controlled rejection.
    def test_malformed_archive_is_refused_without_traceback(self):
        first = self.close(
            make_document(periodStatus="closed"), state=self.state, out=self.out, save_basis=True
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        archive = os.path.join(self.state_dir(), "runs", "2026-12.json")
        with open(archive, "w", encoding="utf-8") as handle:
            handle.write("[]\n")
        completed = self.close(
            make_document(periodStatus="closed"),
            state=self.state,
            out=os.path.join(self.tmp, "bad-out"),
            save_basis=True,
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual("EFS_IO_ERROR", json.loads(completed.stdout)["error"]["code"])
        self.assertNotIn("Traceback", completed.stderr)
        with open(archive, "r", encoding="utf-8") as handle:
            self.assertEqual("[]\n", handle.read())
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "bad-out")))

    # RC-3: a real late archive failure restores a multi-right symlink ACL.
    def test_late_failure_restores_multiright_link_acl(self):
        if not pcb._acl_supported():
            self.skipTest("ACL API is not available")
        first = self.close(make_document(), state=self.state, out=self.out, save_basis=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        vouchers = os.path.join(self.out, "vouchers.json")
        original = os.path.join(self.tmp, "multi-original-vouchers.json")
        os.replace(vouchers, original)
        os.symlink(original, vouchers)
        set_acl = subprocess.run(
            ["/bin/chmod", "-h", "+a", "everyone allow read,readattr", vouchers],
            capture_output=True,
            text=True,
        )
        if set_acl.returncode != 0:
            self.skipTest("link ACL could not be set")
        os.chflags(vouchers, 0x8000, follow_symlinks=False)
        link_acl = pcb._read_link_acl(vouchers)
        archive = os.path.join(self.state_dir(), "runs", "2026-12.json")
        deny = subprocess.run(
            ["/bin/chmod", "+a", "everyone deny delete", archive],
            capture_output=True,
            text=True,
        )
        if deny.returncode != 0:
            self.skipTest("archive ACL could not be set")
        try:
            completed = self.close(
                make_document(periodStatus="closed"), state=self.state, out=self.out
            )
            self.assertEqual(completed.returncode, 2, completed.stdout)
            self.assertTrue(os.path.islink(vouchers))
            self.assertEqual(link_acl, pcb._read_link_acl(vouchers))
            self.assertTrue(os.lstat(vouchers).st_flags & 0x8000)
        finally:
            subprocess.run(
                ["/bin/chmod", "-N", archive],
                capture_output=True,
                text=True,
            )


class R14RcRegressionTest(BatchTestCase):
    """Regressions for the R13 independent-verification RC findings."""

    def state_dir(self):
        return os.path.join(self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME)

    def seed_closed_archive(self):
        completed = self.close(
            make_document(periodStatus="closed"), state=self.state, out=self.out, save_basis=True
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        archive = os.path.join(self.state_dir(), "runs", "2026-12.json")
        with open(archive, "rb") as handle:
            return archive, handle.read()

    # RC-1: an archive without a verifiable currency must not be overwritten.
    def test_archive_without_currency_refused(self):
        archive, original = self.seed_closed_archive()
        archive_data = json.loads(original)
        for variant in ("missing", "null"):
            modified = dict(archive_data)
            if variant == "missing":
                modified.pop("currency", None)
            else:
                modified["currency"] = None
            payload = json.dumps(modified).encode("utf-8")
            with open(archive, "wb") as handle:
                handle.write(payload)
            document = make_document(periodStatus="closed")
            document["currency"] = "USD"
            completed = self.close(
                document,
                state=self.state,
                out=os.path.join(self.tmp, "usd-" + variant),
                save_basis=True,
            )
            self.assertEqual(completed.returncode, 2, completed.stdout)
            self.assertEqual(
                "PROFIT_CLOSE_STATE_IDENTITY",
                json.loads(completed.stdout)["error"]["code"],
            )
            with open(archive, "rb") as handle:
                self.assertEqual(handle.read(), payload)
            self.assertFalse(os.path.exists(os.path.join(self.tmp, "usd-" + variant)))

    # RC-2: multi-entry symlink ACL order and readability survive a late failure.
    def test_late_failure_preserves_link_acl_order(self):
        if not pcb._acl_supported():
            self.skipTest("ACL API is not available")
        first = self.close(make_document(), state=self.state, out=self.out, save_basis=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        vouchers = os.path.join(self.out, "vouchers.json")
        original = os.path.join(self.tmp, "order-original-vouchers.json")
        os.replace(vouchers, original)
        os.symlink(original, vouchers)
        first_acl = subprocess.run(
            ["/bin/chmod", "-h", "+a#", "0", "everyone allow read,readattr", vouchers],
            capture_output=True,
            text=True,
        )
        second_acl = subprocess.run(
            ["/bin/chmod", "-h", "+a#", "1", "everyone deny read,writeextattr", vouchers],
            capture_output=True,
            text=True,
        )
        if first_acl.returncode or second_acl.returncode:
            self.skipTest("link ACL could not be set")
        os.chflags(vouchers, 0x8000, follow_symlinks=False)
        link_acl = pcb._read_link_acl(vouchers)
        archive = os.path.join(self.state_dir(), "runs", "2026-12.json")
        deny = subprocess.run(
            ["/bin/chmod", "+a", "everyone deny delete", archive],
            capture_output=True,
            text=True,
        )
        if deny.returncode != 0:
            self.skipTest("archive ACL could not be set")
        try:
            completed = self.close(
                make_document(periodStatus="closed"), state=self.state, out=self.out
            )
            self.assertEqual(completed.returncode, 2, completed.stdout)
            self.assertEqual(link_acl, pcb._read_link_acl(vouchers))
            self.assertEqual(
                0,
                subprocess.run(
                    ["/usr/bin/readlink", vouchers], capture_output=True
                ).returncode,
            )
            self.assertTrue(os.lstat(vouchers).st_flags & 0x8000)
        finally:
            subprocess.run(["/bin/chmod", "-N", archive], capture_output=True)


class R15RcRegressionTest(BatchTestCase):
    """Regressions for the R14 independent-verification RC findings."""

    def state_dir(self):
        return os.path.join(self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME)

    # RC-1: deeply nested archive JSON is a controlled rejection, not a crash.
    def test_deeply_nested_archive_json_refused(self):
        first = self.close(
            make_document(periodStatus="closed"), state=self.state, out=self.out, save_basis=True
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        archive = os.path.join(self.state_dir(), "runs", "2026-12.json")
        payload = "[" * 2000
        with open(archive, "w", encoding="utf-8") as handle:
            handle.write(payload)
        completed = self.close(
            make_document(periodStatus="closed"),
            state=self.state,
            out=os.path.join(self.tmp, "deep-out"),
            save_basis=True,
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual("EFS_IO_ERROR", json.loads(completed.stdout)["error"]["code"])
        self.assertNotIn("Traceback", completed.stderr)
        with open(archive, "r", encoding="utf-8") as handle:
            self.assertEqual(payload, handle.read())
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "deep-out")))

    def test_deeply_nested_input_refused(self):
        path = os.path.join(self.tmp, "deep-input.json")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("[" * 2000)
        completed = self.run_cli(
            "close", "--period", "2026-12", "--input", path,
            "--state", self.state, "--out", os.path.join(self.tmp, "deep-input-out"),
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertNotIn("Traceback", completed.stderr)

    # RC-2: file_inherit ACL flags and entry order survive a real late failure.
    def test_late_failure_preserves_inherit_link_acl(self):
        if not pcb._acl_supported():
            self.skipTest("ACL API is not available")
        first = self.close(make_document(), state=self.state, out=self.out, save_basis=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        vouchers = os.path.join(self.out, "vouchers.json")
        original = os.path.join(self.tmp, "inherit-original-vouchers.json")
        os.replace(vouchers, original)
        os.symlink(original, vouchers)
        first_acl = subprocess.run(
            ["/bin/chmod", "-h", "+a#", "0",
             "everyone allow read,readattr,file_inherit", vouchers],
            capture_output=True, text=True,
        )
        second_acl = subprocess.run(
            ["/bin/chmod", "-h", "+a#", "1", "everyone deny read,writeextattr", vouchers],
            capture_output=True, text=True,
        )
        if first_acl.returncode or second_acl.returncode:
            self.skipTest("link ACL could not be set")
        os.chflags(vouchers, 0x8000, follow_symlinks=False)
        link_acl = pcb._read_link_acl(vouchers)
        self.assertIn("file_inherit", link_acl)
        archive = os.path.join(self.state_dir(), "runs", "2026-12.json")
        deny = subprocess.run(
            ["/bin/chmod", "+a", "everyone deny delete", archive],
            capture_output=True, text=True,
        )
        if deny.returncode != 0:
            self.skipTest("archive ACL could not be set")
        try:
            completed = self.close(
                make_document(periodStatus="closed"), state=self.state, out=self.out
            )
            self.assertEqual(completed.returncode, 2, completed.stdout)
            self.assertEqual(link_acl, pcb._read_link_acl(vouchers))
            self.assertTrue(os.lstat(vouchers).st_flags & 0x8000)
        finally:
            subprocess.run(["/bin/chmod", "-N", archive], capture_output=True)


class R16RcRegressionTest(BatchTestCase):
    """Regressions for the R15 independent-verification RC findings."""

    # RC-1: stateless output must not be overwritten with another currency.
    def test_stateless_output_currency_mismatch_rejected(self):
        first = self.close(make_document(), out=self.out)
        self.assertEqual(first.returncode, 0, first.stderr)
        result_path = os.path.join(self.out, "profit-close-batch-result.json")
        with open(result_path, "rb") as handle:
            before = handle.read()
        usd = dict(make_document(), currency="USD")
        completed = self.close(usd, out=self.out)
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual(
            "PROFIT_CLOSE_OUTPUT_OWNERSHIP",
            json.loads(completed.stdout)["error"]["code"],
        )
        with open(result_path, "rb") as handle:
            self.assertEqual(handle.read(), before)

    # RC-2: an unpaired surrogate is rejected before hashing/publication.
    def test_unpaired_surrogate_input_rejected(self):
        document = make_document()
        document["accounts"][0]["name"] = "\ud800"
        path = os.path.join(self.tmp, "surrogate.json")
        with open(path, "w", encoding="ascii") as handle:
            json.dump(document, handle, ensure_ascii=True)
        completed = self.run_cli(
            "close", "--period", "2026-12", "--input", path,
            "--save-basis", "--state", self.state,
            "--out", os.path.join(self.tmp, "surrogate-out"),
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual(
            "EFS_JSON_ENCODING", json.loads(completed.stdout)["error"]["code"]
        )
        self.assertNotIn("Traceback", completed.stderr)
        self.assertFalse(os.path.exists(self.state))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "surrogate-out")))

    # RC-3: a precision failure must not be reported as a missing row.
    def test_precision_failure_keeps_account_and_hides_missing(self):
        document = make_document()
        index = next(
            i for i, row in enumerate(document["balances"])
            if row["accountCode"] == "6001"
        )
        document["balances"][index]["amount"] = "1250.000"
        completed = self.close(document, state=self.state, out=self.out, save_basis=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result()
        self.assertEqual("blocked", result["status"])
        listed = {item["accountCode"] for item in result["unclassifiedAccounts"]}
        self.assertNotIn("6001", listed)
        precision = [
            issue for issue in result["blockingIssues"]
            if issue["code"] == pcb.pc.ISSUE_ROUNDING_REQUIRED
        ]
        self.assertTrue(precision)
        self.assertEqual("6001", precision[0]["accountCode"])
        self.assertIn("/document/balances/%d/amount" % index, precision[0]["path"])

    # RC-4: an invalid effectivePeriod leaves no state directory or lock.
    def test_invalid_effective_period_leaves_no_state(self):
        document = make_document()
        document["effectivePeriod"] = "2027-13"
        path = self.write_json("bad-effective.json", document)
        completed = self.run_cli(
            "basis", "--action", "init", "--input", path,
            "--state", self.state,
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertFalse(os.path.exists(self.state))

    # RC-5: the classification reference is updated and still schema-valid.
    def test_classification_reference_updated(self):
        path = os.path.join(
            support.ROOT,
            "skills",
            "enterprise-month-end",
            "references",
            "profit_close_classification.json",
        )
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertEqual("efs/profit-close-classification/v1", data["schemaVersion"])
        self.assertEqual("profit-close-main-2026-12-r2", data["classificationId"])
        by_code = {item["code"]: item for item in data["accounts"]}
        self.assertEqual("revenue", by_code["6001"]["classification"])
        self.assertEqual("expense", by_code["6401"]["classification"])


class R17RcRegressionTest(BatchTestCase):
    """Regressions for the R16 independent-verification RC findings."""

    def state_dir(self):
        return os.path.join(self.state, COMPANY, LEDGER, pcb.STATE_DIRNAME)

    # RC-1: a legacy owner without currency cannot authorize overwriting outputs.
    def test_legacy_owner_without_currency_protects_vouchers(self):
        first = self.close(make_document(), out=self.out)
        self.assertEqual(first.returncode, 0, first.stderr)
        vouchers = os.path.join(self.out, "vouchers.json")
        with open(vouchers, "rb") as handle:
            before = handle.read()
        owner_path = os.path.join(self.out, pcb.OUTPUT_CLAIM_NAME)
        with open(owner_path, "r", encoding="utf-8") as handle:
            owner = json.load(handle)
        owner.pop("currency", None)
        with open(owner_path, "w", encoding="utf-8") as handle:
            json.dump(owner, handle)
        os.remove(os.path.join(self.out, "profit-close-batch-result.json"))
        usd = dict(make_document(), currency="USD")
        completed = self.close(usd, out=self.out)
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual(
            "PROFIT_CLOSE_OUTPUT_OWNERSHIP",
            json.loads(completed.stdout)["error"]["code"],
        )
        with open(vouchers, "rb") as handle:
            self.assertEqual(handle.read(), before)

    # RC-2: an unpaired surrogate JSON key is a controlled rejection.
    def test_unpaired_surrogate_key_rejected(self):
        document = make_document()
        document["\ud800"] = True
        path = os.path.join(self.tmp, "surrogate-key.json")
        with open(path, "w", encoding="ascii") as handle:
            json.dump(document, handle, ensure_ascii=True)
        completed = self.run_cli(
            "close", "--period", "2026-12", "--input", path,
            "--save-basis", "--state", self.state,
            "--out", os.path.join(self.tmp, "surrogate-key-out"),
        )
        self.assertEqual(completed.returncode, 2, completed.stdout)
        self.assertEqual(
            "EFS_JSON_ENCODING", json.loads(completed.stdout)["error"]["code"]
        )
        self.assertNotIn("Traceback", completed.stderr)
        self.assertFalse(os.path.exists(self.state))

    # RC-3: precision-dropped non-zero rows still disclose classification gaps.
    def test_precision_and_unclassified_are_both_disclosed(self):
        document = make_document()
        document["balances"].append(
            {"accountCode": "6999", "side": "debit", "amount": "1.001"}
        )
        document["balances"].append(
            {
                "accountCode": "2202",
                "side": "credit",
                "amount": "1.001",
                "category": "balanceSheet",
            }
        )
        completed = self.close(document, state=self.state, out=self.out, save_basis=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = self.result()
        self.assertEqual("blocked", result["status"])
        self.assertEqual([], result["candidateVouchers"])
        listed = {item["accountCode"] for item in result["unclassifiedAccounts"]}
        self.assertIn("6999", listed)
        precision = {
            issue["accountCode"]
            for issue in result["blockingIssues"]
            if issue["code"] == pcb.pc.ISSUE_ROUNDING_REQUIRED
        }
        self.assertIn("6999", precision)

    # RC-4: the documented §10 order (basis update before first close) succeeds.
    def test_documented_minimal_flow_order(self):
        examples = os.path.join(
            support.ROOT, "skills", "enterprise-month-end", "references",
            "profit-close-batch-example",
        )
        state = os.path.join(self.tmp, "doc-state")
        first = self.run_cli(
            "close", "--period", "2026-12",
            "--input", os.path.join(examples, "trial-balance-2026-12.json"),
            "--save-basis", "--state", state,
            "--out", os.path.join(self.tmp, "doc-dec"),
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        archive = os.path.join(
            state, COMPANY, LEDGER, pcb.STATE_DIRNAME, "runs", "2026-12.json"
        )
        with open(archive, "rb") as handle:
            before = handle.read()
        update = self.run_cli(
            "basis", "--action", "update", "--state", state,
            "--input", os.path.join(examples, "basis-update-2027-01.json"),
        )
        self.assertEqual(update.returncode, 0, update.stderr)
        second = self.run_cli(
            "close", "--period", "2027-01",
            "--input", os.path.join(examples, "trial-balance-2027-01.json"),
            "--state", state, "--company", COMPANY, "--ledger", LEDGER,
            "--out", os.path.join(self.tmp, "doc-jan"),
        )
        self.assertEqual(second.returncode, 0, second.stderr)
        show = self.run_cli(
            "basis", "--action", "show", "--state", state,
            "--company", COMPANY, "--ledger", LEDGER,
        )
        self.assertEqual(show.returncode, 0, show.stderr)
        self.assertIn("basis show", show.stdout)
        with open(archive, "rb") as handle:
            self.assertEqual(handle.read(), before)

    # RC-4: the document's §10 uses absolute-equivalent paths and four-field identity.
    def test_document_paths_and_identity_wording(self):
        path = os.path.join(
            support.ROOT, "skills", "enterprise-month-end", "references",
            "batch-profit-close.md",
        )
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        section10 = text.split("## 10.", 1)[1].split("## 11.", 1)[0]
        self.assertIn('"$SKILL_DIR/scripts/profit_close.py"', section10)
        self.assertIn("$EXAMPLES", section10)
        self.assertNotIn("--input profit-close-batch-example/", section10)
        section7 = text.split("### 7.1", 1)[1].split("## 8.", 1)[0]
        self.assertIn("periodId, currency", section7)
        self.assertIn("旧归属标记例外", section7)
        self.assertIn("异币种", section7)


if __name__ == "__main__":
    unittest.main()
    unittest.main()
    unittest.main()
    unittest.main()
    unittest.main()
    unittest.main()
    unittest.main()
    unittest.main()
    unittest.main()
    unittest.main()

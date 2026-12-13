"""EFS-02..06 joint month-end case for one fictional enterprise.

Each module is invoked by its own entry point on the same explicit
``(companyId, ledgerId, currency, periodId)``.  The four professional
candidates are reconciled item by item against a static simulated external
adjustment table, and the static confirmed adjusted trial balance (never the
candidates) is what EFS-06 carries forward.  An unconfirmed adjustment must
block the close.
"""

import collections
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal

from tests import joint_support as J

ENTRIES = {
    "depreciation": "enterprise_month_end.py",
    "amortization": "amortization_cli.py",
    "payroll": "payroll_accrual.py",
    "periodic": "periodic_accrual.py",
    "profit_close": "profit_close.py",
}
DIRECTORIES = {
    "depreciation": "depreciation",
    "amortization": "amortization",
    "payroll": "payroll",
    "periodic": "periodic-accrual",
}


def _environment():
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    environment.pop("PYTHONHOME", None)
    return environment


def _run(entry, arguments, cwd):
    return subprocess.run(
        [sys.executable, "-I", "-B", "-S", entry] + list(arguments),
        cwd=cwd,
        env=_environment(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _file_digest(path):
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def _decimal(value):
    return Decimal(value)


class JointMonthEndTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="efs-joint-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.unrelated = os.path.join(self.root, "unrelated")
        os.makedirs(self.unrelated)
        self.case = os.path.join(self.root, "case")
        J.write_case(self.case)
        self.formal_path = os.path.join(
            self.case, "external", "formal-adjustments.json"
        )
        self.trial_path = os.path.join(
            self.case, "external", "formal-trial-balance.json"
        )
        self.bundle_path = os.path.join(self.case, "profit-close", "bundle.json")

    # -- entry invocation -------------------------------------------------

    def _module(self, name, arguments):
        entry = os.path.join(J.SCRIPTS, ENTRIES[name])
        return _run(entry, arguments, self.unrelated)

    def _run_month(self, name, execution_key):
        materials = os.path.join(self.case, DIRECTORIES[name])
        out = os.path.join(materials, "out")
        os.makedirs(out, exist_ok=True)
        result = self._module(
            name,
            [
                "run",
                "--materials", materials,
                "--store", os.path.join(materials, "store"),
                "--out", out,
                "--opening", os.path.join(materials, "opening-snapshot.json"),
                "--opening-confirmation",
                os.path.join(materials, "opening-confirmation.json"),
                "--execution-id", J.EXECUTION_IDS[execution_key],
                "--started-at", J.STARTED_AT,
            ],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("status=success", result.stdout)
        with open(os.path.join(out, "month-end-result.json"), encoding="utf-8") as h:
            return json.load(h)

    def _run_payroll(self):
        materials = os.path.join(self.case, "payroll")
        out = os.path.join(materials, "out")
        os.makedirs(out, exist_ok=True)
        result = self._module(
            "payroll",
            [
                "--input", materials,
                "--output", os.path.join(out, "result.json"),
                "--execution-id", J.EXECUTION_IDS["payroll"],
                "--started-at", J.STARTED_AT,
            ],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("status=success", result.stderr)
        with open(os.path.join(out, "result.json"), encoding="utf-8") as h:
            return json.load(h)

    def _run_profit_close(self, bundle_name="bundle.json", execution_id=None):
        result = self._module(
            "profit_close",
            [
                "--bundle", os.path.join(self.case, "profit-close", bundle_name),
                "--execution-id", execution_id or J.EXECUTION_IDS["profit_close"],
                "--started-at", J.STARTED_AT,
            ],
        )
        payload = json.loads(result.stdout) if result.stdout.strip() else None
        return result, payload

    # -- the joint case ---------------------------------------------------

    def test_all_five_run_under_one_identity_and_reconcile(self):
        before_trial = _file_digest(self.trial_path)
        before_bundle = _file_digest(self.bundle_path)

        depreciation = self._run_month("depreciation", "depreciation")
        amortization = self._run_month("amortization", "amortization")
        periodic = self._run_month("periodic", "periodic")
        payroll = self._run_payroll()

        results = {
            "fixed-asset-depreciation": depreciation,
            "generic-amortization": amortization,
            "payroll-accrual": payroll,
            "periodic-expense-accrual": periodic,
        }
        for module, result in results.items():
            record = result["executionRecord"]
            self.assertEqual(record["status"], "success", module)
            self.assertEqual(record["companyId"], J.COMPANY_ID, module)
            self.assertEqual(record["ledgerId"], J.LEDGER_ID, module)
            self.assertEqual(record["periodId"], J.PERIOD_ID, module)

        lines = []
        for module, result in results.items():
            lines.extend(J.candidate_lines(module, result))
        key = lambda item: (
            item["module"], item["slot"], item["accountCode"],
            item["side"], item["amount"],
        )
        self.assertEqual(
            collections.Counter(map(key, lines)),
            collections.Counter(map(key, J.formal_adjustments())),
        )

        # The static external material did not change while modules ran, so the
        # candidates were not promoted back into the confirmation/balance table.
        self.assertEqual(_file_digest(self.trial_path), before_trial)
        self.assertEqual(_file_digest(self.bundle_path), before_bundle)

        # Trial balance is balanced and carries the reconciled adjustments.
        balances = J.formal_trial_balance()
        debit = sum(_decimal(row["amount"]) for row in balances if row["side"] == "debit")
        credit = sum(_decimal(row["amount"]) for row in balances if row["side"] == "credit")
        self.assertEqual(debit, credit)
        self.assertEqual(debit, Decimal("652900.00"))
        adjusted = collections.defaultdict(Decimal)
        for line in J.formal_adjustments():
            adjusted[(line["accountCode"], line["side"])] += _decimal(line["amount"])
        by_account = {
            (row["accountCode"], row["side"]): _decimal(row["amount"])
            for row in balances
        }
        for (account, side), amount in adjusted.items():
            self.assertEqual(by_account[(account, side)], amount, account)

        # EFS-06 consumes only the static confirmed trial balance.
        result, payload = self._run_profit_close()
        self.assertEqual(result.returncode, 0, result.stderr)
        closing = payload["monthEndResult"]
        self.assertEqual(closing["executionRecord"]["status"], "success")
        self.assertEqual(closing["executionRecord"]["decision"], "new")
        candidates = closing["candidateVouchers"]
        self.assertEqual(
            {voucher["slot"] for voucher in candidates},
            {"5101", "6001", "6401", "6602"},
        )
        profit_net = Decimal("0")
        for voucher in candidates:
            debit_total = sum(
                _decimal(entry["amount"])
                for entry in voucher["entries"] if entry["side"] == "debit"
            )
            credit_total = sum(
                _decimal(entry["amount"])
                for entry in voucher["entries"] if entry["side"] == "credit"
            )
            self.assertEqual(debit_total, credit_total, voucher["slot"])
            for entry in voucher["entries"]:
                if entry["accountCode"] == "4103":
                    sign = Decimal("1") if entry["side"] == "credit" else Decimal("-1")
                    profit_net += sign * _decimal(entry["amount"])
        self.assertEqual(profit_net, Decimal("47100.00"))
        self.assertTrue(payload["balanceVerification"]["trialBalanceBalanced"])

    def test_unconfirmed_adjustment_cannot_be_carried_forward(self):
        J._write_json(
            os.path.join(self.case, "profit-close", "bundle-negative.json"),
            J.bundle_with_unconfirmed_adjustment(),
        )
        result, payload = self._run_profit_close(
            bundle_name="bundle-negative.json",
            execution_id="00000000-0000-4000-8000-000000000206",
        )
        self.assertNotEqual(result.returncode, 0)
        closing = payload["monthEndResult"]
        self.assertEqual(closing["executionRecord"]["status"], "blocked")
        self.assertEqual(closing["candidateVouchers"], [])
        self.assertIn(
            "PROFIT_CLOSE_TRIAL_BALANCE_DIGEST",
            [issue["code"] for issue in closing["issues"]],
        )

    def test_unconfirmed_flag_blocks_the_close(self):
        J._write_json(
            os.path.join(self.case, "profit-close", "bundle-flag.json"),
            J.bundle_with_unconfirmed_flag(),
        )
        result, payload = self._run_profit_close(
            bundle_name="bundle-flag.json",
            execution_id="00000000-0000-4000-8000-000000000207",
        )
        self.assertNotEqual(result.returncode, 0)
        closing = payload["monthEndResult"]
        self.assertEqual(closing["executionRecord"]["status"], "blocked")
        self.assertEqual(closing["candidateVouchers"], [])
        self.assertIn(
            "PROFIT_CLOSE_UNCONFIRMED",
            [issue["code"] for issue in closing["issues"]],
        )

    def test_every_module_receives_the_same_explicit_identity(self):
        expected_binding = {
            "companyId": J.COMPANY_ID,
            "ledgerId": J.LEDGER_ID,
            "currency": J.CURRENCY,
        }
        for name in ("depreciation", "amortization", "payroll", "periodic-accrual"):
            directory = os.path.join(self.case, name)
            with open(os.path.join(directory, "workspace-binding.json"), encoding="utf-8") as h:
                self.assertEqual(json.load(h), expected_binding, name)
            with open(os.path.join(directory, "accounting-period.json"), encoding="utf-8") as h:
                self.assertEqual(json.load(h)["periodId"], J.PERIOD_ID, name)
        with open(self.bundle_path, encoding="utf-8") as h:
            bundle = json.load(h)
        self.assertEqual(bundle["binding"], expected_binding)
        self.assertEqual(bundle["period"]["periodId"], J.PERIOD_ID)
        self.assertEqual(bundle["source"]["balances"], J.formal_trial_balance())


if __name__ == "__main__":
    unittest.main()

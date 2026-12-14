"""EFS-07 periodic-expense batch entry, business memory and candidate voucher.

Every material here is invented and written to a temporary directory outside the
source tree. The checks drive the same public entry points the CLI uses
(``run_basis`` / ``run_accrue`` / ``periodic_accrual.main``), the real script in
a fresh isolated process, and a built development package from an unrelated
working directory. Nothing reads a real ledger.
"""

import argparse
import contextlib
import decimal
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "enterprise-month-end", "scripts")
for _path in (ROOT, SCRIPTS):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import periodic_accrual as entry  # noqa: E402
import periodic_batch as batch  # noqa: E402
from efs_core.errors import EfsError  # noqa: E402
from efs_core.voucher import parse_voucher  # noqa: E402

COMPANY = "demo-periodic"
LEDGER = "ledger-periodic"
CURRENCY = "CNY"
EXPENSE = "6602"
ACCRUAL = "2241"

POLICY = {"scale": 2, "rounding": "HALF_UP"}
SCHEMA = "efs/periodic-accrual-basis/v1"

ITEM = {
    "itemId": "rent-001",
    "itemName": "办公租金",
    "expenseScope": "虚构办公场地月度租金",
    "nature": "ACCRUAL",
    "startPeriod": "2026-01",
    "endPeriod": "2026-12",
    "frequency": "MONTHLY",
    "amountPerOccurrence": "1200.00",
    "expenseAccountCode": EXPENSE,
    "accrualAccountCode": ACCRUAL,
    "reversalPolicy": "NONE",
}

QUARTERLY = {
    "itemId": "ins-001",
    "itemName": "保险费",
    "expenseScope": "虚构季度保险费",
    "nature": "ACCRUAL",
    "startPeriod": "2026-01",
    "endPeriod": "2026-12",
    "frequency": "QUARTERLY",
    "amountPerOccurrence": "900.00",
    "expenseAccountCode": EXPENSE,
    "accrualAccountCode": ACCRUAL,
    "reversalPolicy": "MANUAL_ONLY",
}

# Byte-for-byte content of the r4 acceptance archive
# (verifier-r4/artifacts/supplement-confirmed/legacy-company-state/DEMO-ACME/.../basis.json).
# Its revisions predate ``sourceVersion``; it must remain readable.
R4_ARCHIVED_BASIS = json.loads(
    """
{"accounts":[{"code":"2241","name":"虚构其他应付款"},{"code":"6602","name":"虚构管理费用"}],"companyId":"DEMO-ACME","currency":"CNY","items":[{"firstApplicablePeriod":"2026-01","historyFromStart":true,"itemId":"ins-001","revisions":[{"accrualAccountCode":"2241","amountPerOccurrence":"900.00","effectivePeriod":"2026-01","endPeriod":"2026-12","expenseAccountCode":"6602","expenseScope":"虚构季度保险费","frequency":"QUARTERLY","itemName":"季度保险费","nature":"ACCRUAL","reversalPolicy":"MANUAL_ONLY","startPeriod":"2026-01"}]},{"firstApplicablePeriod":"2026-01","historyFromStart":true,"itemId":"rent-001","revisions":[{"accrualAccountCode":"2241","amountPerOccurrence":"99.00","effectivePeriod":"2026-01","endPeriod":"2026-12","expenseAccountCode":"6602","expenseScope":"虚构办公场地月度租金","frequency":"MONTHLY","itemName":"办公租金","nature":"ACCRUAL","reversalPolicy":"NONE","startPeriod":"2026-01"}]}],"ledgerId":"ledger-001","moduleVersion":"1.1.0","policy":{"rounding":"HALF_UP","scale":2},"schemaVersion":"efs/periodic-accrual-basis/v1"}
"""
)


def _sum_exact(values):
    with decimal.localcontext() as context:
        context.prec = 10000
        total = decimal.Decimal(0)
        for value in values:
            total += decimal.Decimal(value)
        return total


def _item(**changes):
    data = dict(ITEM)
    data.update(changes)
    for key, value in list(data.items()):
        if value is None:
            del data[key]
    return data


def _document(items, period="2026-01", effective=None, policy=True, **extra):
    data = {
        "schemaVersion": SCHEMA,
        "companyId": COMPANY,
        "ledgerId": LEDGER,
        "currency": CURRENCY,
        "periodId": period,
        "items": items,
    }
    if policy:
        data["policy"] = dict(POLICY)
    if effective is not None:
        data["effectivePeriod"] = effective
    data.update(extra)
    return data


class _Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="efs07-batch-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.state = os.path.join(self.root, "state")
        self.unrelated = os.path.join(self.root, "unrelated")
        os.makedirs(self.unrelated)

    # -- helpers ---------------------------------------------------------

    def _write(self, name, obj):
        path = os.path.join(self.root, name)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(obj, handle, ensure_ascii=False)
        return path

    def _invoke(self, argv):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = entry.main(argv)
        return code, buffer.getvalue()

    def _call(self, argv):
        """Run one command bypassing ``main`` so an error code can be read."""
        args = entry._parser().parse_args(argv)
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            if args.command == "basis":
                return batch.run_basis(args)
            return batch.run_accrue(args)

    def _accrue(self, period, out, state=True, input_path=None, save=False,
                company=None, ledger=None):
        argv = ["accrue", "--period", period, "--out", out]
        if state:
            argv += ["--state", self.state]
        if input_path:
            argv += ["--input", input_path]
        if save:
            argv.append("--save-basis")
        if company is not None:
            argv += ["--company", company]
        if ledger is not None:
            argv += ["--ledger", ledger]
        return self._invoke(argv)

    def _basis(self, action, input_path, out=None):
        argv = ["basis", "--action", action, "--state", self.state]
        if input_path:
            argv += ["--input", input_path]
        if out:
            argv += ["--out", out]
        return self._invoke(argv)

    def _result(self, out):
        with open(os.path.join(out, "periodic-batch-result.json"), "rb") as handle:
            return json.loads(handle.read().decode("utf-8"))

    def _basis_file(self):
        return os.path.join(
            self.state, COMPANY, LEDGER, "periodic-expense-accrual", "basis.json"
        )

    def _runs_dir(self):
        return os.path.join(
            self.state, COMPANY, LEDGER, "periodic-expense-accrual", "runs"
        )

    def _read_bytes(self, path):
        with open(path, "rb") as handle:
            return handle.read()

    def _basis_count(self):
        count = 0
        for _directory, _dirnames, filenames in os.walk(self.state):
            count += sum(1 for name in filenames if name == "basis.json")
        return count

    def _detail(self, result, item_id):
        return next(item for item in result["details"] if item["itemId"] == item_id)


class FirstCallTest(_Base):
    def test_single_call_computes_details_totals_and_balanced_voucher(self):
        path = self._write(
            "batch.json",
            _document([_item(), dict(QUARTERLY)]),
        )
        out = os.path.join(self.root, "out-2026-01")
        code, text = self._accrue(
            "2026-01", out, input_path=path, save=True
        )
        self.assertEqual(code, 0, text)
        self.assertIn("status=computed", text)
        result = self._result(out)
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["voucherStatus"], "candidate")
        self.assertFalse(result["posted"])
        self.assertEqual(result["module"], "periodic-expense-accrual")
        self.assertEqual(len(result["details"]), 2)
        self.assertEqual(result["totals"]["totalPeriodAccrual"], "2100.00")
        self.assertEqual(result["totals"]["totalCumulativeAccrued"], "2100.00")
        self.assertEqual(len(result["candidateVouchers"]), 1)
        voucher = result["candidateVouchers"][0]
        self.assertEqual(voucher["status"], "candidate")
        parsed = parse_voucher(voucher)
        self.assertEqual(len(parsed.entries), 2)
        debit = sum(
            float(entry.amount) for entry in parsed.entries if entry.side == "debit"
        )
        credit = sum(
            float(entry.amount) for entry in parsed.entries if entry.side == "credit"
        )
        self.assertEqual(debit, credit)
        self.assertEqual(debit, 2100.0)
        for output in ("summary.md", "details.csv", "voucher.json"):
            self.assertTrue(os.path.isfile(os.path.join(out, output)), output)
        with open(os.path.join(out, "voucher.json"), "rb") as handle:
            self.assertEqual(
                json.loads(handle.read().decode("utf-8")), voucher
            )
        self.assertTrue(os.path.isfile(self._basis_file()))
        # The first call also saved the basis: the next month needs no input.
        code, text = self._accrue("2026-02", os.path.join(self.root, "out-2026-02"))
        self.assertEqual(code, 0, text)
        self.assertTrue(os.path.isfile(os.path.join(self._runs_dir(), "2026-02.json")))

    def test_quarterly_item_is_zero_in_a_skipped_month(self):
        path = self._write("batch.json", _document([_item(), dict(QUARTERLY)]))
        out = os.path.join(self.root, "out")
        self._accrue("2026-02", out, input_path=path, save=True)
        result = self._result(out)
        quarterly = self._detail(result, "ins-001")
        self.assertEqual(quarterly["status"], "not-scheduled")
        self.assertEqual(quarterly["periodAccrual"], "0.00")
        self.assertEqual(quarterly["rawAmount"], "0")
        self.assertEqual(quarterly["cumulativeAccrued"], "900.00")
        self.assertEqual(quarterly["nextOccurrencePeriod"], "2026-04")
        self.assertEqual(result["totals"]["totalPeriodAccrual"], "1200.00")
        self.assertEqual(result["candidateVouchers"][0]["entries"][0]["amount"], "1200.00")

    def test_stateless_trial_does_not_create_memory(self):
        path = self._write("batch.json", _document([_item()]))
        out = os.path.join(self.root, "out")
        code, _text = self._accrue(
            "2026-01", out, state=False, input_path=path
        )
        self.assertEqual(code, 0)
        self.assertTrue(os.path.isfile(os.path.join(out, "periodic-batch-result.json")))
        self.assertFalse(os.path.exists(self.state))

    def test_reference_batch_example_runs(self):
        example = os.path.join(
            ROOT,
            "skills",
            "enterprise-month-end",
            "references",
            "periodic-batch-example",
            "batch.json",
        )
        self.assertTrue(os.path.isfile(example))
        out = os.path.join(self.root, "example")
        code, text = self._accrue("2026-01", out, input_path=example, save=True)
        self.assertEqual(code, 0, text)
        payload = self._result(out)
        self.assertEqual(payload["status"], "computed")
        self.assertEqual(payload["voucherStatus"], "candidate")
        self.assertEqual(payload["totals"]["totalPeriodAccrual"], "2100.00")

    def test_optional_item_version_is_recorded_and_compared(self):
        document = _document([_item(version="2026-01-v1")])
        path = self._write("versioned.json", document)
        out = os.path.join(self.root, "versioned")
        code, text = self._accrue("2026-01", out, input_path=path, save=True)
        self.assertEqual(code, 0, text)
        detail = self._detail(self._result(out), "rent-001")
        self.assertEqual(detail["sourceVersion"], "2026-01-v1")
        with open(self._basis_file(), "rb") as handle:
            basis = json.loads(handle.read().decode("utf-8"))
        self.assertEqual(
            basis["items"][0]["revisions"][0]["sourceVersion"], "2026-01-v1"
        )
        # Same facts replay idempotently.
        code, text = self._accrue("2026-01", os.path.join(self.root, "v-replay"),
                                  input_path=path, save=True)
        self.assertEqual(code, 0, text)
        # A different source version is a fact conflict, not a silent replay.
        changed = _document(
            [_item(version="2026-01-v2")],
            period="2026-01",
            effective="2026-01",
            policy=False,
        )
        changed_path = self._write("version-conflict.json", changed)
        with self.assertRaises(EfsError) as caught:
            self._call(["basis", "--action", "add", "--state", self.state,
                        "--input", changed_path])
        self.assertEqual(caught.exception.code, "EFS_PERIODIC_BATCH_CONFLICT")
        self.assertIn("sourceVersion", caught.exception.message)

    def test_large_amounts_aggregate_exactly(self):
        huge = "100000000000000000000000000.01"
        path = self._write(
            "big.json",
            _document([_item(amountPerOccurrence=huge), dict(QUARTERLY)]),
        )
        out = os.path.join(self.root, "big")
        code, text = self._accrue("2026-01", out, input_path=path, save=True)
        self.assertEqual(code, 0, text)
        payload = self._result(out)
        expected = _sum_exact([huge, "900.00"])
        self.assertEqual(
            decimal.Decimal(payload["totals"]["totalPeriodAccrual"]), expected
        )
        self.assertEqual(
            decimal.Decimal(payload["totals"]["totalCumulativeAccrued"]), expected
        )
        voucher = payload["candidateVouchers"][0]
        for side in ("debit", "credit"):
            self.assertEqual(
                _sum_exact(
                    entry["amount"]
                    for entry in voucher["entries"]
                    if entry["side"] == side
                ),
                expected,
            )
        for group in payload["voucherGroups"]:
            self.assertGreaterEqual(decimal.Decimal(group["amount"]), 0)

        integer = _document(
            [_item(amountPerOccurrence="10000000000000000000000000001"),
             dict(QUARTERLY)]
        )
        integer["policy"]["scale"] = 0
        integer["items"][1]["amountPerOccurrence"] = "900"
        integer_path = self._write("big-zero.json", integer)
        zero_out = os.path.join(self.root, "big-zero")
        code, text = self._accrue(
            "2026-01", zero_out, state=False, input_path=integer_path
        )
        self.assertEqual(code, 0, text)
        zero_payload = self._result(zero_out)
        expected_zero = _sum_exact(
            ["10000000000000000000000000001", "900"]
        )
        self.assertEqual(
            decimal.Decimal(zero_payload["totals"]["totalPeriodAccrual"]),
            expected_zero,
        )
        zero_voucher = zero_payload["candidateVouchers"][0]
        self.assertEqual(
            _sum_exact(
                entry["amount"]
                for entry in zero_voucher["entries"]
                if entry["side"] == "debit"
            ),
            expected_zero,
        )

    def test_voucher_file_is_candidate_without_posted_field(self):
        path = self._write("batch.json", _document([_item(), dict(QUARTERLY)]))
        out = os.path.join(self.root, "out")
        self._accrue("2026-01", out, input_path=path, save=True)
        payload = self._result(out)
        self.assertFalse(payload["posted"])
        voucher = payload["candidateVouchers"][0]
        self.assertEqual(voucher["status"], "candidate")
        self.assertNotIn("posted", voucher)
        with open(os.path.join(out, "voucher.json"), "rb") as handle:
            standalone = json.loads(handle.read().decode("utf-8"))
        self.assertEqual(standalone, voucher)
        self.assertNotIn("posted", standalone)
        # Both items use the same account pair, so the debit/credit entries are
        # aggregated per single account (pairs are reported by voucherGroups).
        self.assertEqual(len(standalone["entries"]), 2)
        self.assertEqual(len(payload["voucherGroups"]), 1)

    def test_derived_total_beyond_input_digit_limit_is_exact(self):
        # Each single amount is a legal input (2048 significant digits); their
        # exact sum needs 2049 digits and must not abort the batch.
        huge = "9" * 2048
        document = _document(
            [_item(amountPerOccurrence=huge),
             dict(QUARTERLY, amountPerOccurrence=huge)]
        )
        document["policy"]["scale"] = 0
        path = self._write("carry.json", document)
        out = os.path.join(self.root, "carry")
        code, text = self._accrue("2026-01", out, state=False, input_path=path)
        self.assertEqual(code, 0, text)
        payload = self._result(out)
        expected = _sum_exact([huge, huge])
        total = payload["totals"]["totalPeriodAccrual"]
        self.assertEqual(len(total), 2049)
        self.assertEqual(decimal.Decimal(total), expected)
        self.assertEqual(
            _sum_exact(item["periodAccrual"] for item in payload["details"]),
            expected,
        )
        voucher = payload["candidateVouchers"][0]
        self.assertEqual(voucher["status"], "candidate")
        self.assertTrue(os.path.isfile(os.path.join(out, "voucher.json")))
        for side in ("debit", "credit"):
            self.assertEqual(
                _sum_exact(
                    entry["amount"]
                    for entry in voucher["entries"]
                    if entry["side"] == side
                ),
                expected,
            )
        self.assertFalse(payload["posted"])

    def test_save_basis_requires_state_and_state_run_requires_input(self):
        path = self._write("batch.json", _document([_item()]))
        with self.assertRaises(EfsError) as caught:
            self._call(
                ["accrue", "--period", "2026-01", "--input", path,
                 "--save-basis", "--out", os.path.join(self.root, "o")]
            )
        self.assertEqual(caught.exception.code, "EFS_INPUT_REQUIRED")
        with self.assertRaises(EfsError) as caught:
            self._call(["accrue", "--period", "2026-01", "--out",
                        os.path.join(self.root, "o")])
        self.assertEqual(caught.exception.code, "EFS_INPUT_REQUIRED")


class ContinuationTest(_Base):
    def _seed(self):
        path = self._write("batch.json", _document([_item(), dict(QUARTERLY)]))
        out = os.path.join(self.root, "seed")
        code, text = self._accrue("2026-01", out, input_path=path, save=True)
        self.assertEqual(code, 0, text)

    def _subprocess(self, arguments):
        environment = dict(os.environ)
        environment.pop("PYTHONPATH", None)
        environment.pop("PYTHONHOME", None)
        return subprocess.run(
            [sys.executable, "-I", "-B", "-S",
             os.path.join(SCRIPTS, "periodic_accrual.py")] + list(arguments),
            cwd=self.unrelated,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def test_next_month_in_new_process_unrelated_cwd_without_input(self):
        self._seed()
        basis_before = self._read_bytes(self._basis_file())
        run_before = self._read_bytes(os.path.join(self._runs_dir(), "2026-01.json"))
        out = os.path.join(self.root, "out-2026-02")
        result = self._subprocess(
            ["accrue", "--period", "2026-02", "--state", self.state,
             "--company", COMPANY, "--ledger", LEDGER, "--out", out]
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("status=computed", result.stdout)
        self.assertEqual(self._read_bytes(self._basis_file()), basis_before)
        self.assertEqual(
            self._read_bytes(os.path.join(self._runs_dir(), "2026-01.json")),
            run_before,
        )
        self.assertTrue(os.path.isfile(os.path.join(self._runs_dir(), "2026-02.json")))
        payload = self._result(out)
        rent = self._detail(payload, "rent-001")
        self.assertEqual(rent["occurrencesDone"], 2)
        self.assertEqual(rent["cumulativeAccrued"], "2400.00")
        self.assertEqual(self._detail(payload, "ins-001")["status"], "not-scheduled")

    def test_cross_year_and_expiry_produce_no_voucher(self):
        self._seed()
        out = os.path.join(self.root, "out-2026-12")
        result = self._subprocess(
            ["accrue", "--period", "2026-12", "--state", self.state,
             "--company", COMPANY, "--ledger", LEDGER, "--out", out]
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        december = self._result(out)
        self.assertEqual(self._detail(december, "rent-001")["occurrencesDone"], 12)
        self.assertEqual(self._detail(december, "rent-001")["remainingOccurrences"], 0)

        expired_out = os.path.join(self.root, "out-2027-01")
        result = self._subprocess(
            ["accrue", "--period", "2027-01", "--state", self.state,
             "--company", COMPANY, "--ledger", LEDGER, "--out", expired_out]
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = self._result(expired_out)
        self.assertEqual(payload["status"], "computed")
        self.assertEqual(payload["voucherStatus"], "no_accrual")
        self.assertEqual(payload["candidateVouchers"], [])
        self.assertFalse(os.path.isfile(os.path.join(expired_out, "voucher.json")))
        for item_id in ("rent-001", "ins-001"):
            detail = self._detail(payload, item_id)
            self.assertEqual(detail["status"], "expired")
            self.assertEqual(detail["periodAccrual"], "0.00")
            self.assertEqual(detail["remainingOccurrences"], 0)
            self.assertIsNone(detail["nextOccurrencePeriod"])
        self.assertEqual(payload["totals"]["totalPeriodAccrual"], "0.00")

    def test_repeated_month_is_byte_identical_and_does_not_accumulate(self):
        self._seed()
        first = os.path.join(self.root, "first")
        second = os.path.join(self.root, "second")
        self._accrue("2026-03", first)
        basis_before = self._read_bytes(self._basis_file())
        run_path = os.path.join(self._runs_dir(), "2026-03.json")
        run_before = self._read_bytes(run_path)
        self._accrue("2026-03", second)
        self.assertEqual(
            self._read_bytes(os.path.join(first, "periodic-batch-result.json")),
            self._read_bytes(os.path.join(second, "periodic-batch-result.json")),
        )
        self.assertEqual(self._read_bytes(self._basis_file()), basis_before)
        self.assertEqual(self._read_bytes(run_path), run_before)
        rent = self._detail(self._result(second), "rent-001")
        self.assertEqual(rent["occurrencesDone"], 3)
        self.assertEqual(rent["cumulativeAccrued"], "3600.00")

    def test_historical_recompute_does_not_change_other_months(self):
        self._seed()
        february = os.path.join(self.root, "feb")
        april = os.path.join(self.root, "apr")
        self._accrue("2026-02", february)
        self._accrue("2026-04", april)
        april_before = self._read_bytes(
            os.path.join(april, "periodic-batch-result.json")
        )
        april_run = os.path.join(self._runs_dir(), "2026-04.json")
        april_run_before = self._read_bytes(april_run)
        basis_before = self._read_bytes(self._basis_file())
        self._accrue("2026-02", os.path.join(self.root, "feb-again"))
        self.assertEqual(
            self._read_bytes(os.path.join(april, "periodic-batch-result.json")),
            april_before,
        )
        self.assertEqual(self._read_bytes(april_run), april_run_before)
        self.assertEqual(self._read_bytes(self._basis_file()), basis_before)

    def test_auto_discovery_skips_non_object_neighbor_basis(self):
        self._seed()
        other = os.path.join(
            self.state, "other", "other", "periodic-expense-accrual"
        )
        os.makedirs(other)
        with open(os.path.join(other, "basis.json"), "w", encoding="utf-8") as handle:
            handle.write("[]\n")
        explicit = os.path.join(self.root, "explicit")
        self._accrue("2026-02", explicit, company=COMPANY, ledger=LEDGER)
        self.assertEqual(
            self._detail(self._result(explicit), "rent-001")["cumulativeAccrued"],
            "2400.00",
        )
        automatic = os.path.join(self.root, "automatic")
        code, text = self._accrue("2026-02", automatic)
        self.assertEqual(code, 0, text)
        self.assertEqual(
            self._detail(self._result(automatic), "rent-001")["cumulativeAccrued"],
            "2400.00",
        )


class BasisAddTest(_Base):
    def _seed(self):
        path = self._write("batch.json", _document([_item()]))
        out = os.path.join(self.root, "seed")
        code, text = self._accrue("2026-01", out, input_path=path, save=True)
        self.assertEqual(code, 0, text)

    def test_add_is_inert_before_effective_and_idempotent(self):
        self._seed()
        add = self._write(
            "add.json",
            _document(
                [_item(itemId="pkg-001", itemName="包装费",
                       expenseScope="虚构包装费", startPeriod="2026-04",
                       endPeriod="2026-12", amountPerOccurrence="300.00")],
                period="2026-03",
                effective="2026-04",
                policy=False,
            ),
        )
        code, text = self._basis("add", add)
        self.assertEqual(code, 0, text)
        basis_before = self._read_bytes(self._basis_file())

        before = os.path.join(self.root, "before")
        self._accrue("2026-03", before)
        payload = self._result(before)
        self.assertEqual(payload["notEffectiveItemIds"], ["pkg-001"])
        self.assertEqual(len(payload["details"]), 1)

        after = os.path.join(self.root, "after")
        self._accrue("2026-04", after)
        payload = self._result(after)
        self.assertEqual(payload["notEffectiveItemIds"], [])
        added = self._detail(payload, "pkg-001")
        self.assertEqual(added["status"], "accrued")
        self.assertEqual(added["periodAccrual"], "300.00")
        self.assertEqual(added["cumulativeAccrued"], "300.00")
        self.assertEqual(added["totalOccurrences"], 9)
        self.assertEqual(added["occurrencesDone"], 1)
        self.assertEqual(added["remainingOccurrences"], 8)

        # The same add replays without rewriting the memory.
        code, text = self._basis("add", add)
        self.assertEqual(code, 0, text)
        self.assertIn("unchanged", text)
        self.assertEqual(self._read_bytes(self._basis_file()), basis_before)

    def test_add_does_not_backfill_months_before_effective(self):
        self._seed()
        add = self._write(
            "add.json",
            _document(
                [_item(itemId="late-001", itemName="后期费用",
                       expenseScope="虚构后期费用", startPeriod="2026-01",
                       endPeriod="2026-12", amountPerOccurrence="500.00")],
                period="2026-03",
                effective="2026-04",
                policy=False,
            ),
        )
        self._basis("add", add)
        out = os.path.join(self.root, "out")
        self._accrue("2026-05", out)
        late = self._detail(self._result(out), "late-001")
        self.assertEqual(late["effectivePeriod"], "2026-04")
        self.assertEqual(late["periodAccrual"], "500.00")
        self.assertEqual(late["cumulativeAccrued"], "1000.00")
        self.assertEqual(late["accruedOccurrences"], 2)
        self.assertEqual(late["occurrencesDone"], 2)
        self.assertEqual(late["totalOccurrences"], 9)
        self.assertEqual(late["remainingOccurrences"], 7)

    def test_add_conflict_lists_fields_and_leaves_state_unchanged(self):
        self._seed()
        before = self._read_bytes(self._basis_file())
        add = self._write(
            "add.json",
            _document(
                [_item(itemId="rent-001", amountPerOccurrence="999.00")],
                period="2026-03",
                effective="2026-04",
                policy=False,
            ),
        )
        with self.assertRaises(EfsError) as caught:
            self._call(
                ["basis", "--action", "add", "--state", self.state,
                 "--input", add]
            )
        self.assertEqual(caught.exception.code, "EFS_PERIODIC_BATCH_CONFLICT")
        self.assertIn("amountPerOccurrence", caught.exception.message)
        self.assertEqual(self._read_bytes(self._basis_file()), before)

    def test_add_unknown_item_and_duplicate_input(self):
        self._seed()
        unknown = self._write(
            "unknown.json",
            _document([_item(itemId="unknown-001")], period="2026-02",
                      effective="2026-02", policy=False),
        )
        with self.assertRaises(EfsError) as caught:
            self._call(["basis", "--action", "update", "--state", self.state,
                        "--input", unknown])
        self.assertEqual(caught.exception.code, "EFS_PERIODIC_BATCH_CONFLICT")

        duplicate = self._write(
            "dup.json",
            _document([_item(), _item()], period="2026-02",
                      effective="2026-02", policy=False),
        )
        with self.assertRaises(EfsError) as caught:
            self._call(["basis", "--action", "add", "--state", self.state,
                        "--input", duplicate])
        self.assertEqual(
            caught.exception.code, "EFS_PERIODIC_BATCH_DUPLICATE_ITEM"
        )

    def test_rename_only_add_conflicts_and_original_add_replays(self):
        self._seed()
        add = _document(
            [_item(itemId="pkg-001", itemName="包装费",
                   expenseScope="虚构包装费", startPeriod="2026-12",
                   endPeriod="2027-06", amountPerOccurrence="300.00")],
            period="2026-11",
            effective="2026-12",
            policy=False,
        )
        add_path = self._write("add-pkg.json", add)
        code, text = self._basis("add", add_path)
        self.assertEqual(code, 0, text)
        before = self._read_bytes(self._basis_file())

        renamed = json.loads(json.dumps(add))
        renamed["items"][0]["itemName"] = "改名包装费"
        renamed_path = self._write("add-renamed.json", renamed)
        with self.assertRaises(EfsError) as caught:
            self._call(
                ["basis", "--action", "add", "--state", self.state,
                 "--input", renamed_path]
            )
        self.assertEqual(caught.exception.code, "EFS_PERIODIC_BATCH_CONFLICT")
        self.assertIn("itemName", caught.exception.message)
        self.assertEqual(self._read_bytes(self._basis_file()), before)

        # A later, properly recorded change must not break the replay of the
        # original add: the historical revision is still recognised.
        update = _document(
            [{"itemId": "pkg-001", "amountPerOccurrence": "305.00"}],
            period="2027-01",
            effective="2027-02",
            policy=False,
        )
        update_path = self._write("update-pkg.json", update)
        self.assertEqual(self._basis("update", update_path)[0], 0)
        after_update = self._read_bytes(self._basis_file())
        code, text = self._basis("add", add_path)
        self.assertEqual(code, 0, text)
        self.assertIn("unchanged", text)
        self.assertEqual(self._read_bytes(self._basis_file()), after_update)

    def test_original_add_replays_after_same_effective_amendment(self):
        self._seed()
        add = _document(
            [_item(itemId="pkg-001", itemName="包装费",
                   expenseScope="虚构包装费", startPeriod="2026-12",
                   endPeriod="2027-06", amountPerOccurrence="300.00")],
            period="2026-11",
            effective="2026-12",
            policy=False,
        )
        add_path = self._write("add-pkg.json", add)
        self.assertEqual(self._basis("add", add_path)[0], 0)
        amendment = _document(
            [{"itemId": "pkg-001", "amountPerOccurrence": "305.00"}],
            period="2026-12",
            effective="2026-12",
            policy=False,
        )
        amendment_path = self._write("amend-pkg.json", amendment)
        self.assertEqual(self._basis("update", amendment_path)[0], 0)
        current = self._read_bytes(self._basis_file())
        code, text = self._basis("add", add_path)
        self.assertEqual(code, 0, text)
        self.assertIn("unchanged", text)
        self.assertEqual(self._read_bytes(self._basis_file()), current)
        # The later same-effective revision is the one in force.
        result = os.path.join(self.root, "current-revision")
        self._accrue("2026-12", result)
        self.assertEqual(
            self._detail(self._result(result), "pkg-001")["periodAccrual"],
            "305.00",
        )

    def test_add_replay_does_not_roll_back_the_chart_table(self):
        self._seed()
        add = _document(
            [_item(itemId="extra-001", itemName="补录费用",
                   expenseScope="虚构补录费用", startPeriod="2026-12",
                   endPeriod="2027-06", amountPerOccurrence="300.00")],
            period="2026-11",
            effective="2026-12",
            policy=False,
            accounts=[{"code": EXPENSE, "name": "Original chart label"}],
        )
        add_path = self._write("add-extra.json", add)
        self.assertEqual(self._basis("add", add_path)[0], 0)
        update = _document(
            [{"itemId": "extra-001", "amountPerOccurrence": "310.00"}],
            period="2027-01",
            effective="2027-01",
            policy=False,
            accounts=[{"code": EXPENSE, "name": "Updated chart label"}],
        )
        update_path = self._write("update-extra.json", update)
        self.assertEqual(self._basis("update", update_path)[0], 0)
        current = self._read_bytes(self._basis_file())
        code, text = self._basis("add", add_path)
        self.assertEqual(code, 0, text)
        self.assertIn("unchanged", text)
        self.assertEqual(self._read_bytes(self._basis_file()), current)
        with open(self._basis_file(), "rb") as handle:
            basis = json.loads(handle.read().decode("utf-8"))
        self.assertEqual(basis["accounts"][0]["name"], "Updated chart label")


class BasisUpdateTest(_Base):
    def _seed(self):
        path = self._write("batch.json", _document([_item()]))
        out = os.path.join(self.root, "seed")
        code, text = self._accrue("2026-01", out, input_path=path, save=True)
        self.assertEqual(code, 0, text)

    def test_amount_change_preserves_history_and_recomputes_cumulative(self):
        self._seed()
        march = os.path.join(self.root, "mar")
        self._accrue("2026-03", march)
        march_before = self._read_bytes(
            os.path.join(march, "periodic-batch-result.json")
        )
        old_detail = self._detail(self._result(march), "rent-001")
        self.assertEqual(old_detail["periodAccrual"], "1200.00")
        self.assertEqual(old_detail["cumulativeAccrued"], "3600.00")

        update = self._write(
            "update.json",
            _document(
                [_item(amountPerOccurrence="1500.00")],
                period="2026-04",
                effective="2026-04",
                policy=False,
            ),
        )
        code, text = self._basis("update", update)
        self.assertEqual(code, 0, text)

        # A month before the effective period is untouched.
        march_again = os.path.join(self.root, "mar-again")
        self._accrue("2026-03", march_again)
        self.assertEqual(
            self._read_bytes(os.path.join(march_again, "periodic-batch-result.json")),
            march_before,
        )

        may = os.path.join(self.root, "may")
        self._accrue("2026-05", may)
        may_detail = self._detail(self._result(may), "rent-001")
        self.assertEqual(may_detail["effectivePeriod"], "2026-04")
        self.assertEqual(may_detail["periodAccrual"], "1500.00")
        # 3 months at 1200 plus 2 months at 1500.
        self.assertEqual(may_detail["cumulativeAccrued"], "6600.00")
        self.assertEqual(may_detail["occurrencesDone"], 5)
        self.assertEqual(may_detail["remainingOccurrences"], 7)

        with open(self._basis_file(), "rb") as handle:
            basis = json.loads(handle.read().decode("utf-8"))
        revisions = basis["items"][0]["revisions"]
        self.assertEqual(len(revisions), 2)
        self.assertEqual(revisions[0]["amountPerOccurrence"], "1200.00")
        self.assertEqual(revisions[0]["effectivePeriod"], "2026-01")
        self.assertEqual(revisions[1]["amountPerOccurrence"], "1500.00")
        self.assertEqual(revisions[1]["effectivePeriod"], "2026-04")

        december = os.path.join(self.root, "dec")
        self._accrue("2026-12", december)
        december_detail = self._detail(self._result(december), "rent-001")
        self.assertEqual(december_detail["cumulativeAccrued"], "17100.00")

    def test_update_requires_a_later_effective_period(self):
        self._seed()
        update = self._write(
            "update.json",
            _document(
                [_item(amountPerOccurrence="1500.00",
                       effectivePeriod="2026-04")],
                period="2026-04",
                policy=False,
            ),
        )
        self._basis("update", update)
        before = self._read_bytes(self._basis_file())

        missing = self._write(
            "missing.json",
            _document([_item(amountPerOccurrence="1600.00")],
                      period="2026-05", policy=False),
        )
        with self.assertRaises(EfsError) as caught:
            self._call(["basis", "--action", "update", "--state", self.state,
                        "--input", missing])
        self.assertIn("EFS_", caught.exception.code)

        early = self._write(
            "early.json",
            _document([_item(amountPerOccurrence="1600.00")],
                      period="2026-05", effective="2026-02", policy=False),
        )
        with self.assertRaises(EfsError) as caught:
            self._call(["basis", "--action", "update", "--state", self.state,
                        "--input", early])
        self.assertEqual(caught.exception.code, "EFS_PERIODIC_BATCH_CONFLICT")
        self.assertEqual(self._read_bytes(self._basis_file()), before)

    def test_update_same_effective_period_amends_the_recorded_revision(self):
        self._seed()
        amendment = self._write(
            "amend.json",
            _document([_item(amountPerOccurrence="1100.00")],
                      period="2026-01", effective="2026-01", policy=False),
        )
        code, _text = self._basis("update", amendment)
        self.assertEqual(code, 0)
        with open(self._basis_file(), "rb") as handle:
            basis = json.loads(handle.read().decode("utf-8"))
        revisions = basis["items"][0]["revisions"]
        self.assertEqual(len(revisions), 2)
        self.assertEqual(revisions[0]["effectivePeriod"], "2026-01")
        self.assertEqual(revisions[0]["amountPerOccurrence"], "1200.00")
        self.assertEqual(revisions[1]["effectivePeriod"], "2026-01")
        self.assertEqual(
            revisions[1]["amountPerOccurrence"], "1100.00"
        )
        out = os.path.join(self.root, "amended")
        self._accrue("2026-01", out)
        detail = self._detail(self._result(out), "rent-001")
        self.assertEqual(detail["periodAccrual"], "1100.00")
        self.assertEqual(detail["cumulativeAccrued"], "1100.00")

    def test_same_effective_amendment_keeps_pre_effective_history(self):
        init = self._write(
            "init-late-effective.json",
            _document([_item(effectivePeriod="2026-04")], period="2026-03"),
        )
        prior_out = os.path.join(self.root, "prior")
        code, text = self._accrue("2026-03", prior_out, input_path=init, save=True)
        self.assertEqual(code, 0, text)
        prior = self._detail(self._result(prior_out), "rent-001")
        self.assertEqual(prior["effectivePeriod"], "2026-01")
        self.assertEqual(prior["cumulativeAccrued"], "3600.00")
        prior_bytes = self._read_bytes(
            os.path.join(prior_out, "periodic-batch-result.json")
        )
        with open(self._basis_file(), "rb") as handle:
            basis = json.loads(handle.read().decode("utf-8"))
        revisions = basis["items"][0]["revisions"]
        self.assertEqual(len(revisions), 2)
        self.assertEqual(revisions[0]["effectivePeriod"], "2026-01")
        self.assertEqual(revisions[1]["effectivePeriod"], "2026-04")

        amendment = self._write(
            "amend-effective.json",
            _document(
                [_item(amountPerOccurrence="900.00", effectivePeriod="2026-04")],
                period="2026-03",
                policy=False,
            ),
        )
        code, _text = self._basis("update", amendment)
        self.assertEqual(code, 0)
        replay_out = os.path.join(self.root, "prior-replay")
        self._accrue("2026-03", replay_out)
        self.assertEqual(
            self._read_bytes(os.path.join(replay_out, "periodic-batch-result.json")),
            prior_bytes,
        )
        self.assertEqual(
            self._detail(self._result(replay_out), "rent-001")["cumulativeAccrued"],
            "3600.00",
        )

    def test_future_rename_does_not_change_historical_name(self):
        self._seed()
        before_out = os.path.join(self.root, "before-rename")
        self._accrue("2026-05", before_out)
        before_name = self._detail(self._result(before_out), "rent-001")["itemName"]
        rename = self._write(
            "rename.json",
            _document(
                [{"itemId": "rent-001", "itemName": "Later Name"}],
                period="2026-05",
                effective="2026-06",
                policy=False,
            ),
        )
        self.assertEqual(self._basis("update", rename)[0], 0)
        after_out = os.path.join(self.root, "after-rename")
        self._accrue("2026-05", after_out)
        self.assertEqual(
            self._detail(self._result(after_out), "rent-001")["itemName"],
            before_name,
        )
        june_out = os.path.join(self.root, "june-rename")
        self._accrue("2026-06", june_out)
        self.assertEqual(
            self._detail(self._result(june_out), "rent-001")["itemName"],
            "Later Name",
        )

    def test_frequency_change_reports_actual_occurrences(self):
        self._seed()
        change = self._write(
            "frequency.json",
            _document(
                [{"itemId": "rent-001", "frequency": "QUARTERLY",
                  "startPeriod": "2026-01"}],
                period="2026-06",
                effective="2026-07",
                policy=False,
            ),
        )
        self.assertEqual(self._basis("update", change)[0], 0)
        out = os.path.join(self.root, "frequency")
        self._accrue("2026-07", out)
        detail = self._detail(self._result(out), "rent-001")
        self.assertEqual(detail["periodAccrual"], "1200.00")
        self.assertEqual(detail["cumulativeAccrued"], "8400.00")
        self.assertEqual(detail["accruedOccurrences"], 7)
        self.assertEqual(detail["occurrencesDone"], 7)
        self.assertEqual(detail["remainingOccurrences"], 1)
        self.assertEqual(detail["totalOccurrences"], 8)
        self.assertEqual(detail["nextOccurrencePeriod"], "2026-10")

    def test_same_effective_first_amendment_cannot_create_pre_effective_accrual(self):
        init = self._write(
            "init-default.json", _document([_item()], period="2026-01")
        )
        seed_out = os.path.join(self.root, "seed")
        code, text = self._accrue("2026-01", seed_out, input_path=init, save=True)
        self.assertEqual(code, 0, text)
        before_out = os.path.join(self.root, "pre-before")
        self._accrue("2025-12", before_out)
        before = self._result(before_out)
        before_detail = self._detail(before, "rent-001")
        self.assertEqual(before_detail["status"], "not-started")
        self.assertEqual(before_detail["periodAccrual"], "0.00")
        self.assertEqual(before_detail["cumulativeAccrued"], "0.00")
        self.assertEqual(before["candidateVouchers"], [])

        amendment = _document(
            [{"itemId": "rent-001", "startPeriod": "2025-12",
              "itemName": "Earlier anchor"}],
            period="2026-01",
            effective="2026-01",
            policy=False,
        )
        amendment_path = self._write("earliest-amendment.json", amendment)
        self.assertEqual(self._basis("update", amendment_path)[0], 0)

        after_out = os.path.join(self.root, "pre-after")
        self._accrue("2025-12", after_out)
        after = self._result(after_out)
        after_detail = self._detail(after, "rent-001")
        self.assertEqual(after_detail["status"], "not-started")
        self.assertEqual(after_detail["periodAccrual"], "0.00")
        self.assertEqual(after_detail["cumulativeAccrued"], "0.00")
        self.assertEqual(after_detail["occurrencesDone"], 0)
        self.assertEqual(after["candidateVouchers"], [])
        self.assertEqual(
            self._read_bytes(os.path.join(after_out, "periodic-batch-result.json")),
            self._read_bytes(os.path.join(before_out, "periodic-batch-result.json")),
        )

    def test_frequency_change_keeps_last_actual_occurrence_period(self):
        self._seed()
        august_out = os.path.join(self.root, "august")
        self._accrue("2026-08", august_out)
        august = self._detail(self._result(august_out), "rent-001")
        self.assertEqual(august["status"], "accrued")
        self.assertEqual(august["lastOccurrencePeriod"], "2026-08")
        self.assertEqual(august["occurrencesDone"], 8)

        change = self._write(
            "sept-frequency.json",
            _document(
                [{"itemId": "rent-001", "startPeriod": "2026-01",
                  "frequency": "QUARTERLY"}],
                period="2026-08",
                effective="2026-09",
                policy=False,
            ),
        )
        self.assertEqual(self._basis("update", change)[0], 0)
        september_out = os.path.join(self.root, "september")
        self._accrue("2026-09", september_out)
        september = self._detail(self._result(september_out), "rent-001")
        self.assertEqual(september["status"], "not-scheduled")
        self.assertEqual(september["occurrencesDone"], 8)
        self.assertEqual(september["lastOccurrencePeriod"], "2026-08")
        self.assertEqual(september["nextOccurrencePeriod"], "2026-10")

    def test_effective_start_advance_accrues_after_effective_period(self):
        initial = _item(startPeriod="2026-06", effectivePeriod="2026-01")
        path = self._write(
            "advanced-start.json",
            _document([initial], period="2026-01"),
        )
        january_out = os.path.join(self.root, "advance-january")
        code, text = self._accrue("2026-01", january_out, input_path=path, save=True)
        self.assertEqual(code, 0, text)
        january_bytes = self._read_bytes(
            os.path.join(january_out, "periodic-batch-result.json")
        )
        update = self._write(
            "advance-start-update.json",
            _document(
                [{"itemId": "rent-001", "startPeriod": "2026-03"}],
                period="2026-01",
                effective="2026-02",
                policy=False,
            ),
        )
        self.assertEqual(self._basis("update", update)[0], 0)
        january_again = os.path.join(self.root, "advance-january-again")
        self._accrue("2026-01", january_again)
        self.assertEqual(
            self._read_bytes(
                os.path.join(january_again, "periodic-batch-result.json")
            ),
            january_bytes,
        )
        march = os.path.join(self.root, "advance-march")
        self._accrue("2026-03", march)
        march_row = self._detail(self._result(march), "rent-001")
        self.assertEqual(march_row["status"], "accrued")
        self.assertEqual(march_row["periodAccrual"], "1200.00")
        self.assertEqual(march_row["cumulativeAccrued"], "1200.00")
        self.assertEqual(march_row["occurrencesDone"], 1)
        june = os.path.join(self.root, "advance-june")
        self._accrue("2026-06", june)
        june_row = self._detail(self._result(june), "rent-001")
        self.assertEqual(june_row["cumulativeAccrued"], "4800.00")
        self.assertEqual(june_row["occurrencesDone"], 4)

    def test_same_effective_update_can_restore_a_superseded_value(self):
        self._seed()
        amendment = self._write(
            "to-1500.json",
            _document(
                [{"itemId": "rent-001", "amountPerOccurrence": "1500.00"}],
                period="2026-01",
                effective="2026-01",
                policy=False,
            ),
        )
        self.assertEqual(self._basis("update", amendment)[0], 0)
        jan = os.path.join(self.root, "jan-1500")
        self._accrue("2026-01", jan)
        self.assertEqual(
            self._detail(self._result(jan), "rent-001")["periodAccrual"],
            "1500.00",
        )
        snapshot = self._read_bytes(self._basis_file())
        code, text = self._basis("update", amendment)
        self.assertEqual(code, 0, text)
        self.assertIn("unchanged", text)
        self.assertEqual(self._read_bytes(self._basis_file()), snapshot)

        # An explicit instruction to go back to the value of a superseded
        # revision is a real change, not a replay.
        restore = self._write(
            "restore-1200.json",
            _document(
                [{"itemId": "rent-001", "amountPerOccurrence": "1200.00"}],
                period="2026-01",
                effective="2026-01",
                policy=False,
            ),
        )
        code, text = self._basis("update", restore)
        self.assertEqual(code, 0, text)
        self.assertIn("written", text)
        jan_restored = os.path.join(self.root, "jan-restored")
        self._accrue("2026-01", jan_restored)
        self.assertEqual(
            self._detail(self._result(jan_restored), "rent-001")["periodAccrual"],
            "1200.00",
        )
        feb = os.path.join(self.root, "feb-restored")
        self._accrue("2026-02", feb)
        self.assertEqual(
            self._detail(self._result(feb), "rent-001")["cumulativeAccrued"],
            "2400.00",
        )
        with open(self._basis_file(), "rb") as handle:
            basis = json.loads(handle.read().decode("utf-8"))
        amounts = [
            revision["amountPerOccurrence"]
            for revision in basis["items"][0]["revisions"]
        ]
        self.assertEqual(amounts[-1], "1200.00")
        self.assertIn("1500.00", amounts)

    def test_blocked_historical_month_is_not_an_actual_completion(self):
        invalid = self._write(
            "blocked-initial.json",
            _document([_item(accrualAccountCode=EXPENSE), dict(QUARTERLY)]),
        )
        jan_out = os.path.join(self.root, "blocked-january")
        code, text = self._accrue("2026-01", jan_out, input_path=invalid, save=True)
        self.assertEqual(code, 0, text)
        january = self._result(jan_out)
        self.assertEqual(january["status"], "partial_blocked")
        self.assertEqual(
            [item["itemId"] for item in january["blockedItems"]], ["rent-001"]
        )
        self.assertEqual(january["candidateVouchers"], [])
        january_bytes = self._read_bytes(
            os.path.join(jan_out, "periodic-batch-result.json")
        )

        repair = self._write(
            "repair-from-february.json",
            _document(
                [{"itemId": "rent-001", "accrualAccountCode": ACCRUAL}],
                period="2026-01",
                effective="2026-02",
                policy=False,
            ),
        )
        self.assertEqual(self._basis("update", repair)[0], 0)

        jan_again = os.path.join(self.root, "blocked-january-replay")
        self._accrue("2026-01", jan_again)
        self.assertEqual(
            self._read_bytes(
                os.path.join(jan_again, "periodic-batch-result.json")
            ),
            january_bytes,
        )

        feb_out = os.path.join(self.root, "first-valid-february")
        self._accrue("2026-02", feb_out)
        february = self._result(feb_out)
        rent = self._detail(february, "rent-001")
        self.assertEqual(rent["periodAccrual"], "1200.00")
        self.assertEqual(rent["cumulativeAccrued"], "1200.00")
        self.assertEqual(rent["occurrencesDone"], 1)
        self.assertEqual(rent["accruedOccurrences"], 1)
        self.assertEqual(rent["excludedOccurrences"], 1)
        self.assertEqual(rent["excludedOccurrencePeriods"], ["2026-01"])
        self.assertEqual(
            [warning["code"] for warning in february["warnings"]],
            ["EFS_PERIODIC_EXCLUDED_OCCURRENCES"],
        )
        self.assertEqual(february["voucherStatus"], "candidate")


class ScheduleStatusTest(_Base):
    def test_init_item_before_start_is_not_started_detail(self):
        path = self._write(
            "batch.json",
            _document([_item(startPeriod="2026-03", endPeriod="2026-08")]),
        )
        out = os.path.join(self.root, "before-start")
        self._accrue("2026-02", out, input_path=path, save=True)
        payload = self._result(out)
        self.assertEqual(payload["notEffectiveItemIds"], [])
        detail = self._detail(payload, "rent-001")
        self.assertEqual(detail["status"], "not-started")
        self.assertEqual(detail["periodAccrual"], "0.00")
        self.assertEqual(detail["cumulativeAccrued"], "0.00")
        self.assertEqual(detail["occurrencesDone"], 0)
        self.assertEqual(detail["nextOccurrencePeriod"], "2026-03")
        self.assertEqual(payload["voucherStatus"], "no_accrual")
        self.assertEqual(payload["candidateVouchers"], [])

    def test_not_started_not_scheduled_and_expired_are_zero(self):
        # ``ins-001`` is quarterly, so 2026-02 is a skipped month.
        path = self._write("batch.json", _document([_item(itemId="rent-001",
                                                          endPeriod="2026-02"),
                                                     dict(QUARTERLY)]))
        out = os.path.join(self.root, "out")
        self._accrue("2026-02", out, input_path=path, save=True)
        payload = self._result(out)
        self.assertEqual(self._detail(payload, "ins-001")["status"], "not-scheduled")
        self.assertEqual(self._detail(payload, "ins-001")["periodAccrual"], "0.00")

        # A later ``add`` whose schedule starts after the effective period is
        # genuinely not-started within the item's life.
        add = self._write(
            "add.json",
            _document(
                [_item(itemId="future-001", startPeriod="2026-06",
                       endPeriod="2026-08", amountPerOccurrence="700.00")],
                period="2026-03", effective="2026-04", policy=False,
            ),
        )
        self._basis("add", add)
        soon = os.path.join(self.root, "soon")
        self._accrue("2026-04", soon)
        future = self._detail(self._result(soon), "future-001")
        self.assertEqual(future["status"], "not-started")
        self.assertEqual(future["periodAccrual"], "0.00")
        self.assertEqual(future["cumulativeAccrued"], "0.00")
        self.assertEqual(future["nextOccurrencePeriod"], "2026-06")

        expired = os.path.join(self.root, "expired")
        self._accrue("2026-09", expired)
        payload = self._result(expired)
        future = self._detail(payload, "future-001")
        self.assertEqual(future["status"], "expired")
        self.assertEqual(future["periodAccrual"], "0.00")
        self.assertEqual(future["cumulativeAccrued"], "2100.00")
        self.assertEqual(future["occurrencesDone"], 3)
        self.assertEqual(future["remainingOccurrences"], 0)


class AccountsAndBlockingTest(_Base):
    def test_missing_account_still_computes_without_voucher(self):
        path = self._write(
            "batch.json",
            _document([_item(itemId="no-account-001", accrualAccountCode=None)]),
        )
        out = os.path.join(self.root, "out")
        self._accrue("2026-01", out, input_path=path, save=True)
        payload = self._result(out)
        self.assertEqual(payload["status"], "computed")
        self.assertEqual(payload["voucherStatus"], "accounts_incomplete")
        self.assertEqual(payload["candidateVouchers"], [])
        self.assertEqual(
            payload["missingAccounts"],
            [{"itemId": "no-account-001", "missing": ["accrualAccountCode"]}],
        )
        self.assertEqual(payload["totals"]["totalPeriodAccrual"], "1200.00")
        self.assertFalse(os.path.isfile(os.path.join(out, "voucher.json")))

    def test_payment_amortization_and_auto_reversal_are_rejected(self):
        for nature in ("PAYMENT", "AMORTIZATION"):
            path = self._write(
                "bad.json", _document([_item(nature=nature)])
            )
            with self.assertRaises(EfsError) as caught:
                self._call(["accrue", "--period", "2026-01", "--input", path,
                            "--out", os.path.join(self.root, "bad")])
            self.assertEqual(
                caught.exception.code, "EFS_PERIODIC_NATURE_UNSUPPORTED"
            )
        auto = self._write(
            "auto.json", _document([_item(reversalPolicy="AUTO_NEXT_PERIOD")])
        )
        with self.assertRaises(EfsError) as caught:
            self._call(["accrue", "--period", "2026-01", "--input", auto,
                        "--out", os.path.join(self.root, "auto")])
        self.assertEqual(
            caught.exception.code, "EFS_PERIODIC_REVERSAL_UNSUPPORTED"
        )

    def test_same_expense_and_accrual_account_blocks_the_batch(self):
        path = self._write(
            "batch.json",
            _document([_item(accrualAccountCode=EXPENSE), dict(QUARTERLY)]),
        )
        out = os.path.join(self.root, "out")
        self._accrue("2026-01", out, input_path=path, save=True)
        payload = self._result(out)
        self.assertEqual(payload["status"], "partial_blocked")
        self.assertEqual(payload["voucherStatus"], "blocked")
        self.assertEqual(payload["candidateVouchers"], [])
        self.assertEqual(
            [item["itemId"] for item in payload["blockedItems"]], ["rent-001"]
        )
        self.assertEqual(
            payload["blockedItems"][0]["error"]["code"],
            "EFS_PERIODIC_ACCOUNT_INVALID",
        )
        self.assertFalse(os.path.isfile(os.path.join(out, "voucher.json")))

    def test_amount_quantizing_to_zero_blocks_the_item(self):
        path = self._write(
            "batch.json",
            _document([_item(amountPerOccurrence="0.001"), dict(QUARTERLY)]),
        )
        out = os.path.join(self.root, "out")
        self._accrue("2026-01", out, input_path=path, save=True)
        payload = self._result(out)
        self.assertEqual(payload["status"], "partial_blocked")
        self.assertEqual(payload["voucherStatus"], "blocked")
        self.assertEqual(
            payload["blockedItems"][0]["error"]["code"],
            "EFS_PERIODIC_AMOUNT_INVALID",
        )
        self.assertEqual(payload["totals"]["totalPeriodAccrual"], "900.00")

    def test_all_blocked_yields_blocked_status(self):
        path = self._write(
            "batch.json", _document([_item(accrualAccountCode=EXPENSE)])
        )
        out = os.path.join(self.root, "out")
        self._accrue("2026-01", out, input_path=path, save=True)
        payload = self._result(out)
        self.assertEqual(payload["status"], "blocked")
        self.assertEqual(payload["voucherStatus"], "blocked")
        self.assertEqual(payload["details"], [])
        self.assertEqual(payload["candidateVouchers"], [])

    def test_missing_required_amount_or_period_is_rejected(self):
        without_amount = _item()
        del without_amount["amountPerOccurrence"]
        path = self._write("no-amount.json", _document([without_amount]))
        with self.assertRaises(EfsError) as caught:
            self._call(["accrue", "--period", "2026-01", "--input", path,
                        "--out", os.path.join(self.root, "o")])
        self.assertEqual(caught.exception.code, "EFS_STRUCT_MISSING_FIELD")

        without_end = _item()
        del without_end["endPeriod"]
        path = self._write("no-end.json", _document([without_end]))
        with self.assertRaises(EfsError) as caught:
            self._call(["accrue", "--period", "2026-01", "--input", path,
                        "--out", os.path.join(self.root, "o")])
        self.assertEqual(caught.exception.code, "EFS_STRUCT_MISSING_FIELD")

        reversed_terms = self._write(
            "reversed.json",
            _document([_item(startPeriod="2026-06", endPeriod="2026-05")]),
        )
        with self.assertRaises(EfsError) as caught:
            self._call(["accrue", "--period", "2026-01", "--input",
                        reversed_terms, "--out", os.path.join(self.root, "o")])
        self.assertEqual(caught.exception.code, "EFS_PERIODIC_TERM_INVALID")


class IsolationTest(_Base):
    def test_company_and_ledger_are_strictly_isolated(self):
        path = self._write("batch.json", _document([_item()]))
        out = os.path.join(self.root, "ledger-001")
        code, text = self._accrue(
            "2026-01", out, input_path=path, save=True, ledger=LEDGER
        )
        self.assertEqual(code, 0, text)
        ledger_one = self._read_bytes(self._basis_file())

        # Another ledger under the same state root has no basis.
        other = self._subprocess_ok(
            ["accrue", "--period", "2026-01", "--state", self.state,
             "--company", COMPANY, "--ledger", "other-ledger", "--out",
             os.path.join(self.root, "other")]
        )
        self.assertEqual(other.returncode, 2)

        # Another ledger records the same itemId with different facts.
        payload = _document([_item(amountPerOccurrence="50.00")])
        payload["ledgerId"] = "other-ledger"
        other_doc = self._write("other.json", payload)

        out_two = os.path.join(self.root, "other-out")
        code, text = self._invoke(
            ["accrue", "--period", "2026-01", "--input", other_doc,
             "--save-basis", "--state", self.state, "--out", out_two]
        )
        self.assertEqual(code, 0, text)
        other_result = self._result(out_two)
        self.assertEqual(
            self._detail(other_result, "rent-001")["periodAccrual"], "50.00"
        )
        self.assertEqual(
            self._detail(self._result(out), "rent-001")["periodAccrual"], "1200.00"
        )
        self.assertEqual(self._read_bytes(self._basis_file()), ledger_one)
        other_basis = os.path.join(
            self.state, COMPANY, "other-ledger", "periodic-expense-accrual",
            "basis.json",
        )
        self.assertTrue(os.path.isfile(other_basis))

    def _subprocess_ok(self, arguments):
        environment = dict(os.environ)
        environment.pop("PYTHONPATH", None)
        environment.pop("PYTHONHOME", None)
        return subprocess.run(
            [sys.executable, "-I", "-B", "-S",
             os.path.join(SCRIPTS, "periodic_accrual.py")] + list(arguments),
            cwd=self.unrelated,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def test_input_identity_must_match_the_flags(self):
        path = self._write("batch.json", _document([_item()]))
        with self.assertRaises(EfsError) as caught:
            self._call(
                ["accrue", "--period", "2026-01", "--input", path,
                 "--company", "another-company", "--ledger", LEDGER,
                 "--out", os.path.join(self.root, "o")]
            )
        self.assertEqual(caught.exception.code, "EFS_PERIODIC_BATCH_IDENTITY_MISMATCH")

    def test_state_inside_the_installation_is_rejected(self):
        forbidden = os.path.join(ROOT, ".cache", "efs07-forbidden-state")
        path = self._write("batch.json", _document([_item()]))
        with self.assertRaises(EfsError) as caught:
            self._call(
                ["accrue", "--period", "2026-01", "--input", path,
                 "--save-basis", "--state", forbidden,
                 "--out", os.path.join(self.root, "o")]
            )
        self.assertEqual(
            caught.exception.code, "EFS_PERIODIC_BATCH_STATE_LAYOUT"
        )
        self.assertFalse(os.path.exists(forbidden))

    def test_symlinked_state_components_cannot_write_into_install(self):
        company = "symlink-company-xyz"
        ledger = "symlink-ledger-xyz"
        os.makedirs(self.state, exist_ok=True)
        os.symlink(ROOT, os.path.join(self.state, company), target_is_directory=True)
        document = _document([_item()])
        document["companyId"] = company
        document["ledgerId"] = ledger
        path = self._write("symlink-state.json", document)
        with self.assertRaises(EfsError) as caught:
            self._call(
                ["accrue", "--period", "2026-01", "--input", path,
                 "--save-basis", "--state", self.state,
                 "--out", os.path.join(self.root, "symlink-out")]
            )
        self.assertEqual(caught.exception.code, "EFS_PERIODIC_BATCH_STATE_LAYOUT")
        self.assertFalse(os.path.exists(os.path.join(ROOT, ledger)))

        # A linked ``runs`` directory is also rejected before anything is
        # written into the installation.
        other_state = os.path.join(self.root, "linked-runs-state")
        memory = os.path.join(
            other_state, company, ledger, "periodic-expense-accrual"
        )
        os.makedirs(memory)
        os.symlink(ROOT, os.path.join(memory, "runs"), target_is_directory=True)
        with self.assertRaises(EfsError) as caught:
            self._call(
                ["accrue", "--period", "2026-01", "--input", path,
                 "--save-basis", "--state", other_state,
                 "--out", os.path.join(self.root, "linked-runs-out")]
            )
        self.assertEqual(caught.exception.code, "EFS_PERIODIC_BATCH_STATE_LAYOUT")
        self.assertFalse(os.path.exists(os.path.join(ROOT, "2026-01.json")))

    def test_case_distinct_company_identities_coexist(self):
        lower_doc = _document([_item()])
        lower_path = self._write("lower.json", lower_doc)
        lower_out = os.path.join(self.root, "lower")
        code, text = self._accrue("2026-01", lower_out, input_path=lower_path, save=True)
        self.assertEqual(code, 0, text)
        lower_basis = self._basis_file()
        lower_bytes = self._read_bytes(lower_basis)

        upper_doc = _document([_item(amountPerOccurrence="99.00")])
        upper_doc["companyId"] = "DEMO-ACME"
        upper_path = self._write("upper.json", upper_doc)
        upper_out = os.path.join(self.root, "upper")
        code, text = self._accrue("2026-01", upper_out, input_path=upper_path, save=True)
        self.assertEqual(code, 0, text)

        encoded = batch._encode_identity("DEMO-ACME")
        self.assertTrue(encoded.startswith("~"))
        upper_basis = os.path.join(
            self.state, encoded, LEDGER, "periodic-expense-accrual", "basis.json"
        )
        self.assertTrue(os.path.isfile(upper_basis))
        self.assertEqual(
            json.loads(self._read_bytes(upper_basis).decode("utf-8"))["companyId"],
            "DEMO-ACME",
        )
        self.assertEqual(self._read_bytes(lower_basis), lower_bytes)

        lower_result = os.path.join(self.root, "lower-again")
        code, _text = self._invoke(
            ["accrue", "--period", "2026-01", "--state", self.state,
             "--company", COMPANY, "--ledger", LEDGER, "--out", lower_result]
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            self._detail(self._result(lower_result), "rent-001")["periodAccrual"],
            "1200.00",
        )
        upper_result = os.path.join(self.root, "upper-again")
        code, _text = self._invoke(
            ["accrue", "--period", "2026-01", "--state", self.state,
             "--company", "DEMO-ACME", "--ledger", LEDGER, "--out", upper_result]
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            self._detail(self._result(upper_result), "rent-001")["periodAccrual"],
            "99.00",
        )
        # Two account sets now make an unqualified state-only call ambiguous.
        code, _text = self._invoke(
            ["accrue", "--period", "2026-01", "--state", self.state,
             "--out", os.path.join(self.root, "ambiguous")]
        )
        self.assertEqual(code, 2)

    def test_legacy_literal_mixed_case_directory_is_reused(self):
        document = _document([_item()])
        document["companyId"] = "DEMO-ACME"
        path = self._write("legacy-upper.json", document)
        scratch = os.path.join(self.root, "scratch")
        code, text = self._invoke(
            ["accrue", "--period", "2026-01", "--input", path, "--save-basis",
             "--state", scratch, "--out", os.path.join(self.root, "scratch-out")]
        )
        self.assertEqual(code, 0, text)
        encoded = batch._encode_identity("DEMO-ACME")
        source = os.path.join(
            scratch, encoded, LEDGER, "periodic-expense-accrual", "basis.json"
        )
        legacy = os.path.join(self.state, "DEMO-ACME", LEDGER, "periodic-expense-accrual")
        os.makedirs(legacy)
        shutil.copyfile(source, os.path.join(legacy, "basis.json"))
        if "DEMO-ACME" not in os.listdir(self.state):
            self.skipTest("filesystem does not preserve literal directory case")
        out = os.path.join(self.root, "legacy-out")
        code, _text = self._invoke(
            ["accrue", "--period", "2026-01", "--state", self.state,
             "--company", "DEMO-ACME", "--ledger", LEDGER, "--out", out]
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            self._detail(self._result(out), "rent-001")["periodAccrual"],
            "1200.00",
        )
        self.assertTrue(
            os.path.isfile(os.path.join(legacy, "runs", "2026-01.json"))
        )
        self.assertFalse(os.path.exists(os.path.join(self.state, encoded)))

    def test_legacy_uppercase_literal_and_new_lowercase_coexist(self):
        upper = _document([_item(amountPerOccurrence="99.00")])
        upper["companyId"] = "DEMO-ACME"
        upper_path = self._write("legacy-upper-seed.json", upper)
        code, text = self._accrue(
            "2026-01", os.path.join(self.root, "legacy-upper"),
            input_path=upper_path, save=True,
        )
        self.assertEqual(code, 0, text)
        encoded = batch._encode_identity("DEMO-ACME")
        encoded_company = os.path.join(self.state, encoded)
        self.assertTrue(os.path.isdir(encoded_company))
        legacy_company = os.path.join(self.state, "DEMO-ACME")
        os.rename(encoded_company, legacy_company)
        legacy_basis = os.path.join(
            legacy_company, LEDGER, "periodic-expense-accrual", "basis.json"
        )
        self.assertTrue(os.path.isfile(legacy_basis))
        legacy_bytes = self._read_bytes(legacy_basis)
        if "DEMO-ACME" not in os.listdir(self.state):
            self.skipTest("filesystem does not preserve literal directory case")

        auto = os.path.join(self.root, "legacy-auto")
        self._accrue("2026-01", auto)
        self.assertEqual(
            self._detail(self._result(auto), "rent-001")["periodAccrual"], "99.00"
        )

        lower = _document([_item()])
        lower["companyId"] = "demo-acme"
        lower["ledgerId"] = LEDGER
        lower_path = self._write("legacy-lower-seed.json", lower)
        code, text = self._accrue(
            "2026-01", os.path.join(self.root, "legacy-lower"),
            input_path=lower_path, save=True,
        )
        self.assertEqual(code, 0, text)
        self.assertEqual(self._read_bytes(legacy_basis), legacy_bytes)
        forced = batch._encode_identity("demo-acme", force=True)
        self.assertTrue(os.path.isdir(os.path.join(self.state, forced)))

        lower_out = os.path.join(self.root, "legacy-lower-again")
        code, _text = self._invoke(
            ["accrue", "--period", "2026-01", "--state", self.state,
             "--company", "demo-acme", "--ledger", LEDGER, "--out", lower_out]
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            self._detail(self._result(lower_out), "rent-001")["periodAccrual"],
            "1200.00",
        )
        upper_out = os.path.join(self.root, "legacy-upper-again")
        code, _text = self._invoke(
            ["accrue", "--period", "2026-01", "--state", self.state,
             "--company", "DEMO-ACME", "--ledger", LEDGER, "--out", upper_out]
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            self._detail(self._result(upper_out), "rent-001")["periodAccrual"],
            "99.00",
        )

    def test_install_directory_case_alias_is_rejected(self):
        alias = os.path.join(
            os.path.dirname(ROOT), os.path.basename(ROOT).upper()
        )
        if not os.path.exists(alias) or not os.path.samefile(alias, ROOT):
            self.skipTest("case-insensitive volume alias is not available")
        state = os.path.join(alias, "efs07-install-case-alias-state")
        path = self._write("install-alias.json", _document([_item()]))
        try:
            with self.assertRaises(EfsError) as caught:
                self._call(
                    ["accrue", "--period", "2026-01", "--input", path,
                     "--save-basis", "--state", state,
                     "--out", os.path.join(self.root, "install-alias-out")]
                )
            self.assertEqual(
                caught.exception.code, "EFS_PERIODIC_BATCH_STATE_LAYOUT"
            )
            self.assertFalse(os.path.exists(state))
        finally:
            if os.path.exists(state):
                shutil.rmtree(state, True)

    def test_r4_archived_basis_without_source_version_is_readable(self):
        memory = os.path.join(
            self.state, "DEMO-ACME", "ledger-001",
            "periodic-expense-accrual",
        )
        os.makedirs(memory)
        basis_path = os.path.join(memory, "basis.json")
        with open(basis_path, "w", encoding="utf-8") as handle:
            handle.write(
                json.dumps(
                    R4_ARCHIVED_BASIS,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                + "\n"
            )
        before = self._read_bytes(basis_path)
        auto_out = os.path.join(self.root, "archived-auto")
        code, text = self._accrue("2026-02", auto_out)
        self.assertEqual(code, 0, text)
        archived = self._result(auto_out)
        self.assertEqual(self._detail(archived, "rent-001")["cumulativeAccrued"],
                         "198.00")
        explicit = os.path.join(self.root, "archived-explicit")
        code, _text = self._invoke(
            ["accrue", "--period", "2026-02", "--state", self.state,
             "--company", "DEMO-ACME", "--ledger", "ledger-001",
             "--out", explicit]
        )
        self.assertEqual(code, 0)
        code, _text = self._invoke(
            ["basis", "--action", "show", "--state", self.state,
             "--company", "DEMO-ACME", "--ledger", "ledger-001"]
        )
        self.assertEqual(code, 0)
        self.assertEqual(self._read_bytes(basis_path), before)

    def test_forced_encoded_company_is_reused_after_legacy_dir_removed(self):
        upper = _document([_item(amountPerOccurrence="99.00")])
        upper["companyId"] = "DEMO-ACME"
        upper["ledgerId"] = "ledger-001"
        upper_path = self._write("forced-upper.json", upper)
        code, text = self._accrue(
            "2026-01", os.path.join(self.root, "forced-upper"),
            input_path=upper_path, save=True,
        )
        self.assertEqual(code, 0, text)
        encoded = batch._encode_identity("DEMO-ACME")
        os.rename(os.path.join(self.state, encoded),
                  os.path.join(self.state, "DEMO-ACME"))
        lower = _document([_item()])
        lower["companyId"] = "demo-acme"
        lower["ledgerId"] = "ledger-001"
        lower_path = self._write("forced-lower.json", lower)
        code, text = self._accrue(
            "2026-01", os.path.join(self.root, "forced-lower"),
            input_path=lower_path, save=True,
        )
        self.assertEqual(code, 0, text)
        forced = batch._encode_identity("demo-acme", force=True)
        forced_basis = os.path.join(
            self.state, forced, "ledger-001", "periodic-expense-accrual",
            "basis.json",
        )
        self.assertTrue(os.path.isfile(forced_basis))
        forced_bytes = self._read_bytes(forced_basis)
        os.rename(os.path.join(self.state, "DEMO-ACME"),
                  os.path.join(self.root, "legacy-company-backup"))

        explicit = os.path.join(self.root, "forced-explicit")
        code, _text = self._invoke(
            ["accrue", "--period", "2026-02", "--state", self.state,
             "--company", "demo-acme", "--ledger", "ledger-001",
             "--out", explicit]
        )
        self.assertEqual(code, 0)
        self.assertEqual(self._detail(self._result(explicit), "rent-001")
                         ["cumulativeAccrued"], "2400.00")
        automatic = os.path.join(self.root, "forced-auto")
        code, text = self._accrue("2026-02", automatic)
        self.assertEqual(code, 0, text)
        self.assertEqual(self._detail(self._result(automatic), "rent-001")
                         ["cumulativeAccrued"], "2400.00")
        code, text = self._accrue(
            "2026-01", os.path.join(self.root, "forced-reinit"),
            input_path=lower_path, save=True,
        )
        self.assertEqual(code, 0, text)
        self.assertEqual(self._read_bytes(forced_basis), forced_bytes)
        self.assertFalse(os.path.isdir(os.path.join(self.state, "demo-acme")))

    def test_forced_encoded_ledger_is_reused_after_legacy_dir_removed(self):
        company = "case-company"
        upper = _document([_item(amountPerOccurrence="99.00")])
        upper["companyId"] = company
        upper["ledgerId"] = "LEDGER-001"
        upper_path = self._write("forced-ledger-upper.json", upper)
        code, text = self._accrue(
            "2026-01", os.path.join(self.root, "fl-upper"),
            input_path=upper_path, save=True,
        )
        self.assertEqual(code, 0, text)
        company_path = os.path.join(self.state, company)
        encoded = batch._encode_identity("LEDGER-001")
        os.rename(os.path.join(company_path, encoded),
                  os.path.join(company_path, "LEDGER-001"))
        lower = _document([_item()])
        lower["companyId"] = company
        lower["ledgerId"] = "ledger-001"
        lower_path = self._write("forced-ledger-lower.json", lower)
        code, text = self._accrue(
            "2026-01", os.path.join(self.root, "fl-lower"),
            input_path=lower_path, save=True,
        )
        self.assertEqual(code, 0, text)
        forced = batch._encode_identity("ledger-001", force=True)
        forced_basis = os.path.join(
            company_path, forced, "periodic-expense-accrual", "basis.json"
        )
        self.assertTrue(os.path.isfile(forced_basis))
        forced_bytes = self._read_bytes(forced_basis)
        os.rename(os.path.join(company_path, "LEDGER-001"),
                  os.path.join(self.root, "legacy-ledger-backup"))

        explicit = os.path.join(self.root, "fl-explicit")
        code, _text = self._invoke(
            ["accrue", "--period", "2026-02", "--state", self.state,
             "--company", company, "--ledger", "ledger-001",
             "--out", explicit]
        )
        self.assertEqual(code, 0)
        self.assertEqual(self._detail(self._result(explicit), "rent-001")
                         ["cumulativeAccrued"], "2400.00")
        automatic = os.path.join(self.root, "fl-auto")
        code, text = self._accrue("2026-02", automatic)
        self.assertEqual(code, 0, text)
        code, text = self._accrue(
            "2026-01", os.path.join(self.root, "fl-reinit"),
            input_path=lower_path, save=True,
        )
        self.assertEqual(code, 0, text)
        self.assertEqual(self._read_bytes(forced_basis), forced_bytes)
        self.assertFalse(
            os.path.isdir(os.path.join(company_path, "ledger-001"))
        )

    def test_identity_but_invalid_neighbor_basis_is_skipped(self):
        seed_path = self._write("valid-seed.json", _document([_item()]))
        code, text = self._accrue(
            "2026-01", os.path.join(self.root, "valid-seed"),
            input_path=seed_path, save=True,
        )
        self.assertEqual(code, 0, text)
        bad = os.path.join(
            self.state, "other", "other", "periodic-expense-accrual"
        )
        os.makedirs(bad)
        with open(os.path.join(bad, "basis.json"), "w", encoding="utf-8") as handle:
            handle.write('{"companyId":"other","ledgerId":"other"}\n')
        automatic = os.path.join(self.root, "invalid-object-auto")
        code, text = self._accrue("2026-02", automatic)
        self.assertEqual(code, 0, text)
        self.assertEqual(self._detail(self._result(automatic), "rent-001")
                         ["cumulativeAccrued"], "2400.00")
        with self.assertRaises(EfsError) as caught:
            self._call(
                ["basis", "--action", "show", "--state", self.state,
                 "--company", "other", "--ledger", "other"]
            )
        self.assertEqual(
            caught.exception.code, "EFS_STRUCT_MISSING_FIELD"
        )
        explicit = os.path.join(self.root, "invalid-object-explicit")
        code, _text = self._invoke(
            ["accrue", "--period", "2026-02", "--state", self.state,
             "--company", COMPANY, "--ledger", LEDGER, "--out", explicit]
        )
        self.assertEqual(code, 0)

    def test_dot_ledger_id_is_encoded_and_auto_discoverable(self):
        document = _document([_item()])
        document["ledgerId"] = "."
        path = self._write("dot-ledger.json", document)
        code, text = self._accrue(
            "2026-01", os.path.join(self.root, "dot-init"),
            input_path=path, save=True,
        )
        self.assertEqual(code, 0, text)
        encoded = batch._encode_identity(".")
        self.assertNotEqual(encoded, ".")
        company_path = os.path.join(self.state, COMPANY)
        self.assertTrue(os.path.isdir(os.path.join(company_path, encoded)))
        explicit = os.path.join(self.root, "dot-explicit")
        code, _text = self._invoke(
            ["accrue", "--period", "2026-02", "--state", self.state,
             "--company", COMPANY, "--ledger", ".", "--out", explicit]
        )
        self.assertEqual(code, 0)
        self.assertEqual(self._detail(self._result(explicit), "rent-001")
                         ["cumulativeAccrued"], "2400.00")
        automatic = os.path.join(self.root, "dot-auto")
        code, text = self._accrue("2026-02", automatic)
        self.assertEqual(code, 0, text)
        self.assertEqual(self._detail(self._result(automatic), "rent-001")
                         ["cumulativeAccrued"], "2400.00")
        code, text = self._accrue(
            "2026-01", os.path.join(self.root, "dot-reinit"),
            input_path=path, save=True,
        )
        self.assertEqual(code, 0, text)
        self.assertEqual(len(os.listdir(company_path)), 1)

    def test_invalid_forced_directory_does_not_shadow_valid_literal(self):
        document = _document([_item()])
        document["companyId"] = "demo-acme"
        document["ledgerId"] = "ledger-001"
        path = self._write("shadow-valid.json", document)
        code, text = self._accrue(
            "2026-01", os.path.join(self.root, "shadow-seed"),
            input_path=path, save=True,
        )
        self.assertEqual(code, 0, text)
        real_basis = os.path.join(
            self.state, "demo-acme", "ledger-001",
            "periodic-expense-accrual", "basis.json",
        )
        real_bytes = self._read_bytes(real_basis)
        bad = b'{"companyId":"demo-acme","ledgerId":"ledger-001"}\n'

        forced_company = os.path.join(
            self.state, "~9-demo-acme-0", "ledger-001",
            "periodic-expense-accrual",
        )
        os.makedirs(forced_company)
        invalid = os.path.join(forced_company, "basis.json")
        with open(invalid, "wb") as handle:
            handle.write(bad)
        for label, args in (("auto", ()),
                            ("explicit", ("--company", "demo-acme",
                                          "--ledger", "ledger-001"))):
            out = os.path.join(self.root, "shadow-company-" + label)
            code, _text = self._invoke(
                ["accrue", "--period", "2026-02", "--state", self.state,
                 "--out", out] + list(args)
            )
            self.assertEqual(code, 0)
            self.assertEqual(self._detail(self._result(out), "rent-001")
                             ["cumulativeAccrued"], "2400.00")
        self.assertEqual(self._read_bytes(real_basis), real_bytes)
        self.assertEqual(self._read_bytes(invalid), bad)
        os.unlink(invalid)
        code, text = self._accrue(
            "2026-01", os.path.join(self.root, "shadow-replay"),
            input_path=path, save=True,
        )
        self.assertEqual(code, 0, text)
        self.assertEqual(self._basis_count(), 1)

        forced_ledger = os.path.join(
            self.state, "demo-acme", "~a-ledger-001-0",
            "periodic-expense-accrual",
        )
        os.makedirs(forced_ledger)
        invalid_ledger = os.path.join(forced_ledger, "basis.json")
        with open(invalid_ledger, "wb") as handle:
            handle.write(bad)
        auto = os.path.join(self.root, "shadow-ledger-auto")
        self._accrue("2026-02", auto)
        self.assertEqual(self._detail(self._result(auto), "rent-001")
                         ["cumulativeAccrued"], "2400.00")
        os.unlink(invalid_ledger)
        self._accrue("2026-01", os.path.join(self.root, "shadow-ledger-replay"),
                     input_path=path, save=True)
        self.assertEqual(self._basis_count(), 1)

    def test_r5_collapsed_dot_ledger_is_read_in_place(self):
        collapsed = os.path.join(
            self.state, "demo-acme", "periodic-expense-accrual"
        )
        os.makedirs(collapsed)
        archived = json.loads(json.dumps(R4_ARCHIVED_BASIS))
        archived["companyId"] = "demo-acme"
        archived["ledgerId"] = "."
        basis_path = os.path.join(collapsed, "basis.json")
        with open(basis_path, "w", encoding="utf-8") as handle:
            handle.write(
                json.dumps(archived, ensure_ascii=False, separators=(",", ":"))
                + "\n"
            )
        before = self._read_bytes(basis_path)
        explicit = os.path.join(self.root, "collapsed-explicit")
        code, _text = self._invoke(
            ["accrue", "--period", "2026-02", "--state", self.state,
             "--company", "demo-acme", "--ledger", ".",
             "--out", explicit]
        )
        self.assertEqual(code, 0)
        self.assertEqual(self._detail(self._result(explicit), "rent-001")
                         ["cumulativeAccrued"], "198.00")
        automatic = os.path.join(self.root, "collapsed-auto")
        code, text = self._accrue("2026-02", automatic)
        self.assertEqual(code, 0, text)
        self.assertEqual(self._detail(self._result(automatic), "rent-001")
                         ["cumulativeAccrued"], "198.00")
        document = _document(
            [_item(amountPerOccurrence="99.00"),
             dict(QUARTERLY, amountPerOccurrence="900.00",
                  itemName="季度保险费")]
        )
        document["companyId"] = "demo-acme"
        document["ledgerId"] = "."
        document["accounts"] = archived["accounts"]
        input_path = self._write("collapsed-replay.json", document)
        code, text = self._accrue(
            "2026-01", os.path.join(self.root, "collapsed-replay"),
            input_path=input_path, save=True,
        )
        self.assertEqual(code, 0, text)
        self.assertEqual(self._read_bytes(basis_path), before)
        self.assertFalse(
            os.path.isdir(os.path.join(self.state, "demo-acme", "~1-.-0"))
        )
        self.assertEqual(self._basis_count(), 1)

    def test_company_must_be_resolved_per_full_ledger_identity(self):
        first = _document([_item()])
        first["companyId"] = "demo-acme"
        first["ledgerId"] = "ledger-001"
        first_path = self._write("split-first.json", first)
        code, text = self._accrue(
            "2026-01", os.path.join(self.root, "split-first"),
            input_path=first_path, save=True,
        )
        self.assertEqual(code, 0, text)
        second = _document([_item(amountPerOccurrence="37.00")])
        second["companyId"] = "demo-acme"
        second["ledgerId"] = "ledger-002"
        second_path = self._write("split-second.json", second)
        code, text = self._accrue(
            "2026-01", os.path.join(self.root, "split-second"),
            input_path=second_path, save=True,
        )
        self.assertEqual(code, 0, text)
        forced_company = os.path.join(self.state, "~9-demo-acme-0")
        os.makedirs(forced_company, exist_ok=True)
        os.rename(
            os.path.join(self.state, "demo-acme", "ledger-002"),
            os.path.join(forced_company, "ledger-002"),
        )
        forced_basis = os.path.join(
            forced_company, "ledger-002", "periodic-expense-accrual",
            "basis.json",
        )
        forced_bytes = self._read_bytes(forced_basis)

        explicit = os.path.join(self.root, "split-explicit")
        code, _text = self._invoke(
            ["accrue", "--period", "2026-02", "--state", self.state,
             "--company", "demo-acme", "--ledger", "ledger-002",
             "--out", explicit]
        )
        self.assertEqual(code, 0)
        self.assertEqual(self._detail(self._result(explicit), "rent-001")
                         ["cumulativeAccrued"], "74.00")
        code, text = self._accrue(
            "2026-01", os.path.join(self.root, "split-replay"),
            input_path=second_path, save=True,
        )
        self.assertEqual(code, 0, text)
        self.assertEqual(self._read_bytes(forced_basis), forced_bytes)
        self.assertFalse(
            os.path.isdir(
                os.path.join(self.state, "demo-acme", "ledger-002")
            )
        )

    def test_legacy_collapsed_uppercase_dot_survives_new_lowercase_dot(self):
        collapsed = os.path.join(
            self.state, "DEMO-ACME", "periodic-expense-accrual"
        )
        os.makedirs(collapsed)
        archived = json.loads(json.dumps(R4_ARCHIVED_BASIS))
        archived["ledgerId"] = "."
        old_basis = os.path.join(collapsed, "basis.json")
        with open(old_basis, "w", encoding="utf-8") as handle:
            handle.write(
                json.dumps(archived, ensure_ascii=False, separators=(",", ":"))
                + "\n"
            )
        old_bytes = self._read_bytes(old_basis)
        lower = _document([_item(amountPerOccurrence="17.00")])
        lower["companyId"] = "demo-acme"
        lower["ledgerId"] = "."
        lower_path = self._write("case-dot-lower.json", lower)
        code, text = self._accrue(
            "2026-01", os.path.join(self.root, "case-dot-lower"),
            input_path=lower_path, save=True,
        )
        self.assertEqual(code, 0, text)
        self.assertEqual(self._read_bytes(old_basis), old_bytes)

        old_out = os.path.join(self.root, "case-dot-old")
        code, _text = self._invoke(
            ["accrue", "--period", "2026-02", "--state", self.state,
             "--company", "DEMO-ACME", "--ledger", ".",
             "--out", old_out]
        )
        self.assertEqual(code, 0)
        self.assertEqual(self._detail(self._result(old_out), "rent-001")
                         ["cumulativeAccrued"], "198.00")
        new_out = os.path.join(self.root, "case-dot-new")
        code, _text = self._invoke(
            ["accrue", "--period", "2026-02", "--state", self.state,
             "--company", "demo-acme", "--ledger", ".",
             "--out", new_out]
        )
        self.assertEqual(code, 0)
        self.assertEqual(self._detail(self._result(new_out), "rent-001")
                         ["cumulativeAccrued"], "34.00")
        ambiguous = os.path.join(self.root, "case-dot-auto")
        code, _text = self._accrue("2026-02", ambiguous)
        self.assertEqual(code, 2)
        self.assertFalse(os.path.isdir(ambiguous))

    def test_empty_uppercase_company_alias_is_still_discovered(self):
        os.makedirs(os.path.join(self.state, "DEMO-ACME"))
        self.assertTrue(
            os.path.samefile(
                os.path.join(self.state, "DEMO-ACME"),
                os.path.join(self.state, "demo-acme"),
            )
        )
        document = _document([_item()])
        document["companyId"] = "demo-acme"
        document["ledgerId"] = "ledger-001"
        path = self._write("empty-alias-company.json", document)
        code, text = self._accrue(
            "2026-01", os.path.join(self.root, "empty-alias-company"),
            input_path=path, save=True,
        )
        self.assertEqual(code, 0, text)
        saved = os.path.join(
            self.state, "DEMO-ACME", "ledger-001",
            "periodic-expense-accrual", "basis.json",
        )
        self.assertTrue(os.path.isfile(saved))
        before = self._read_bytes(saved)
        automatic = os.path.join(self.root, "empty-alias-company-auto")
        code, text = self._accrue("2026-02", automatic)
        self.assertEqual(code, 0, text)
        self.assertEqual(self._detail(self._result(automatic), "rent-001")
                         ["cumulativeAccrued"], "2400.00")
        self.assertEqual(
            self._result(automatic)["companyId"], "demo-acme"
        )

        peer = _document([_item(amountPerOccurrence="37.00")])
        peer["companyId"] = "other-company"
        peer["ledgerId"] = "ledger-002"
        peer_path = self._write("empty-alias-peer.json", peer)
        self.assertEqual(
            self._accrue("2026-01", os.path.join(self.root, "empty-alias-peer"),
                         input_path=peer_path, save=True)[0],
            0,
        )
        code, _text = self._accrue(
            "2026-02", os.path.join(self.root, "empty-alias-ambiguous")
        )
        self.assertEqual(code, 2)
        self.assertEqual(self._read_bytes(saved), before)

    def test_empty_uppercase_ledger_alias_is_still_discovered(self):
        os.makedirs(os.path.join(self.state, "demo-acme", "LEDGER-001"))
        self.assertTrue(
            os.path.samefile(
                os.path.join(self.state, "demo-acme", "LEDGER-001"),
                os.path.join(self.state, "demo-acme", "ledger-001"),
            )
        )
        document = _document([_item()])
        document["companyId"] = "demo-acme"
        document["ledgerId"] = "ledger-001"
        path = self._write("empty-alias-ledger.json", document)
        code, text = self._accrue(
            "2026-01", os.path.join(self.root, "empty-alias-ledger"),
            input_path=path, save=True,
        )
        self.assertEqual(code, 0, text)
        saved = os.path.join(
            self.state, "demo-acme", "LEDGER-001",
            "periodic-expense-accrual", "basis.json",
        )
        self.assertTrue(os.path.isfile(saved))
        before = self._read_bytes(saved)
        automatic = os.path.join(self.root, "empty-alias-ledger-auto")
        code, text = self._accrue("2026-02", automatic)
        self.assertEqual(code, 0, text)
        self.assertEqual(self._detail(self._result(automatic), "rent-001")
                         ["cumulativeAccrued"], "2400.00")

        peer = _document([_item(amountPerOccurrence="37.00")])
        peer["companyId"] = "demo-acme"
        peer["ledgerId"] = "ledger-002"
        peer_path = self._write("empty-alias-ledger-peer.json", peer)
        self.assertEqual(
            self._accrue("2026-01", os.path.join(self.root, "el-peer"),
                         input_path=peer_path, save=True)[0],
            0,
        )
        code, _text = self._accrue(
            "2026-02", os.path.join(self.root, "el-ambiguous")
        )
        self.assertEqual(code, 2)
        self.assertEqual(self._read_bytes(saved), before)

    def test_unaddressable_backup_is_not_counted_in_auto_lookup(self):
        active = _document([_item()])
        active["companyId"] = "demo-acme"
        active["ledgerId"] = "ledger-001"
        active_path = self._write("resolvable-active.json", active)
        code, text = self._accrue(
            "2026-01", os.path.join(self.root, "resolvable-active"),
            input_path=active_path, save=True,
        )
        self.assertEqual(code, 0, text)
        active_basis = os.path.join(
            self.state, "demo-acme", "ledger-001",
            "periodic-expense-accrual", "basis.json",
        )
        before = self._read_bytes(active_basis)

        separate = os.path.join(self.root, "separate-state")
        peer = _document([_item(amountPerOccurrence="37.00")])
        peer["companyId"] = "peer"
        peer["ledgerId"] = "peer-ledger"
        peer_path = self._write("resolvable-peer.json", peer)
        code, _text = self._invoke(
            ["accrue", "--period", "2026-01", "--input", peer_path,
             "--save-basis", "--state", separate,
             "--out", os.path.join(self.root, "resolvable-peer")]
        )
        self.assertEqual(code, 0)
        shutil.copytree(
            os.path.join(separate, "peer"),
            os.path.join(self.state, "peer-backup"),
        )
        backup = os.path.join(
            self.state, "peer-backup", "peer-ledger",
            "periodic-expense-accrual", "basis.json",
        )
        backup_bytes = self._read_bytes(backup)

        automatic = os.path.join(self.root, "resolvable-auto")
        code, text = self._accrue("2026-02", automatic)
        self.assertEqual(code, 0, text)
        self.assertEqual(self._detail(self._result(automatic), "rent-001")
                         ["cumulativeAccrued"], "2400.00")
        self.assertEqual(self._result(automatic)["companyId"], "demo-acme")

        with self.assertRaises(EfsError) as caught:
            self._call(
                ["accrue", "--period", "2026-02", "--state", self.state,
                 "--company", "peer", "--ledger", "peer-ledger",
                 "--out", os.path.join(self.root, "resolvable-peer-out")]
            )
        self.assertEqual(caught.exception.code,
                         "EFS_PERIODIC_BATCH_BASIS_MISSING")
        self.assertEqual(self._read_bytes(active_basis), before)
        self.assertEqual(self._read_bytes(backup), backup_bytes)

    def test_linked_backup_is_neither_selectable_nor_auto_counted(self):
        active = _document([_item()])
        active["companyId"] = "demo-acme"
        active["ledgerId"] = "ledger-001"
        active_path = self._write("guarded-active.json", active)
        code, text = self._accrue(
            "2026-01", os.path.join(self.root, "guarded-active"),
            input_path=active_path, save=True,
        )
        self.assertEqual(code, 0, text)
        active_basis = os.path.join(
            self.state, "demo-acme", "ledger-001",
            "periodic-expense-accrual", "basis.json",
        )
        active_bytes = self._read_bytes(active_basis)

        separate = os.path.join(self.root, "guarded-separate")
        peer = _document([_item(amountPerOccurrence="37.00")])
        peer["companyId"] = "peer"
        peer["ledgerId"] = "peer-ledger"
        peer_path = self._write("guarded-peer.json", peer)
        code, _text = self._invoke(
            ["accrue", "--period", "2026-01", "--input", peer_path,
             "--save-basis", "--state", separate,
             "--out", os.path.join(self.root, "guarded-peer")]
        )
        self.assertEqual(code, 0)
        peer_basis = os.path.join(
            separate, "peer", "peer-ledger",
            "periodic-expense-accrual", "basis.json",
        )
        peer_bytes = self._read_bytes(peer_basis)

        link = os.path.join(self.state, "peer")
        os.symlink(os.path.join(separate, "peer"), link,
                   target_is_directory=True)
        with self.assertRaises(EfsError) as caught:
            self._call(
                ["accrue", "--period", "2026-02", "--state", self.state,
                 "--company", "peer", "--ledger", "peer-ledger",
                 "--out", os.path.join(self.root, "guarded-link-peer")]
            )
        self.assertEqual(caught.exception.code,
                         "EFS_PERIODIC_BATCH_STATE_LAYOUT")
        automatic = os.path.join(self.root, "guarded-link-auto")
        code, text = self._accrue("2026-02", automatic)
        self.assertEqual(code, 0, text)
        self.assertEqual(self._detail(self._result(automatic), "rent-001")
                         ["cumulativeAccrued"], "2400.00")
        show_code, show_text = self._invoke(
            ["basis", "--action", "show", "--state", self.state]
        )
        self.assertEqual(show_code, 0)
        self.assertIn("demo-acme", show_text)
        self.assertEqual(self._read_bytes(active_basis), active_bytes)
        self.assertEqual(self._read_bytes(peer_basis), peer_bytes)

        os.unlink(link)
        shutil.copytree(os.path.join(separate, "peer"), link)
        code, _text = self._accrue(
            "2026-02", os.path.join(self.root, "guarded-real-auto")
        )
        self.assertEqual(code, 2)
        peer_out = os.path.join(self.root, "guarded-real-peer")
        code, _text = self._invoke(
            ["accrue", "--period", "2026-02", "--state", self.state,
             "--company", "peer", "--ledger", "peer-ledger",
             "--out", peer_out]
        )
        self.assertEqual(code, 0)
        self.assertEqual(self._detail(self._result(peer_out), "rent-001")
                         ["cumulativeAccrued"], "74.00")
        os.rename(link, os.path.join(self.state, "peer-backup"))
        code, text = self._accrue(
            "2026-02", os.path.join(self.root, "guarded-backup-auto")
        )
        self.assertEqual(code, 0, text)
        self.assertEqual(self._detail(self._result(
            os.path.join(self.root, "guarded-backup-auto")), "rent-001")
            ["cumulativeAccrued"], "2400.00")

    def test_linked_runs_or_lock_makes_account_ineligible_for_auto(self):
        for kind in ("runs", "lock"):
            active = os.path.join(self.root, "sibling-active-" + kind)
            separate = os.path.join(self.root, "sibling-separate-" + kind)
            active_doc = _document([_item()])
            active_doc["companyId"] = "demo-acme"
            active_doc["ledgerId"] = "ledger-001"
            active_path = self._write("sibling-active-" + kind + ".json",
                                      active_doc)
            code, text = self._invoke(
                ["accrue", "--period", "2026-01", "--input", active_path,
                 "--save-basis", "--state", active,
                 "--out", os.path.join(self.root, "sibling-active-out-" + kind)]
            )
            self.assertEqual(code, 0, text)
            peer_doc = _document([_item(amountPerOccurrence="37.00")])
            peer_doc["companyId"] = "peer"
            peer_doc["ledgerId"] = "peer-ledger"
            peer_path = self._write("sibling-peer-" + kind + ".json", peer_doc)
            code, _text = self._invoke(
                ["accrue", "--period", "2026-01", "--input", peer_path,
                 "--save-basis", "--state", separate,
                 "--out", os.path.join(self.root, "sibling-peer-out-" + kind)]
            )
            self.assertEqual(code, 0)
            peer_module = os.path.join(
                separate, "peer", "peer-ledger",
                "periodic-expense-accrual",
            )
            shutil.copytree(
                os.path.join(separate, "peer"),
                os.path.join(active, "peer"),
            )
            copied = os.path.join(
                active, "peer", "peer-ledger", "periodic-expense-accrual"
            )
            if kind == "runs":
                target = os.path.join(copied, "runs")
                shutil.rmtree(target)
                os.symlink(os.path.join(peer_module, "runs"), target,
                           target_is_directory=True)
            else:
                target = os.path.join(copied, ".basis.lock")
                os.unlink(target)
                os.symlink(os.path.join(peer_module, ".basis.lock"), target)
            auto_out = os.path.join(self.root, "sibling-auto-" + kind)
            code, text = self._invoke(
                ["accrue", "--period", "2026-02", "--state", active,
                 "--out", auto_out]
            )
            self.assertEqual(code, 0, text)
            self.assertEqual(
                self._detail(self._result(auto_out), "rent-001")
                ["cumulativeAccrued"], "2400.00",
            )
            show_code, _show_text = self._invoke(
                ["basis", "--action", "show", "--state", active]
            )
            self.assertEqual(show_code, 0)
            with self.assertRaises(EfsError) as caught:
                self._call(
                    ["accrue", "--period", "2026-02", "--state", active,
                     "--company", "peer", "--ledger", "peer-ledger",
                     "--out", os.path.join(self.root,
                                           "sibling-explicit-" + kind)]
                )
            self.assertEqual(caught.exception.code,
                             "EFS_PERIODIC_BATCH_STATE_LAYOUT")

    def test_linked_historical_archive_does_not_change_auto_selection(self):
        active = _document([_item()])
        active["companyId"] = "demo-acme"
        active["ledgerId"] = "ledger-001"
        active_path = self._write("archive-active.json", active)
        code, text = self._accrue(
            "2026-01", os.path.join(self.root, "archive-active"),
            input_path=active_path, save=True,
        )
        self.assertEqual(code, 0, text)
        peer = _document([_item(amountPerOccurrence="37.00")])
        peer["companyId"] = "peer"
        peer["ledgerId"] = "peer-ledger"
        peer_path = self._write("archive-peer.json", peer)
        code, _text = self._accrue(
            "2026-01", os.path.join(self.root, "archive-peer"),
            input_path=peer_path, save=True,
        )
        self.assertEqual(code, 0)
        january = os.path.join(
            self.state, "peer", "peer-ledger",
            "periodic-expense-accrual", "runs", "2026-01.json",
        )
        backup = os.path.join(self.root, "immutable-january.json")
        os.rename(january, backup)
        os.symlink(backup, january)
        auto = os.path.join(self.root, "archive-auto-feb")
        code, _text = self._accrue("2026-02", auto)
        self.assertEqual(code, 2)
        show_code, _text = self._invoke(
            ["basis", "--action", "show", "--state", self.state]
        )
        self.assertEqual(show_code, 2)
        explicit_feb = os.path.join(self.root, "archive-peer-feb")
        code, _text = self._invoke(
            ["accrue", "--period", "2026-02", "--state", self.state,
             "--company", "peer", "--ledger", "peer-ledger",
             "--out", explicit_feb]
        )
        self.assertEqual(code, 0)
        self.assertEqual(self._detail(self._result(explicit_feb), "rent-001")
                         ["periodAccrual"], "37.00")
        show_peer, _text = self._invoke(
            ["basis", "--action", "show", "--state", self.state,
             "--company", "peer", "--ledger", "peer-ledger"]
        )
        self.assertEqual(show_peer, 0)
        with self.assertRaises(EfsError) as caught:
            self._call(
                ["accrue", "--period", "2026-01", "--state", self.state,
                 "--company", "peer", "--ledger", "peer-ledger",
                 "--out", os.path.join(self.root, "archive-peer-jan")]
            )
        self.assertEqual(caught.exception.code,
                         "EFS_PERIODIC_BATCH_STATE_LAYOUT")
        os.rename(os.path.join(self.state, "demo-acme"),
                  os.path.join(self.root, "detached-demo-acme"))
        unique = os.path.join(self.root, "archive-unique-feb")
        code, text = self._accrue("2026-02", unique)
        self.assertEqual(code, 0, text)
        self.assertEqual(self._result(unique)["companyId"], "peer")
        self.assertEqual(self._detail(self._result(unique), "rent-001")
                         ["periodAccrual"], "37.00")

    def test_wrong_layout_types_are_ineligible_and_rejected_consistently(self):
        for kind in ("lock-directory", "runs-regular-file"):
            active = os.path.join(self.root, "type-active-" + kind)
            active_doc = _document([_item()])
            active_doc["companyId"] = "demo-acme"
            active_doc["ledgerId"] = "ledger-001"
            active_path = self._write("type-active-" + kind + ".json",
                                      active_doc)
            code, text = self._invoke(
                ["accrue", "--period", "2026-01", "--input", active_path,
                 "--save-basis", "--state", active,
                 "--out", os.path.join(self.root, "type-active-out-" + kind)]
            )
            self.assertEqual(code, 0, text)
            peer_doc = _document([_item(amountPerOccurrence="37.00")])
            peer_doc["companyId"] = "peer"
            peer_doc["ledgerId"] = "peer-ledger"
            peer_path = self._write("type-peer-" + kind + ".json", peer_doc)
            code, _text = self._invoke(
                ["accrue", "--period", "2026-01", "--input", peer_path,
                 "--save-basis", "--state", active,
                 "--out", os.path.join(self.root, "type-peer-out-" + kind)]
            )
            self.assertEqual(code, 0)
            module = os.path.join(
                active, "peer", "peer-ledger",
                "periodic-expense-accrual",
            )
            if kind == "lock-directory":
                lock = os.path.join(module, ".basis.lock")
                os.unlink(lock)
                os.makedirs(lock)
            else:
                runs = os.path.join(module, "runs")
                shutil.rmtree(runs)
                with open(runs, "w", encoding="utf-8") as handle:
                    handle.write("not a directory")
            auto = os.path.join(self.root, "type-auto-" + kind)
            code, text = self._invoke(
                ["accrue", "--period", "2026-02", "--state", active,
                 "--out", auto]
            )
            self.assertEqual(code, 0, text)
            self.assertEqual(self._detail(self._result(auto), "rent-001")
                             ["cumulativeAccrued"], "2400.00")
            show_code, _text = self._invoke(
                ["basis", "--action", "show", "--state", active]
            )
            self.assertEqual(show_code, 0)
            for args in (
                ["accrue", "--period", "2026-02", "--state", active,
                 "--company", "peer", "--ledger", "peer-ledger",
                 "--out", os.path.join(self.root, "type-peer-exp-" + kind)],
                ["basis", "--action", "show", "--state", active,
                 "--company", "peer", "--ledger", "peer-ledger"],
            ):
                with self.assertRaises(EfsError) as caught:
                    self._call(args)
                self.assertEqual(caught.exception.code,
                                 "EFS_PERIODIC_BATCH_STATE_LAYOUT")

    def test_non_directory_state_root_is_a_controlled_layout_error(self):
        bad_root = os.path.join(self.root, "state-as-file")
        with open(bad_root, "w", encoding="utf-8") as handle:
            handle.write("not a state directory\n")
        child = os.path.join(bad_root, "child")
        input_path = self._write("state-type-input.json", _document([_item()]))
        for state in (bad_root, child):
            cases = (
                ["accrue", "--period", "2026-02", "--state", state,
                 "--out", os.path.join(self.root, "type-out-auto-" + os.path.basename(state))],
                ["accrue", "--period", "2026-02", "--state", state,
                 "--company", COMPANY, "--ledger", LEDGER,
                 "--out", os.path.join(self.root, "type-out-exp-" + os.path.basename(state))],
                ["basis", "--action", "show", "--state", state],
                ["basis", "--action", "show", "--state", state,
                 "--company", COMPANY, "--ledger", LEDGER],
                ["accrue", "--period", "2026-01", "--input", input_path,
                 "--save-basis", "--state", state,
                 "--out", os.path.join(self.root, "type-out-first-" + os.path.basename(state))],
            )
            for argv in cases:
                with self.assertRaises(EfsError) as caught:
                    self._call(argv)
                self.assertEqual(
                    caught.exception.code,
                    "EFS_PERIODIC_BATCH_STATE_LAYOUT",
                )
        self.assertEqual(
            self._read_bytes(bad_root), b"not a state directory\n"
        )
        self.assertFalse(os.path.exists(child))


class CompatibilityTest(_Base):
    def test_legacy_commands_are_still_registered(self):
        for name in ("run", "verify", "publish"):
            argv = [name, "--materials", "m", "--store", "s"]
            if name == "run":
                argv += ["--out", "o"]
            if name == "publish":
                argv += ["--confirmation", "c"]
            parsed = entry._parser().parse_args(argv)
            self.assertEqual(parsed.command, name)
        parsed = entry._parser().parse_args(
            ["accrue", "--period", "2026-01", "--out", "o"]
        )
        self.assertEqual(parsed.command, "accrue")

    def test_built_package_runs_the_new_entry_from_unrelated_cwd(self):
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import build_package as BP  # noqa: E402

        status, package, _manifest = BP.build(
            os.path.join(self.root, "dist"), "9.9.9-efs07", dev=True
        )
        self.assertIn(status, ("built", "rebuilt"))
        self.assertEqual(BP.verify_package(package), [])
        path = self._write("batch.json", _document([_item(), dict(QUARTERLY)]))
        out = os.path.join(self.root, "pkg-out")
        state = os.path.join(self.root, "pkg-state")
        environment = dict(os.environ)
        environment.pop("PYTHONPATH", None)
        environment.pop("PYTHONHOME", None)
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-S",
             os.path.join(package, "scripts", "periodic_accrual.py"),
             "accrue", "--period", "2026-01", "--input", path,
             "--save-basis", "--state", state, "--out", out],
            cwd=self.unrelated,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("status=computed", result.stdout)
        payload = self._result(out)
        self.assertEqual(payload["voucherStatus"], "candidate")
        self.assertTrue(
            os.path.isfile(
                os.path.join(
                    state, COMPANY, LEDGER, "periodic-expense-accrual", "basis.json"
                )
            )
        )


if __name__ == "__main__":
    unittest.main()

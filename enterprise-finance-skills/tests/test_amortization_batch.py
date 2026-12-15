"""EFS-R05 batch amortization entry, business memory and candidate voucher.

Every material here is invented and written to a temporary directory outside the
source tree. The checks drive the same public functions the CLI uses
(``run_basis`` / ``run_amortize``), so they cover parsing, versioning, isolation,
the shared calculation rule, effective-period revisions, carried historical
cumulative and the candidate voucher output.
"""

import contextlib
import decimal
import glob
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "enterprise-month-end", "scripts")
for _path in (ROOT, SCRIPTS):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import amortization  # noqa: E402
import amortization_batch as batch  # noqa: E402
from efs_core import errors as core_errors  # noqa: E402
from efs_core.errors import EfsError  # noqa: E402
from efs_core.voucher import parse_voucher  # noqa: E402

_UNSET = object()

COMPANY = "demo-amort-batch"
LEDGER = "ledger-amort-batch"
CURRENCY = "CNY"
EXPENSE = "6601"
ACCUMULATED = "1702"
ADMIN_EXPENSE = "6602"
ADMIN_ACCUMULATED = "1703"

POLICY = {
    "scale": 2,
    "rounding": "HALF_UP",
    "amortizationMethod": "STRAIGHT_LINE",
    "startRule": "MONTH_AFTER_IN_SERVICE",
    "endRule": "MATURITY_MONTH",
    "usageAccounts": [
        {
            "usage": "admin",
            "expenseAccountCode": ADMIN_EXPENSE,
            "accumulatedAmortizationCode": ADMIN_ACCUMULATED,
        },
        {
            "usage": "operations",
            "expenseAccountCode": EXPENSE,
            "accumulatedAmortizationCode": ACCUMULATED,
        },
    ],
}


def _item(
    object_id,
    category="INTANGIBLE_ASSET",
    usage="operations",
    original="36000.00",
    residual="0.00",
    term=36,
    in_service="2026-01",
    cumulative="9000.00",
    source="book_confirmed",
    **extra
):
    row = {
        "objectId": object_id,
        "objectName": "测试对象 " + object_id,
        "category": category,
        "usage": usage,
        "originalAmount": original,
        "residualValue": residual,
        "termMonths": term,
        "inServicePeriod": in_service,
        "baselineCumulativeAmortization": cumulative,
        "baselineSource": source,
    }
    row.update(extra)
    return row


def _two_items():
    return [
        _item("I-001"),
        _item(
            "D-001",
            category="LONG_TERM_DEFERRED_EXPENSE",
            usage="admin",
            original="12000.00",
            term=24,
            in_service="2026-06",
            cumulative="2000.00",
        ),
    ]


def _document(items, period="2026-11", effective=None, policy=POLICY):
    doc = {
        "schemaVersion": "efs/amortization-basis/v1",
        "companyId": COMPANY,
        "ledgerId": LEDGER,
        "currency": CURRENCY,
        "periodId": period,
        "accounts": [
            {"code": ACCUMULATED, "name": "累计摊销"},
            {"code": ADMIN_ACCUMULATED, "name": "长期待摊费用"},
            {"code": EXPENSE, "name": "管理费用-无形资产摊销"},
            {"code": ADMIN_EXPENSE, "name": "管理费用-长期待摊摊销"},
        ],
        "items": items,
    }
    if policy is not None:
        doc["policy"] = json.loads(json.dumps(policy))
    if effective is not None:
        doc["effectivePeriod"] = effective
    return doc


def _args(**overrides):
    base = {
        "action": None,
        "state": None,
        "input": None,
        "company": None,
        "ledger": None,
        "out": None,
        "period": None,
        "save_basis": False,
    }
    base.update(overrides)
    return types.SimpleNamespace(**base)


def _write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(obj, handle, ensure_ascii=False)


def _read_json(path):
    with open(path, "rb") as handle:
        return json.loads(handle.read().decode("utf-8"))


def _read_bytes(path):
    with open(path, "rb") as handle:
        return handle.read()


class BatchTestCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="efs-r05-batch-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.state = os.path.join(self.root, "state")
        self.out = os.path.join(self.root, "out")

    # -- helpers ---------------------------------------------------------

    def _document_file(self, doc, name="batch.json"):
        path = os.path.join(self.root, name)
        _write_json(path, doc)
        return path

    def _init(self, doc, name="init.json"):
        path = self._document_file(doc, name)
        return batch.run_basis(_args(action="init", state=self.state, input=path))

    def _add(self, doc, name="add.json"):
        path = self._document_file(doc, name)
        return batch.run_basis(_args(action="add", state=self.state, input=path))

    def _update(self, doc, name="update.json"):
        path = self._document_file(doc, name)
        return batch.run_basis(_args(action="update", state=self.state, input=path))

    def _amortize(
        self,
        period,
        out=None,
        state=_UNSET,
        document=None,
        save=False,
        company=COMPANY,
        ledger=LEDGER,
    ):
        out = out or os.path.join(self.root, "out-" + period)
        args = _args(
            period=period,
            out=out,
            state=self.state if state is _UNSET else state,
            company=company,
            ledger=ledger,
            save_basis=save,
        )
        if document is not None:
            args.input = self._document_file(document, "amortize-%s.json" % period)
        batch.run_amortize(args)
        return _read_json(os.path.join(out, "amortization-batch-result.json"))

    def _state_dir(self, company=COMPANY, ledger=LEDGER):
        return os.path.join(
            self.state,
            batch.state_component(company),
            batch.state_component(ledger),
            "generic-amortization",
        )

    def _basis_path(self, company=COMPANY, ledger=LEDGER):
        return os.path.join(self._state_dir(company, ledger), "basis.json")

    def _alt_state_dir(self, company=COMPANY, ledger=LEDGER):
        return os.path.join(
            self.state,
            batch.escaped_component(company),
            batch.escaped_component(ledger),
            "generic-amortization",
        )

    def _basis(self, company=COMPANY, ledger=LEDGER):
        return _read_json(self._basis_path(company, ledger))

    def _out_map(self, out):
        return {
            name: _read_bytes(os.path.join(out, name))
            for name in (
                "amortization-batch-result.json",
                "summary.md",
                "details.csv",
            )
        }


class VersionAndLayoutTest(BatchTestCase):
    def test_batch_version_is_its_own_and_legacy_stays(self):
        self.assertEqual(batch.MODULE_VERSION, "1.1.0")
        self.assertEqual(amortization.MODULE_VERSION, "1.0.0")

    def test_state_root_inside_installation_is_rejected(self):
        for candidate in (ROOT, SCRIPTS, os.path.join(ROOT, ".cache")):
            with self.assertRaises(EfsError) as caught:
                batch.resolve_state_root(candidate)
            self.assertEqual(caught.exception.code, batch.E_BATCH_LAYOUT)

    def test_batch_module_does_not_import_depreciation(self):
        with open(
            os.path.join(SCRIPTS, "amortization_batch.py"), "r", encoding="utf-8"
        ) as handle:
            source = handle.read()
        self.assertNotIn("import depreciation", source)
        self.assertNotIn("from depreciation", source)


class FirstImportTest(BatchTestCase):
    def test_first_import_one_call_saves_basis_calculates_and_vouches(self):
        document = _document(_two_items())
        path = self._document_file(document)
        batch.run_amortize(
            _args(
                period="2026-11",
                input=path,
                save_basis=True,
                state=self.state,
                out=self.out,
            )
        )
        result = _read_json(
            os.path.join(self.out, "amortization-batch-result.json")
        )
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["voucherStatus"], "candidate")
        self.assertFalse(result["posted"])
        self.assertEqual(result["moduleVersion"], "1.1.0")
        self.assertEqual(result["totals"]["totalPeriodAmortization"], "1500.00")
        self.assertEqual(result["totals"]["objectCount"], 2)
        amounts = {
            item["objectId"]: item["periodAmortization"]
            for item in result["details"]
        }
        self.assertEqual(amounts["I-001"], "1000.00")
        self.assertEqual(amounts["D-001"], "500.00")
        self.assertEqual(
            [item["objectId"] for item in result["details"]], ["D-001", "I-001"]
        )
        voucher = result["candidateVouchers"][0]
        parse_voucher(voucher)
        self.assertEqual(voucher["status"], "candidate")
        self.assertEqual(
            [(entry["accountCode"], entry["side"], entry["amount"]) for entry in voucher["entries"]],
            [
                (EXPENSE, "debit", "1000.00"),
                (ACCUMULATED, "credit", "1000.00"),
                (ADMIN_EXPENSE, "debit", "500.00"),
                (ADMIN_ACCUMULATED, "credit", "500.00"),
            ],
        )
        self.assertEqual(voucher["summary"], "2026-11 摊销计提")
        self.assertEqual(
            result["voucherGroups"],
            [
                {
                    "expenseAccountCode": EXPENSE,
                    "accumulatedAmortizationCode": ACCUMULATED,
                    "amount": "1000.00",
                    "objectIds": ["I-001"],
                },
                {
                    "expenseAccountCode": ADMIN_EXPENSE,
                    "accumulatedAmortizationCode": ADMIN_ACCUMULATED,
                    "amount": "500.00",
                    "objectIds": ["D-001"],
                },
            ],
        )
        for name in (
            "amortization-batch-result.json",
            "summary.md",
            "details.csv",
            "voucher.json",
        ):
            self.assertTrue(os.path.isfile(os.path.join(self.out, name)), name)
        self.assertNotIn('"posted": true', json.dumps(result, ensure_ascii=False))
        basis = self._basis()
        self.assertEqual(basis["schemaVersion"], "efs/amortization-basis/v1")
        self.assertEqual(basis["moduleVersion"], "1.1.0")
        self.assertEqual([item["objectId"] for item in basis["items"]], ["D-001", "I-001"])
        self.assertEqual(
            basis["items"][1]["revisions"][0]["baselinePeriod"], "2026-10"
        )
        self.assertEqual(
            basis["items"][1]["revisions"][0]["baselineMonthsAmortized"], 9
        )
        run = _read_json(
            os.path.join(
                self._state_dir(), "runs", "2026-11.json",
            )
        )
        self.assertEqual(run, result)
        self.assertIn("1500.00", open(os.path.join(self.out, "summary.md"), encoding="utf-8").read())
        csv_text = open(os.path.join(self.out, "details.csv"), encoding="utf-8").read()
        self.assertTrue(csv_text.startswith("objectId,objectName,category"))
        self.assertEqual(len([line for line in csv_text.splitlines() if line]), 3)

    def test_stateless_trial_writes_no_memory(self):
        document = _document(_two_items(), effective="2026-11")
        result = self._amortize("2026-11", state=None, document=document)
        self.assertEqual(result["totals"]["totalPeriodAmortization"], "1500.00")
        self.assertFalse(os.path.exists(self._basis_path()))

    def test_first_import_without_save_basis_is_rejected(self):
        document = _document(_two_items())
        path = self._document_file(document)
        with self.assertRaises(EfsError) as caught:
            batch.run_amortize(
                _args(period="2026-11", input=path, state=self.state, out=self.out)
            )
        self.assertEqual(caught.exception.code, batch.E_BATCH_BASIS_MISSING)
        self.assertFalse(os.path.exists(self._basis_path()))


class ContinuousUseTest(BatchTestCase):
    def _ready(self):
        self._init(_document(_two_items()))

    def test_next_month_and_cross_year_in_a_new_process(self):
        self._ready()
        basis_before = _read_bytes(self._basis_path())
        cli = os.path.join(SCRIPTS, "amortization_cli.py")
        unrelated = os.path.join(self.root, "unrelated-cwd")
        os.makedirs(unrelated)
        environment = dict(os.environ)
        environment.pop("PYTHONPATH", None)
        environment.pop("PYTHONHOME", None)
        for period, out_name in (("2026-12", "dec"), ("2027-01", "jan")):
            out = os.path.join(self.root, out_name)
            completed = subprocess.run(
                [
                    sys.executable, "-I", "-B", "-S", cli, "amortize",
                    "--period", period,
                    "--state", self.state,
                    "--company", COMPANY,
                    "--ledger", LEDGER,
                    "--out", out,
                ],
                cwd=unrelated,
                env=environment,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            result = _read_json(
                os.path.join(out, "amortization-batch-result.json")
            )
            self.assertEqual(result["status"], "computed")
            self.assertEqual(result["totals"]["totalPeriodAmortization"], "1500.00")
            self.assertTrue(
                all(item["openingBasis"] == "projected" for item in result["details"])
            )
        self.assertEqual(_read_bytes(self._basis_path()), basis_before)
        self.assertFalse(
            os.path.isfile(os.path.join(self.out, "unused.json"))
        )

    def test_recompute_same_month_is_idempotent_and_runs_are_not_a_base(self):
        self._ready()
        first = self._amortize("2026-11", out=os.path.join(self.root, "first"))
        second = self._amortize("2026-11", out=os.path.join(self.root, "second"))
        self.assertEqual(first, second)
        run_path = os.path.join(
            self._state_dir(), "runs", "2026-11.json"
        )
        with open(run_path, "w", encoding="utf-8") as handle:
            handle.write('{"corrupted": true}')
        third = self._amortize("2026-11", out=os.path.join(self.root, "third"))
        self.assertEqual(first, third)
        self.assertEqual(
            _read_json(run_path)["totals"]["totalPeriodAmortization"], "1500.00"
        )
        # A later month is derived from the basis, not from the saved run.
        december = self._amortize("2026-12", out=os.path.join(self.root, "dec"))
        self.assertEqual(december["totals"]["totalPeriodAmortization"], "1500.00")

    def test_recomputing_an_earlier_month_does_not_change_later_results(self):
        self._ready()
        later = self._amortize("2027-01", out=os.path.join(self.root, "jan"))
        basis_before = _read_bytes(self._basis_path())
        self._amortize("2026-11", out=os.path.join(self.root, "nov"))
        again = self._amortize("2027-01", out=os.path.join(self.root, "jan-2"))
        self.assertEqual(later, again)
        self.assertEqual(_read_bytes(self._basis_path()), basis_before)


class AddTest(BatchTestCase):
    def _ready(self):
        self._init(_document([_item("I-001")]))

    def test_add_new_item_is_listed_before_effective_and_included_after(self):
        self._ready()
        added = _document(
            [
                _item(
                    "N-001",
                    original="12000.00",
                    term=12,
                    in_service="2026-12",
                    cumulative="0.00",
                    source="initial_zero",
                )
            ],
            period="2027-01",
            effective="2027-01",
            policy=None,
        )
        added["items"][0]["baselinePeriod"] = "2026-12"
        self._add(added)
        december = self._amortize("2026-12", out=os.path.join(self.root, "dec"))
        self.assertEqual(december["notEffectiveObjectIds"], ["N-001"])
        self.assertEqual(
            [item["objectId"] for item in december["details"]], ["I-001"]
        )
        self.assertEqual(december["totals"]["totalPeriodAmortization"], "1000.00")
        january = self._amortize("2027-01", out=os.path.join(self.root, "jan"))
        self.assertEqual(january["notEffectiveObjectIds"], [])
        amounts = {
            item["objectId"]: item["periodAmortization"]
            for item in january["details"]
        }
        self.assertEqual(amounts, {"I-001": "1000.00", "N-001": "1000.00"})
        self.assertEqual(january["totals"]["totalPeriodAmortization"], "2000.00")

    def test_add_replay_is_idempotent_and_conflict_lists_fields(self):
        self._ready()
        added = _document(
            [
                _item(
                    "N-001",
                    original="12000.00",
                    term=12,
                    in_service="2026-12",
                    cumulative="0.00",
                    source="initial_zero",
                )
            ],
            period="2027-01",
            effective="2027-01",
            policy=None,
        )
        added["items"][0]["baselinePeriod"] = "2026-12"
        self._add(added)
        before = _read_bytes(self._basis_path())
        self._add(added, name="add-replay.json")
        self.assertEqual(_read_bytes(self._basis_path()), before)

        conflict = json.loads(json.dumps(added))
        conflict["items"][0]["originalAmount"] = "24000.00"
        with self.assertRaises(EfsError) as caught:
            self._add(conflict, name="add-conflict.json")
        self.assertEqual(caught.exception.code, batch.E_BATCH_CONFLICT)
        self.assertIn("originalAmount", caught.exception.message)
        self.assertEqual(_read_bytes(self._basis_path()), before)

    def test_add_requires_a_known_account_set(self):
        with self.assertRaises(EfsError) as caught:
            self._add(_document([_item("X-001")], effective="2026-11"))
        self.assertEqual(caught.exception.code, batch.E_BATCH_BASIS_MISSING)


class UpdateTest(BatchTestCase):
    def _ready(self):
        self._init(_document([_item("I-001")]))

    def test_update_amount_keeps_earlier_months_and_rebases_at_effective(self):
        self._ready()
        before_basis = self._basis()
        before = self._amortize("2026-11", out=os.path.join(self.root, "before"))
        update = _document(
            [{"objectId": "I-001", "originalAmount": "72000.00"}],
            period="2027-01",
            effective="2027-01",
            policy=None,
        )
        self._update(update)
        after = self._amortize("2026-11", out=os.path.join(self.root, "after"))
        self.assertEqual(before, after)
        after_basis = self._basis()
        self.assertEqual(
            after_basis["items"][0]["revisions"][0],
            before_basis["items"][0]["revisions"][0],
        )
        self.assertEqual(
            after_basis["items"][0]["revisions"][0]["effectivePeriod"], "2026-11"
        )
        december = self._amortize("2026-12", out=os.path.join(self.root, "dec"))
        self.assertEqual(december["details"][0]["periodAmortization"], "1000.00")
        january = self._amortize("2027-01", out=os.path.join(self.root, "jan"))
        item = january["details"][0]
        self.assertEqual(item["effectivePeriod"], "2027-01")
        self.assertEqual(item["originalAmount"], "72000.00")
        self.assertEqual(item["openingCumulative"], "11000.00")
        self.assertEqual(item["periodAmortization"], "2000.00")
        self.assertEqual(item["closingCumulative"], "13000.00")
        self.assertEqual(len(self._basis()["items"][0]["revisions"]), 2)
        # Same effective period appends a newer revision, keeping the original.
        same_period = _document(
            [{"objectId": "I-001", "expenseAccountCode": ADMIN_EXPENSE}],
            period="2027-01",
            effective="2027-01",
            policy=None,
        )
        self._update(same_period, name="update-in-place.json")
        revisions = self._basis()["items"][0]["revisions"]
        self.assertEqual(len(revisions), 2)
        self.assertEqual(revisions[-1]["expenseAccountCode"], ADMIN_EXPENSE)
        # A later effective period appends a new revision.
        later = _document(
            [{"objectId": "I-001", "termMonths": 60}],
            period="2027-02",
            effective="2027-02",
            policy=None,
        )
        self._update(later, name="update-later.json")
        self.assertEqual(len(self._basis()["items"][0]["revisions"]), 3)

    def test_update_requires_effective_period_and_rejects_earlier_one(self):
        self._ready()
        self._update(
            _document(
                [{"objectId": "I-001", "originalAmount": "72000.00"}],
                period="2027-01",
                effective="2027-01",
                policy=None,
            )
        )
        with self.assertRaises(EfsError):
            self._update(
                _document(
                    [{"objectId": "I-001", "originalAmount": "80000.00"}],
                    period="2027-01",
                    policy=None,
                ),
                name="no-effective.json",
            )
        with self.assertRaises(EfsError) as caught:
            self._update(
                _document(
                    [{"objectId": "I-001", "originalAmount": "80000.00"}],
                    period="2026-12",
                    effective="2026-12",
                    policy=None,
                ),
                name="early.json",
            )
        self.assertEqual(caught.exception.code, batch.E_BATCH_CONFLICT)
        basis = self._basis()
        self.assertEqual(
            basis["items"][0]["revisions"][-1]["originalAmount"], "72000.00"
        )

    def test_update_unknown_object_is_rejected(self):
        self._ready()
        with self.assertRaises(EfsError) as caught:
            self._update(
                _document(
                    [{"objectId": "MISSING", "originalAmount": "100.00"}],
                    period="2027-01",
                    effective="2027-01",
                    policy=None,
                )
            )
        self.assertEqual(caught.exception.code, batch.E_BATCH_CONFLICT)

    def test_update_replay_is_idempotent(self):
        self._ready()
        update = _document(
            [{"objectId": "I-001", "originalAmount": "72000.00"}],
            period="2027-01",
            effective="2027-01",
            policy=None,
        )
        self._update(update)
        before = _read_bytes(self._basis_path())
        first = self._amortize("2027-01", out=os.path.join(self.root, "jan-1"))
        self._update(update, name="update-replay.json")
        self.assertEqual(_read_bytes(self._basis_path()), before)
        second = self._amortize("2027-01", out=os.path.join(self.root, "jan-2"))
        self.assertEqual(first, second)

    def test_update_with_explicit_confirmed_baseline(self):
        self._ready()
        self._update(
            _document(
                [
                    {
                        "objectId": "I-001",
                        "baselinePeriod": "2026-12",
                        "baselineCumulativeAmortization": "11001.00",
                        "baselineSource": "book_confirmed",
                    }
                ],
                period="2027-01",
                effective="2027-01",
                policy=None,
            )
        )
        january = self._amortize("2027-01", out=os.path.join(self.root, "jan"))
        item = january["details"][0]
        self.assertEqual(item["openingBasis"], "book_confirmed")
        self.assertEqual(item["openingCumulative"], "11001.00")
        self.assertEqual(item["priorScheduleDelta"], "1.00")
        self.assertEqual(item["periodAmortization"], "1000.00")
        self.assertEqual(item["closingCumulative"], "12001.00")


class TailAndMaturityTest(BatchTestCase):
    def test_final_month_tops_up_and_maturity_is_zero(self):
        item = _item(
            "T-001",
            original="1000.00",
            residual="100.00",
            term=7,
            cumulative="0.00",
            source="initial_zero",
        )
        self._init(_document([item], period="2026-02"))
        first = self._amortize(
            "2026-02", out=os.path.join(self.root, "feb")
        )
        self.assertEqual(first["details"][0]["periodAmortization"], "128.57")
        final = self._amortize("2026-08", out=os.path.join(self.root, "aug"))
        detail = final["details"][0]
        self.assertTrue(detail["isFinalMonth"])
        self.assertEqual(detail["monthlyAmortization"], "128.57")
        self.assertEqual(detail["periodAmortization"], "128.58")
        self.assertEqual(detail["tailTopUp"], "0.01")
        self.assertEqual(detail["closingCumulative"], "900.00")
        self.assertEqual(detail["netCarryingAmount"], "100.00")
        self.assertEqual(detail["remainingMonths"], 0)
        self.assertEqual(final["totals"]["totalPeriodAmortization"], "128.58")
        self.assertTrue(os.path.isfile(os.path.join(self.root, "aug", "voucher.json")))
        after = self._amortize("2026-09", out=os.path.join(self.root, "aug"))
        self.assertEqual(after["details"][0]["status"], "no-amortization")
        self.assertEqual(after["details"][0]["periodAmortization"], "0.00")
        self.assertEqual(after["voucherStatus"], "no_amortization")
        self.assertEqual(after["candidateVouchers"], [])
        self.assertFalse(os.path.isfile(os.path.join(self.root, "aug", "voucher.json")))

    def test_negative_tail_absorbs_a_historical_over_opening(self):
        item = _item(
            "H-001",
            original="12000.00",
            term=12,
            in_service="2026-01",
            cumulative="9100.00",
        )
        self._init(_document([item]))
        november = self._amortize("2026-11", out=os.path.join(self.root, "nov"))
        detail = november["details"][0]
        self.assertEqual(detail["openingBasis"], "book_confirmed")
        self.assertEqual(detail["openingCumulative"], "9100.00")
        self.assertEqual(detail["theoreticalOpeningCumulative"], "9000.00")
        self.assertEqual(detail["priorScheduleDelta"], "100.00")
        self.assertEqual(detail["periodAmortization"], "1000.00")
        self.assertEqual(november["priorScheduleDeltas"][0]["delta"], "100.00")
        december = self._amortize("2026-12", out=os.path.join(self.root, "dec"))
        self.assertEqual(december["details"][0]["openingBasis"], "projected")
        self.assertEqual(december["details"][0]["openingCumulative"], "10100.00")
        final = self._amortize("2027-01", out=os.path.join(self.root, "fin"))
        detail = final["details"][0]
        self.assertTrue(detail["isFinalMonth"])
        self.assertEqual(detail["periodAmortization"], "900.00")
        self.assertEqual(detail["tailTopUp"], "-100.00")
        self.assertEqual(detail["closingCumulative"], "12000.00")


    def test_user_provided_baseline_source_is_preserved_and_projected(self):
        item = _item(
            "U-001",
            original="12000.00",
            term=12,
            cumulative="9100.00",
            source="user_provided",
        )
        self._init(_document([item]))
        november = self._amortize("2026-11", out=os.path.join(self.root, "nov"))
        detail = november["details"][0]
        self.assertEqual(detail["baselineSource"], "user_provided")
        self.assertEqual(detail["openingBasis"], "projected")
        self.assertEqual(detail["priorScheduleDelta"], "100.00")
        december = self._amortize("2026-12", out=os.path.join(self.root, "dec"))
        self.assertEqual(december["details"][0]["baselineSource"], "user_provided")
        self.assertEqual(december["details"][0]["openingBasis"], "projected")


class AccountsAndBlockingTest(BatchTestCase):
    def test_missing_usage_mapping_computes_but_does_not_vouch(self):
        policy = json.loads(json.dumps(POLICY))
        policy["usageAccounts"] = [
            item for item in policy["usageAccounts"] if item["usage"] != "operations"
        ]
        document = _document([_item("I-001")], policy=policy)
        result = self._amortize("2026-11", document=document, state=None)
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["voucherStatus"], "accounts_incomplete")
        self.assertEqual(result["candidateVouchers"], [])
        self.assertEqual(
            result["missingAccounts"],
            [
                {
                    "objectId": "I-001",
                    "missing": ["expenseAccountCode", "accumulatedAmortizationCode"],
                }
            ],
        )
        self.assertFalse(os.path.isfile(os.path.join(self.root, "out-2026-11", "voucher.json")))

    def test_item_account_override_completes_the_voucher(self):
        policy = json.loads(json.dumps(POLICY))
        policy["usageAccounts"] = []
        item = _item("I-001")
        item["expenseAccountCode"] = EXPENSE
        item["accumulatedAmortizationCode"] = ACCUMULATED
        result = self._amortize(
            "2026-11", document=_document([item], policy=policy), state=None
        )
        self.assertEqual(result["voucherStatus"], "candidate")
        self.assertEqual(result["candidateVouchers"][0]["status"], "candidate")

    def test_partial_block_lists_the_item_and_emits_no_partial_voucher(self):
        zero_base_item = _item(
            "Z-001",
            original="0.01",
            residual="0.00",
            term=12,
            cumulative="0.00",
            source="book_confirmed",
        )
        document = _document([_item("I-001"), zero_base_item])
        result = self._amortize("2026-11", document=document, state=None)
        self.assertEqual(result["status"], "partial_blocked")
        self.assertEqual(result["voucherStatus"], "blocked")
        self.assertEqual(result["candidateVouchers"], [])
        self.assertEqual([item["objectId"] for item in result["details"]], ["I-001"])
        self.assertEqual(
            [item["objectId"] for item in result["blockedItems"]], ["Z-001"]
        )
        self.assertFalse(os.path.isfile(os.path.join(self.root, "out-2026-11", "voucher.json")))
        self.assertEqual(result["totals"]["coveredAmortization"], "1000.00")
        self.assertEqual(result["totals"]["uncoveredObjectIds"], ["Z-001"])

    def test_all_blocked_when_no_in_effect_item_can_be_computed(self):
        document = _document(
            [
                _item(
                    "Z-001",
                    original="0.01",
                    residual="0.00",
                    term=12,
                    cumulative="0.00",
                )
            ]
        )
        result = self._amortize("2026-11", document=document, state=None)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["voucherStatus"], "blocked")

    def test_missing_required_amount_is_rejected_not_zeroed(self):
        item = _item("I-001")
        del item["originalAmount"]
        with self.assertRaises(EfsError):
            self._init(_document([item]))
        self.assertFalse(os.path.exists(self._basis_path()))

    def test_missing_policy_and_term_are_rejected(self):
        document = _document([_item("I-001")])
        del document["policy"]
        with self.assertRaises(EfsError):
            self._init(document, name="no-policy.json")
        item = _item("I-001")
        del item["termMonths"]
        with self.assertRaises(EfsError):
            self._init(_document([item]), name="no-term.json")
        self.assertFalse(os.path.exists(self._basis_path()))

    def test_invalid_row_blocks_only_that_item(self):
        document = _document([_item("I-001"), _item("R-001", residual="36000.00")])
        result = self._amortize("2026-11", document=document, state=None)
        self.assertEqual(result["status"], "partial_blocked")
        self.assertEqual([item["objectId"] for item in result["details"]], ["I-001"])
        self.assertEqual(
            [item["objectId"] for item in result["blockedItems"]], ["R-001"]
        )
        self.assertEqual(result["totals"]["coveredAmortization"], "1000.00")
        self.assertEqual(result["candidateVouchers"], [])
        self.assertFalse(
            os.path.isfile(os.path.join(self.root, "out-2026-11", "voucher.json"))
        )
        self.assertEqual(
            result["blockedItems"][0]["error"]["code"],
            amortization.E_AMORT_TERM_INVALID,
        )

    def test_invalid_row_alone_is_blocked(self):
        result = self._amortize(
            "2026-11",
            document=_document([_item("R-001", residual="36000.00")]),
            state=None,
        )
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["voucherStatus"], "blocked")

    def test_duplicate_object_id_is_rejected(self):
        items = _two_items()
        items.append(dict(items[0]))
        with self.assertRaises(EfsError) as caught:
            self._init(_document(items))
        self.assertEqual(caught.exception.code, batch.E_BATCH_DUPLICATE)


class AccountSideConflictTest(BatchTestCase):
    """P1-1: a non-zero line whose debit and credit resolve to the same account
    withholds the whole batch voucher, covering both the usage mapping and the
    object-level override, while every computed fact stays delivered."""

    CONFLICT_CODE = "EFS_AMORTIZATION_ACCOUNT_CONFLICT"

    def _normal_item(self, object_id="I-001"):
        """I-001 from the existing ``_two_items()`` normal coverage."""
        item = dict(_two_items()[0])
        item["objectId"] = object_id
        return item

    def _conflict_item(self, object_id="I-902"):
        item = self._normal_item(object_id)
        item["expenseAccountCode"] = "1702"
        item["accumulatedAmortizationCode"] = "1702"
        return item

    def _zero_item(self):
        item = _item(
            "Z-001",
            original="12000.00",
            term=12,
            in_service="2025-11",
            cumulative="12000.00",
        )
        item["expenseAccountCode"] = "1702"
        item["accumulatedAmortizationCode"] = "1702"
        return item

    def _missing_item(self):
        return _item("M-001", usage="grant")

    def _mapping_conflict_policy(self):
        policy = json.loads(json.dumps(POLICY))
        for entry in policy["usageAccounts"]:
            if entry["usage"] == "operations":
                entry["expenseAccountCode"] = "1702"
                entry["accumulatedAmortizationCode"] = "1702"
        return policy

    def _run(self, document, out):
        path = self._document_file(
            document, "stateless-%s.json" % os.path.basename(out)
        )
        batch.run_amortize(_args(period="2026-11", out=out, input=path))
        return _read_json(os.path.join(out, "amortization-batch-result.json"))

    def _conflict_warnings(self, result):
        return [
            warning
            for warning in result["warnings"]
            if warning["code"] == self.CONFLICT_CODE
        ]

    def test_v1_single_line_conflict_withholds_only_the_voucher(self):
        # I-001 is the existing normal-control fixture: the normal 1,000.00
        # period and 10,000.00 closing of the a.json facts are already covered by
        # the shared ``_two_items()`` assertions in
        # ``FirstImportTest.test_first_import_one_call_saves_basis_calculates_and_vouches``,
        # so this case only changes the resolved account codes to the conflict.
        conflict_out = os.path.join(self.root, "v1-conflict")
        conflict = self._run(
            _document([self._normal_item()], policy=self._mapping_conflict_policy()),
            conflict_out,
        )

        detail = conflict["details"][0]
        self.assertEqual(detail["openingCumulative"], "9000.00")
        self.assertEqual(detail["periodAmortization"], "1000.00")
        self.assertEqual(detail["closingCumulative"], "10000.00")
        self.assertEqual(detail["expenseAccountCode"], "1702")
        self.assertEqual(detail["accumulatedAmortizationCode"], "1702")
        # The aggregate equals the normal control of the same facts.
        self.assertEqual(conflict["totals"]["totalPeriodAmortization"], "1000.00")
        self.assertEqual(conflict["totals"]["totalClosingCumulative"], "10000.00")
        self.assertEqual(conflict["totals"]["coveredAmortization"], "1000.00")
        self.assertEqual(conflict["totals"]["totalNetCarryingAmount"], "26000.00")
        self.assertEqual(conflict["status"], "computed")
        self.assertEqual(conflict["voucherStatus"], "accounts_incomplete")
        self.assertFalse(conflict["posted"])
        self.assertEqual(len(conflict["details"]), 1)
        self.assertEqual(conflict["missingAccounts"], [])
        self.assertEqual(conflict["blockedItems"], [])
        self.assertEqual(conflict["candidateVouchers"], [])
        self.assertEqual(conflict["voucherTrace"], [])
        self.assertEqual(conflict["voucherGroups"], [])
        self.assertFalse(
            os.path.isfile(os.path.join(conflict_out, "voucher.json"))
        )
        self.assertTrue(
            os.path.isfile(os.path.join(conflict_out, "details.csv"))
        )

        warnings = self._conflict_warnings(conflict)
        self.assertEqual(len(warnings), 1)
        message = warnings[0]["message"]
        self.assertIn("I-001", message)
        self.assertIn("1702", message)
        self.assertIn("借", message)
        self.assertIn("贷", message)
        self.assertIn("重算", message)
        self.assertNotIn("计算错误", message)
        self.assertNotIn("金额错误", message)
        with open(
            os.path.join(conflict_out, "summary.md"), encoding="utf-8"
        ) as handle:
            summary = handle.read()
        self.assertIn(message, summary)
        self.assertIn("借贷冲突", summary)
        self.assertNotIn("科目不完整", summary)

    def test_v2_normal_and_conflict_rows_both_count_in_the_totals(self):
        out = os.path.join(self.root, "v2")
        result = self._run(
            _document(
                [
                    self._normal_item("I-001"),
                    self._conflict_item("I-902"),
                ]
            ),
            out,
        )
        self.assertEqual(
            [detail["objectId"] for detail in result["details"]],
            ["I-001", "I-902"],
        )
        # The object-level override wins over the distinct usage mapping.
        overridden = [
            detail for detail in result["details"] if detail["objectId"] == "I-902"
        ][0]
        self.assertEqual(overridden["expenseAccountCode"], "1702")
        self.assertEqual(overridden["accumulatedAmortizationCode"], "1702")
        self.assertEqual(result["totals"]["totalPeriodAmortization"], "2000.00")
        self.assertEqual(result["voucherStatus"], "accounts_incomplete")
        self.assertEqual(result["candidateVouchers"], [])
        self.assertFalse(os.path.isfile(os.path.join(out, "voucher.json")))
        self.assertEqual(result["missingAccounts"], [])
        self.assertEqual(result["blockedItems"], [])
        warnings = self._conflict_warnings(result)
        self.assertEqual(len(warnings), 1)
        self.assertIn("I-902", warnings[0]["message"])
        self.assertNotIn("I-001", warnings[0]["message"])

    def test_v3_missing_and_conflict_are_disclosed_together(self):
        out = os.path.join(self.root, "v3-mixed")
        result = self._run(
            _document([self._missing_item(), self._conflict_item()]), out
        )
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["voucherStatus"], "accounts_incomplete")
        self.assertEqual(
            result["missingAccounts"],
            [
                {
                    "objectId": "M-001",
                    "missing": [
                        "expenseAccountCode",
                        "accumulatedAmortizationCode",
                    ],
                }
            ],
        )
        self.assertEqual(len(self._conflict_warnings(result)), 1)
        self.assertFalse(os.path.isfile(os.path.join(out, "voucher.json")))

    def test_v3_zero_amount_conflict_row_does_not_block_a_normal_voucher(self):
        out = os.path.join(self.root, "v3-zero")
        result = self._run(
            _document([self._normal_item("I-001"), self._zero_item()]), out
        )
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["voucherStatus"], "candidate")
        self.assertEqual(result["totals"]["totalPeriodAmortization"], "1000.00")
        self.assertEqual(len(result["candidateVouchers"]), 1)
        self.assertEqual(self._conflict_warnings(result), [])
        self.assertEqual(
            [group["objectIds"] for group in result["voucherGroups"]],
            [["I-001"]],
        )
        self.assertTrue(os.path.isfile(os.path.join(out, "voucher.json")))

    def test_v3_all_zero_pure_missing_and_partial_block_keep_the_old_behaviour(
        self,
    ):
        zero_result = self._run(
            _document([self._zero_item()]),
            os.path.join(self.root, "v3-all-zero"),
        )
        self.assertEqual(zero_result["status"], "computed")
        self.assertEqual(zero_result["voucherStatus"], "no_amortization")
        self.assertEqual(zero_result["candidateVouchers"], [])
        self.assertEqual(self._conflict_warnings(zero_result), [])

        missing_result = self._run(
            _document([self._missing_item()]),
            os.path.join(self.root, "v3-pure-missing"),
        )
        self.assertEqual(missing_result["status"], "computed")
        self.assertEqual(missing_result["voucherStatus"], "accounts_incomplete")
        self.assertEqual(
            missing_result["missingAccounts"],
            [
                {
                    "objectId": "M-001",
                    "missing": [
                        "expenseAccountCode",
                        "accumulatedAmortizationCode",
                    ],
                }
            ],
        )
        self.assertEqual(self._conflict_warnings(missing_result), [])

        blocked_result = self._run(
            _document([self._conflict_item(), _item("R-001", residual="36000.00")]),
            os.path.join(self.root, "v3-blocked"),
        )
        self.assertEqual(blocked_result["status"], "partial_blocked")
        self.assertEqual(blocked_result["voucherStatus"], "blocked")
        self.assertEqual(blocked_result["candidateVouchers"], [])
        blocked_codes = [
            warning["code"] for warning in blocked_result["warnings"]
        ]
        self.assertIn("EFS_AMORTIZATION_BATCH_BLOCKED", blocked_codes)
        self.assertIn(self.CONFLICT_CODE, blocked_codes)

    def test_conflict_warning_is_one_per_conflicting_object(self):
        result = self._run(
            _document(
                [
                    self._conflict_item("I-902"),
                    self._conflict_item("I-903"),
                ]
            ),
            os.path.join(self.root, "per-object"),
        )
        warnings = self._conflict_warnings(result)
        self.assertEqual(len(warnings), 2)
        messages = sorted(warning["message"] for warning in warnings)
        self.assertIn("I-902", messages[0])
        self.assertIn("I-903", messages[1])

    def test_v4_the_same_output_directory_recovers_after_the_fix(self):
        out = os.path.join(self.root, "v4")
        voucher_path = os.path.join(out, "voucher.json")

        first = self._run(_document([self._normal_item()]), out)
        self.assertEqual(first["voucherStatus"], "candidate")
        self.assertTrue(os.path.isfile(voucher_path))

        conflict = self._run(_document([self._conflict_item()]), out)
        self.assertEqual(conflict["voucherStatus"], "accounts_incomplete")
        self.assertEqual(conflict["candidateVouchers"], [])
        self.assertFalse(os.path.isfile(voucher_path))

        corrected_item = self._conflict_item()
        corrected_item["expenseAccountCode"] = EXPENSE
        corrected_item["accumulatedAmortizationCode"] = ACCUMULATED
        corrected = self._run(_document([corrected_item]), out)
        self.assertEqual(corrected["voucherStatus"], "candidate")
        self.assertFalse(corrected["posted"])
        self.assertTrue(os.path.isfile(voucher_path))
        with open(voucher_path, encoding="utf-8") as handle:
            voucher = json.load(handle)
        self.assertEqual(voucher["status"], "candidate")
        debits = [entry for entry in voucher["entries"] if entry["side"] == "debit"]
        credits = [
            entry for entry in voucher["entries"] if entry["side"] == "credit"
        ]
        self.assertNotEqual(
            [entry["accountCode"] for entry in debits],
            [entry["accountCode"] for entry in credits],
        )
        self.assertEqual(
            sum(decimal.Decimal(entry["amount"]) for entry in debits),
            sum(decimal.Decimal(entry["amount"]) for entry in credits),
        )


class IsolationTest(BatchTestCase):
    def test_company_and_ledger_are_isolated_even_with_the_same_object_id(self):
        first = _document([_item("SAME-001")])
        self._init(first)
        other = _document(
            [
                _item(
                    "SAME-001",
                    original="48000.00",
                    term=24,
                    cumulative="18000.00",
                )
            ]
        )
        other["ledgerId"] = "ledger-other"
        other_path = self._document_file(other, "other.json")
        batch.run_basis(_args(action="init", state=self.state, input=other_path))
        first_result = self._amortize("2026-11", out=os.path.join(self.root, "first-out"))
        other_result = self._amortize(
            "2026-11",
            state=self.state,
            company=COMPANY,
            ledger="ledger-other",
            out=os.path.join(self.root, "other-out"),
        )
        self.assertEqual(first_result["details"][0]["periodAmortization"], "1000.00")
        self.assertEqual(other_result["details"][0]["periodAmortization"], "2000.00")
        self.assertEqual(
            other_result["details"][0]["openingCumulative"], "18000.00"
        )
        self.assertEqual(
            _read_json(self._basis_path(ledger="ledger-other"))["ledgerId"],
            "ledger-other",
        )
        self.assertEqual(
            self._basis()["items"][0]["revisions"][0]["baselineCumulativeAmortization"],
            "9000.00",
        )

    def test_cross_ledger_identity_in_the_input_is_rejected(self):
        document = _document([_item("I-001")])
        path = self._document_file(document)
        with self.assertRaises(EfsError) as caught:
            batch.run_basis(
                _args(
                    action="init",
                    state=self.state,
                    input=path,
                    company=COMPANY,
                    ledger="ledger-wrong",
                )
            )
        self.assertEqual(caught.exception.code, batch.E_BATCH_IDENTITY)

    def test_stored_basis_for_another_ledger_is_detected(self):
        self._init(_document([_item("I-001")]))
        with self.assertRaises(EfsError) as caught:
            self._amortize(
                "2026-11",
                company=COMPANY,
                ledger="ledger-missing",
                out=os.path.join(self.root, "missing-out"),
            )
        self.assertEqual(caught.exception.code, batch.E_BATCH_BASIS_MISSING)


class CliCompatibilityTest(BatchTestCase):
    def test_help_lists_both_the_batch_and_legacy_commands(self):
        cli = os.path.join(SCRIPTS, "amortization_cli.py")
        completed = subprocess.run(
            [sys.executable, "-I", "-B", "-S", cli, "--help"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=self.root,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        for name in ("run", "verify", "publish", "basis", "amortize"):
            self.assertIn(name, completed.stdout)

    def test_show_summarises_the_saved_basis(self):
        self._init(_document(_two_items()))
        summary_out = os.path.join(self.root, "show")
        self.assertEqual(
            batch.run_basis(
                _args(
                    action="show",
                    state=self.state,
                    company=COMPANY,
                    ledger=LEDGER,
                    out=summary_out,
                )
            ),
            0,
        )
        summary = _read_json(os.path.join(summary_out, "basis-summary.json"))
        self.assertEqual(summary["objectCount"], 2)
        self.assertTrue(all(item["accountsComplete"] for item in summary["items"]))


class VoucherPairAggregationTest(BatchTestCase):
    def test_shared_expense_keeps_account_pairs_separate(self):
        policy = json.loads(json.dumps(POLICY))
        for item in policy["usageAccounts"]:
            if item["usage"] == "admin":
                item["expenseAccountCode"] = EXPENSE
        result = self._amortize(
            "2026-11", document=_document(_two_items(), policy=policy), state=None
        )
        self.assertEqual(result["voucherStatus"], "candidate")
        self.assertEqual(
            result["voucherGroups"],
            [
                {
                    "expenseAccountCode": EXPENSE,
                    "accumulatedAmortizationCode": ACCUMULATED,
                    "amount": "1000.00",
                    "objectIds": ["I-001"],
                },
                {
                    "expenseAccountCode": EXPENSE,
                    "accumulatedAmortizationCode": ADMIN_ACCUMULATED,
                    "amount": "500.00",
                    "objectIds": ["D-001"],
                },
            ],
        )
        entries = [
            (entry["accountCode"], entry["side"], entry["amount"])
            for entry in result["candidateVouchers"][0]["entries"]
        ]
        self.assertEqual(
            entries,
            [
                (EXPENSE, "debit", "1000.00"),
                (ACCUMULATED, "credit", "1000.00"),
                (EXPENSE, "debit", "500.00"),
                (ADMIN_ACCUMULATED, "credit", "500.00"),
            ],
        )
        self.assertNotIn((EXPENSE, "debit", "1500.00"), entries)
        debit = sum(
            decimal.Decimal(entry["amount"])
            for entry in result["candidateVouchers"][0]["entries"]
            if entry["side"] == "debit"
        )
        credit = sum(
            decimal.Decimal(entry["amount"])
            for entry in result["candidateVouchers"][0]["entries"]
            if entry["side"] == "credit"
        )
        self.assertEqual(debit, credit)
        self.assertEqual(debit, decimal.Decimal("1500.00"))


class AddReplayTest(BatchTestCase):
    def _added(self):
        return _document(
            [
                _item(
                    "N-001",
                    original="12000.00",
                    term=12,
                    in_service="2026-12",
                    cumulative="0.00",
                    source="initial_zero",
                    baselinePeriod="2026-12",
                )
            ],
            period="2027-01",
            effective="2027-01",
            policy=None,
        )

    def test_name_only_add_conflicts_and_lists_object_name(self):
        self._init(_document([_item("I-001")]))
        added = self._added()
        self._add(added)
        before = _read_bytes(self._basis_path())
        renamed = json.loads(json.dumps(added))
        renamed["items"][0]["objectName"] = "冲突名称"
        with self.assertRaises(EfsError) as caught:
            self._add(renamed, name="name-conflict.json")
        self.assertEqual(caught.exception.code, batch.E_BATCH_CONFLICT)
        self.assertIn("objectName", caught.exception.message)
        self.assertEqual(_read_bytes(self._basis_path()), before)

    def test_original_add_replay_after_update_is_idempotent(self):
        self._init(_document([_item("I-001")]))
        added = self._added()
        self._add(added)
        self._update(
            _document(
                [{"objectId": "N-001", "originalAmount": "24000.00"}],
                period="2027-02",
                effective="2027-02",
                policy=None,
            ),
            name="update-added.json",
        )
        after_update = _read_bytes(self._basis_path())
        self._add(added, name="replay-original.json")
        self.assertEqual(_read_bytes(self._basis_path()), after_update)
        self.assertEqual(len(self._basis()["items"][1]["revisions"]), 2)


class FutureEffectivityTest(BatchTestCase):
    def test_future_rename_does_not_change_historical_outputs(self):
        self._init(_document([_item("I-001")]))
        before_out = os.path.join(self.root, "dec-before")
        self._amortize("2026-12", out=before_out)
        before = self._out_map(before_out)
        self._update(
            _document(
                [{"objectId": "I-001", "objectName": "未来名称"}],
                period="2027-03",
                effective="2027-03",
                policy=None,
            ),
            name="future-rename.json",
        )
        after_out = os.path.join(self.root, "dec-after")
        self._amortize("2026-12", out=after_out)
        self.assertEqual(before, self._out_map(after_out))
        future = self._amortize("2027-03", out=os.path.join(self.root, "mar"))
        self.assertEqual(future["details"][0]["objectName"], "未来名称")

    def test_null_effective_period_is_rejected_for_update_add_and_init(self):
        self._init(_document([_item("I-001")]))
        update = _document(
            [{"objectId": "I-001", "originalAmount": "72000.00"}],
            period="2027-01",
            effective="2027-01",
            policy=None,
        )
        update["effectivePeriod"] = None
        with self.assertRaises(EfsError):
            self._update(update, name="null-update.json")
        add = _document(
            [_item("N-001", original="12000.00", term=12)],
            period="2027-01",
            effective="2027-01",
            policy=None,
        )
        add["effectivePeriod"] = None
        with self.assertRaises(EfsError):
            self._add(add, name="null-add.json")
        fresh = os.path.join(self.root, "fresh-state")
        init = _document([_item("I-001")])
        init["effectivePeriod"] = None
        path = self._document_file(init, "null-init.json")
        with self.assertRaises(EfsError):
            batch.run_basis(_args(action="init", state=fresh, input=path))


class HistoryAndMaturityTest(BatchTestCase):
    def test_reaching_the_base_early_is_not_blocked(self):
        result = self._amortize(
            "2026-11",
            document=_document(
                [
                    _item(
                        "H-001",
                        original="1200.00",
                        term=12,
                        cumulative="1100.00",
                    )
                ]
            ),
            state=None,
        )
        self.assertEqual(result["status"], "computed")
        detail = result["details"][0]
        self.assertEqual(detail["periodAmortization"], "100.00")
        self.assertEqual(detail["closingCumulative"], "1200.00")
        self.assertEqual(detail["priorScheduleDelta"], "200.00")
        self.assertFalse(detail["isFinalMonth"])
        december = self._amortize(
            "2026-12",
            document=_document(
                [
                    _item(
                        "H-001",
                        original="1200.00",
                        term=12,
                        cumulative="1100.00",
                        baselinePeriod="2026-10",
                    )
                ],
                period="2026-12",
            ),
            state=None,
        )
        self.assertEqual(december["details"][0]["periodAmortization"], "0.00")
        self.assertEqual(december["details"][0]["status"], "no-amortization")
        self.assertEqual(december["voucherStatus"], "no_amortization")

    def test_first_calculation_after_maturity_backfills_the_tail(self):
        result = self._amortize(
            "2027-02",
            document=_document(
                [
                    _item(
                        "H-002",
                        original="1200.00",
                        term=12,
                        cumulative="900.00",
                        baselinePeriod="2026-10",
                    )
                ],
                period="2027-02",
            ),
            state=None,
        )
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["voucherStatus"], "no_amortization")
        self.assertEqual(result["blockedItems"], [])
        detail = result["details"][0]
        self.assertEqual(detail["periodAmortization"], "0.00")
        self.assertEqual(detail["openingCumulative"], "1200.00")
        self.assertEqual(detail["closingCumulative"], "1200.00")
        self.assertEqual(detail["priorScheduleDelta"], "0.00")

    def test_confirmed_underfunded_baseline_after_maturity_is_disclosed(self):
        result = self._amortize(
            "2027-02",
            document=_document(
                [
                    _item(
                        "H-003",
                        original="1200.00",
                        term=12,
                        cumulative="1100.00",
                        baselinePeriod="2027-01",
                    )
                ],
                period="2027-02",
            ),
            state=None,
        )
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["blockedItems"], [])
        detail = result["details"][0]
        self.assertEqual(detail["periodAmortization"], "0.00")
        self.assertEqual(detail["openingCumulative"], "1100.00")
        self.assertEqual(detail["closingCumulative"], "1100.00")
        self.assertEqual(detail["priorScheduleDelta"], "-100.00")
        self.assertEqual(detail["netCarryingAmount"], "100.00")


class MoneyPrecisionTest(BatchTestCase):
    def test_high_scale_amount_is_computed_exactly(self):
        original = "1.0000000000000000000000000001"
        policy = json.loads(json.dumps(POLICY))
        policy["scale"] = 28
        result = self._amortize(
            "2026-11",
            document=_document(
                [
                    _item(
                        "P-001",
                        original=original,
                        residual="0.0000000000000000000000000000",
                        term=1,
                        in_service="2026-10",
                        cumulative="0",
                        source="initial_zero",
                    )
                ],
                policy=policy,
            ),
            state=None,
        )
        self.assertEqual(result["status"], "computed")
        detail = result["details"][0]
        self.assertEqual(detail["periodAmortization"], original)
        self.assertEqual(detail["closingCumulative"], original)
        self.assertEqual(result["voucherStatus"], "candidate")

    def test_large_amount_is_computed_exactly(self):
        original = "1000000000000000000000000000.01"
        result = self._amortize(
            "2026-11",
            document=_document(
                [
                    _item(
                        "L-001",
                        original=original,
                        residual="0.00",
                        term=1,
                        in_service="2026-10",
                        cumulative="0.00",
                        source="initial_zero",
                    )
                ]
            ),
            state=None,
        )
        self.assertEqual(result["status"], "computed")
        detail = result["details"][0]
        self.assertEqual(detail["periodAmortization"], original)
        self.assertEqual(detail["closingCumulative"], original)
        self.assertEqual(result["totals"]["totalPeriodAmortization"], original)


class OneSidedAndRowBlockingTest(BatchTestCase):
    def test_one_sided_usage_mapping_still_computes(self):
        policy = json.loads(json.dumps(POLICY))
        policy["usageAccounts"] = [
            {"usage": "operations", "expenseAccountCode": EXPENSE}
        ]
        result = self._amortize(
            "2026-11",
            document=_document([_item("I-001")], policy=policy),
            state=None,
        )
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["voucherStatus"], "accounts_incomplete")
        self.assertEqual(result["details"][0]["periodAmortization"], "1000.00")
        self.assertEqual(
            result["missingAccounts"],
            [
                {
                    "objectId": "I-001",
                    "missing": ["accumulatedAmortizationCode"],
                }
            ],
        )
        self.assertFalse(
            os.path.isfile(os.path.join(self.root, "out-2026-11", "voucher.json"))
        )

    def test_item_override_completes_a_one_sided_mapping(self):
        policy = json.loads(json.dumps(POLICY))
        policy["usageAccounts"] = [
            {"usage": "operations", "expenseAccountCode": EXPENSE}
        ]
        item = _item("I-001")
        item["accumulatedAmortizationCode"] = ACCUMULATED
        result = self._amortize(
            "2026-11", document=_document([item], policy=policy), state=None
        )
        self.assertEqual(result["voucherStatus"], "candidate")

    def test_accounts_catalog_mismatch_is_a_warning_not_a_block(self):
        item = _item("I-001")
        item["expenseAccountCode"] = "9999"
        result = self._amortize(
            "2026-11", document=_document([item]), state=None
        )
        self.assertEqual(result["voucherStatus"], "candidate")
        codes = [warning["code"] for warning in result["warnings"]]
        self.assertIn("EFS_AMORTIZATION_ACCOUNT_NOT_IN_CHART", codes)
        warning = next(
            item
            for item in result["warnings"]
            if item["code"] == "EFS_AMORTIZATION_ACCOUNT_NOT_IN_CHART"
        )
        self.assertIn("9999", warning["message"])


class InstallAliasTest(BatchTestCase):
    def test_case_alias_of_installation_is_rejected(self):
        alias = ROOT.upper()
        if not (os.path.exists(alias) and os.path.samefile(ROOT, alias)):
            self.skipTest("filesystem distinguishes path case")
        with self.assertRaises(EfsError) as caught:
            batch.resolve_state_root(os.path.join(alias, "state-probe"))
        self.assertEqual(caught.exception.code, batch.E_BATCH_LAYOUT)
        self.assertFalse(os.path.exists(os.path.join(ROOT, "state-probe")))

    def test_symlink_to_installation_is_rejected(self):
        link = os.path.join(self.root, "install-link")
        os.symlink(ROOT, link)
        with self.assertRaises(EfsError) as caught:
            batch.resolve_state_root(os.path.join(link, "state-probe"))
        self.assertEqual(caught.exception.code, batch.E_BATCH_LAYOUT)


class DocsConsistencyTest(BatchTestCase):
    def test_documented_baseline_update_is_document_level(self):
        path = os.path.join(
            ROOT,
            "skills",
            "enterprise-month-end",
            "references",
            "batch-amortization.md",
        )
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        blocks = [
            json.loads(block)
            for block in re.findall(r"```json\n(.*?)\n```", text, re.S)
        ]
        baseline_item = blocks[-1]
        self.assertNotIn("effectivePeriod", baseline_item)
        self.assertEqual(
            set(baseline_item),
            {
                "objectId",
                "baselinePeriod",
                "baselineCumulativeAmortization",
                "baselineSource",
            },
        )
        self._init(_document([_item("I-001")]))
        self._update(
            _document(
                [baseline_item],
                period="2027-01",
                effective="2027-01",
                policy=None,
            )
        )
        result = self._amortize("2027-01", out=os.path.join(self.root, "jan"))
        self.assertEqual(result["details"][0]["openingBasis"], "book_confirmed")

    def test_module_readme_show_command_has_identity_selectors(self):
        path = os.path.join(
            ROOT,
            "skills",
            "enterprise-month-end",
            "references",
            "amortization",
            "README.md",
        )
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("--action add|update|show --state <state_root>", text)
        self.assertIn("--company <id> --ledger <id>", text)


class AddReplaySamePeriodTest(BatchTestCase):
    def test_same_period_rename_keeps_original_add_replayable(self):
        self._init(_document([_item("I-001")]))
        added = _document(
            [
                _item(
                    "N-001",
                    original="12000.00",
                    term=12,
                    in_service="2026-12",
                    cumulative="0.00",
                    source="initial_zero",
                    baselinePeriod="2026-12",
                )
            ],
            period="2027-01",
            effective="2027-01",
            policy=None,
        )
        self._add(added)
        self._update(
            _document(
                [{"objectId": "N-001", "objectName": "更正名称"}],
                period="2027-01",
                effective="2027-01",
                policy=None,
            ),
            name="rename-in-place.json",
        )
        record = self._basis()["items"][1]
        self.assertEqual(len(record["revisions"]), 1)
        self.assertEqual(record["revisions"][-1]["objectName"], "更正名称")
        archived = record["supersededRevisions"]
        self.assertEqual(len(archived), 1)
        self.assertEqual(archived[0]["objectName"], "测试对象 N-001")
        before = _read_bytes(self._basis_path())
        self._add(added, name="replay-original-after-rename.json")
        self.assertEqual(_read_bytes(self._basis_path()), before)
        conflict = json.loads(json.dumps(added))
        conflict["items"][0]["objectName"] = "另一个名称"
        with self.assertRaises(EfsError) as caught:
            self._add(conflict, name="name-conflict-after-rename.json")
        self.assertEqual(caught.exception.code, batch.E_BATCH_CONFLICT)
        self.assertIn("objectName", caught.exception.message)


class FutureAccountCatalogTest(BatchTestCase):
    def test_future_account_catalog_does_not_change_history(self):
        self._init(_document([_item("I-001")]))
        before_out = os.path.join(self.root, "nov-before")
        self._amortize("2026-11", out=before_out)
        before = self._out_map(before_out)
        update = _document(
            [{"objectId": "I-001"}],
            period="2027-03",
            effective="2027-03",
            policy=None,
        )
        update["accounts"] = [{"code": "1702", "name": "累计摊销"}]
        self._update(update, name="future-accounts.json")
        after_out = os.path.join(self.root, "nov-after")
        self._amortize("2026-11", out=after_out)
        self.assertEqual(before, self._out_map(after_out))
        basis = self._basis()
        self.assertEqual([entry["code"] for entry in basis["accounts"]], ["1702"])
        self.assertEqual(len(basis["accountRevisions"]), 2)


class RoundingAndOpeningBoundaryTest(BatchTestCase):
    def test_rounded_monthly_caps_at_the_base(self):
        self._init(
            _document(
                [
                    _item(
                        "R-001",
                        original="0.09",
                        term=6,
                        in_service="2026-10",
                        cumulative="0.00",
                        source="initial_zero",
                    )
                ]
            )
        )
        fifth = self._amortize("2027-03", out=os.path.join(self.root, "mar"))
        detail = fifth["details"][0]
        self.assertEqual(fifth["status"], "computed")
        self.assertEqual(detail["periodAmortization"], "0.01")
        self.assertEqual(detail["closingCumulative"], "0.09")
        self.assertEqual(detail["tailTopUp"], "-0.01")
        self.assertTrue(detail["cappedToBase"])
        self.assertTrue(detail["isFinalMonth"])
        last = self._amortize("2027-04", out=os.path.join(self.root, "apr"))
        self.assertEqual(last["details"][0]["periodAmortization"], "0.00")
        self.assertEqual(last["details"][0]["status"], "no-amortization")
        after = self._amortize("2027-05", out=os.path.join(self.root, "may"))
        self.assertEqual(after["voucherStatus"], "no_amortization")

    def test_confirmed_opening_above_schedule_caps_and_discloses(self):
        self._init(
            _document(
                [
                    _item(
                        "Q-001",
                        original="1200.00",
                        term=12,
                        cumulative="1150.00",
                    )
                ]
            )
        )
        november = self._amortize("2026-11", out=os.path.join(self.root, "nov"))
        detail = november["details"][0]
        self.assertEqual(november["status"], "computed")
        self.assertEqual(detail["openingCumulative"], "1150.00")
        self.assertEqual(detail["priorScheduleDelta"], "250.00")
        self.assertEqual(detail["periodAmortization"], "50.00")
        self.assertEqual(detail["closingCumulative"], "1200.00")
        self.assertEqual(detail["tailTopUp"], "-50.00")
        self.assertTrue(detail["cappedToBase"])
        december = self._amortize("2026-12", out=os.path.join(self.root, "dec"))
        self.assertEqual(december["details"][0]["periodAmortization"], "0.00")
        self.assertEqual(december["details"][0]["status"], "no-amortization")


class RowLevelInputBlockingTest(BatchTestCase):
    def _valid_second(self):
        return _item(
            "D-001",
            category="LONG_TERM_DEFERRED_EXPENSE",
            usage="admin",
            original="12000.00",
            term=24,
            in_service="2026-06",
            cumulative="2000.00",
        )

    def test_invalid_term_row_is_blocked_but_other_items_compute(self):
        document = _document(
            [_item("I-001", term=0), self._valid_second()]
        )
        result = self._amortize("2026-11", document=document, state=None)
        self.assertEqual(result["status"], "partial_blocked")
        self.assertEqual([item["objectId"] for item in result["details"]], ["D-001"])
        self.assertEqual(
            [item["objectId"] for item in result["blockedItems"]], ["I-001"]
        )
        self.assertEqual(
            result["blockedItems"][0]["error"]["code"], core_errors.E_VALUE_RANGE
        )
        self.assertEqual(result["totals"]["coveredAmortization"], "500.00")
        self.assertEqual(result["candidateVouchers"], [])
        self.assertFalse(
            os.path.isfile(os.path.join(self.root, "out-2026-11", "voucher.json"))
        )

    def test_duplicate_object_id_blocks_that_id_only(self):
        document = _document(
            [
                _item("I-001"),
                _item("I-001", original="37000.00"),
                self._valid_second(),
            ]
        )
        result = self._amortize("2026-11", document=document, state=None)
        self.assertEqual(result["status"], "partial_blocked")
        self.assertEqual([item["objectId"] for item in result["details"]], ["D-001"])
        self.assertEqual(
            [item["objectId"] for item in result["blockedItems"]], ["I-001"]
        )
        self.assertEqual(
            result["blockedItems"][0]["error"]["code"], batch.E_BATCH_DUPLICATE
        )
        self.assertEqual(result["candidateVouchers"], [])

    def test_all_rows_invalid_is_blocked(self):
        result = self._amortize(
            "2026-11",
            document=_document([_item("I-001", term=0)]),
            state=None,
        )
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["voucherStatus"], "blocked")


class CaseInsensitiveLedgerTest(BatchTestCase):
    def test_case_only_ledger_ids_coexist(self):
        self.assertNotEqual(
            batch.state_component("ledger-005"),
            batch.state_component("LEDGER-005"),
        )
        lower = _document([_item("S-001")])
        lower["ledgerId"] = "ledger-005"
        upper = _document(
            [
                _item(
                    "S-001",
                    original="72000.00",
                    term=36,
                    cumulative="18000.00",
                )
            ]
        )
        upper["ledgerId"] = "LEDGER-005"
        self._init(lower, name="lower.json")
        upper_path = self._document_file(upper, "upper.json")
        batch.run_basis(
            _args(action="init", state=self.state, input=upper_path)
        )
        self.assertTrue(
            os.path.isfile(self._basis_path(ledger="ledger-005"))
        )
        self.assertTrue(
            os.path.isfile(self._basis_path(ledger="LEDGER-005"))
        )
        lower_result = self._amortize(
            "2026-11",
            ledger="ledger-005",
            out=os.path.join(self.root, "lower-out"),
        )
        upper_result = self._amortize(
            "2026-11",
            ledger="LEDGER-005",
            out=os.path.join(self.root, "upper-out"),
        )
        self.assertEqual(
            lower_result["details"][0]["periodAmortization"], "1000.00"
        )
        self.assertEqual(
            upper_result["details"][0]["periodAmortization"], "2000.00"
        )
        self.assertEqual(
            _read_json(self._basis_path(ledger="LEDGER-005"))["ledgerId"],
            "LEDGER-005",
        )


class ShowSemanticsTest(BatchTestCase):
    def _documented_blocks(self):
        path = os.path.join(
            ROOT,
            "skills",
            "enterprise-month-end",
            "references",
            "batch-amortization.md",
        )
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        return [
            json.loads(block)
            for block in re.findall(r"```json\n(.*?)\n```", text, re.S)
        ]

    def _show(self, company, ledger):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            batch.run_basis(
                _args(
                    action="show",
                    state=self.state,
                    company=company,
                    ledger=ledger,
                )
            )
        return buffer.getvalue()

    def test_show_reports_latest_revision_after_a_baseline_update(self):
        first, addition, change, baseline = self._documented_blocks()
        company, ledger = first["companyId"], first["ledgerId"]
        self._init(first, name="docs-first.json")
        self._add(addition, name="docs-add.json")
        before = self._show(company, ledger)
        self.assertIn(
            "I-001 虚构软件著作权 effective=2026-11 baseline=2026-10 months=9",
            before,
        )
        update = _document(
            [baseline],
            period=change["periodId"],
            effective=change["effectivePeriod"],
            policy=None,
        )
        update["companyId"] = company
        update["ledgerId"] = ledger
        update["currency"] = first["currency"]
        self._update(update, name="docs-baseline.json")
        after = self._show(company, ledger)
        self.assertIn(
            "company=%s ledger=%s objects=3" % (company, ledger), after
        )
        self.assertIn(
            "I-001 虚构软件著作权 effective=2027-01 baseline=2026-12 months=11",
            after,
        )
        self.assertNotIn(
            "I-001 虚构软件著作权 effective=2026-11 baseline=2026-10 months=9",
            after,
        )


class CatalogReplayTest(BatchTestCase):
    def test_raw_add_replay_does_not_restore_an_older_catalog(self):
        self._init(_document([_item("I-001")]))
        added = _document(
            [
                _item(
                    "N-001",
                    original="12000.00",
                    term=12,
                    in_service="2026-12",
                    cumulative="0.00",
                    source="initial_zero",
                    baselinePeriod="2026-12",
                )
            ],
            period="2027-01",
            effective="2027-01",
            policy=None,
        )
        self._add(added)
        renamed = _document(
            [{"objectId": "N-001", "objectName": "同期修订名称"}],
            period="2027-01",
            effective="2027-01",
            policy=None,
        )
        renamed["accounts"] = [{"code": ACCUMULATED, "name": "累计摊销"}]
        self._update(renamed, name="catalog-and-name-update.json")
        before = self._amortize("2027-01", out=os.path.join(self.root, "before"))
        self.assertTrue(
            any(
                warning["code"] == "EFS_AMORTIZATION_ACCOUNT_NOT_IN_CHART"
                for warning in before["warnings"]
            )
        )
        saved = _read_bytes(self._basis_path())
        self._add(added, name="replay-original-raw.json")
        self.assertEqual(_read_bytes(self._basis_path()), saved)
        self.assertEqual(
            [entry["code"] for entry in self._basis()["accounts"]],
            [ACCUMULATED],
        )
        after = self._amortize("2027-01", out=os.path.join(self.root, "after"))
        self.assertTrue(
            any(
                warning["code"] == "EFS_AMORTIZATION_ACCOUNT_NOT_IN_CHART"
                for warning in after["warnings"]
            )
        )
        self.assertEqual(before, after)


class ConfirmedBaselineRenameTest(BatchTestCase):
    def test_same_period_rename_keeps_the_confirmed_baseline(self):
        self._init(_document([_item("I-001")]))
        self._update(
            _document(
                [
                    {
                        "objectId": "I-001",
                        "baselinePeriod": "2026-12",
                        "baselineCumulativeAmortization": "11001.00",
                        "baselineSource": "book_confirmed",
                    }
                ],
                period="2027-01",
                effective="2027-01",
                policy=None,
            ),
            name="confirm-jan.json",
        )
        before = self._amortize("2027-01", out=os.path.join(self.root, "before"))
        detail = before["details"][0]
        self.assertEqual(detail["openingCumulative"], "11001.00")
        self.assertEqual(detail["openingBasis"], "book_confirmed")
        self.assertEqual(detail["priorScheduleDelta"], "1.00")
        self._update(
            _document(
                [{"objectId": "I-001", "objectName": "仅改名称"}],
                period="2027-01",
                effective="2027-01",
                policy=None,
            ),
            name="rename-only-same-period.json",
        )
        after = self._amortize("2027-01", out=os.path.join(self.root, "after"))
        detail = after["details"][0]
        self.assertEqual(detail["objectName"], "仅改名称")
        self.assertEqual(detail["openingCumulative"], "11001.00")
        self.assertEqual(detail["openingBasis"], "book_confirmed")
        self.assertEqual(detail["baselineSource"], "book_confirmed")
        self.assertEqual(detail["priorScheduleDelta"], "1.00")
        self.assertEqual(detail["periodAmortization"], "1000.00")


class PartialStateRecomputeTest(BatchTestCase):
    def _run_partial(self, items, label):
        document = _document(items)
        path = self._document_file(document, label + ".json")
        out = os.path.join(self.root, label + "-first")
        batch.run_amortize(
            _args(
                period="2026-11",
                input=path,
                save_basis=True,
                state=self.state,
                out=out,
                company=COMPANY,
                ledger=LEDGER,
            )
        )
        result = _read_json(
            os.path.join(out, "amortization-batch-result.json")
        )
        self.assertEqual(result["status"], "partial_blocked")
        self.assertEqual(result["candidateVouchers"], [])
        self.assertFalse(os.path.isfile(os.path.join(out, "voucher.json")))
        return result

    def test_state_only_recompute_keeps_persisted_row_blocks(self):
        valid = _item(
            "D-001",
            category="LONG_TERM_DEFERRED_EXPENSE",
            usage="admin",
            original="12000.00",
            term=24,
            in_service="2026-06",
            cumulative="2000.00",
        )
        cases = {
            "zero-term": [_item("I-001", term=0), valid],
            "negative-term": [_item("I-001", term=-1), valid],
            "duplicate-conflict": [
                _item("I-001"),
                _item("I-001", original="37000.00"),
                valid,
            ],
        }
        for label, items in cases.items():
            state = os.path.join(self.root, "state-" + label)
            out = os.path.join(self.root, label + "-first")
            document = _document(items)
            path = self._document_file(document, label + ".json")
            batch.run_amortize(
                _args(
                    period="2026-11",
                    input=path,
                    save_basis=True,
                    state=state,
                    out=out,
                    company=COMPANY,
                    ledger=LEDGER,
                )
            )
            first = _read_json(
                os.path.join(out, "amortization-batch-result.json")
            )
            self.assertEqual(first["status"], "partial_blocked")
            self.assertEqual(first["totals"]["coveredAmortization"], "500.00")
            self.assertFalse(os.path.isfile(os.path.join(out, "voucher.json")))
            basis_path = self._basis_path() if state == self.state else os.path.join(
                state,
                batch.state_component(COMPANY),
                batch.state_component(LEDGER),
                "generic-amortization",
                "basis.json",
            )
            run_path = os.path.join(
                os.path.dirname(basis_path), "runs", "2026-11.json"
            )
            basis_before = (
                _read_bytes(basis_path),
                os.stat(basis_path).st_mtime_ns,
            )
            run_before = (_read_bytes(run_path), os.stat(run_path).st_mtime_ns)
            second_out = os.path.join(self.root, label + "-second")
            batch.run_amortize(
                _args(
                    period="2026-11",
                    state=state,
                    out=second_out,
                    company=COMPANY,
                    ledger=LEDGER,
                )
            )
            second = _read_json(
                os.path.join(second_out, "amortization-batch-result.json")
            )
            self.assertEqual(second["status"], "partial_blocked")
            self.assertEqual(second["voucherStatus"], "blocked")
            self.assertEqual(second["candidateVouchers"], [])
            self.assertEqual(
                [item["objectId"] for item in second["blockedItems"]],
                ["I-001"],
            )
            self.assertFalse(
                os.path.isfile(os.path.join(second_out, "voucher.json"))
            )
            self.assertEqual(
                basis_before,
                (_read_bytes(basis_path), os.stat(basis_path).st_mtime_ns),
            )
            self.assertEqual(
                run_before,
                (_read_bytes(run_path), os.stat(run_path).st_mtime_ns),
            )


class DocumentContractRejectTest(BatchTestCase):
    def test_contract_violations_reject_the_whole_document(self):
        valid = _item(
            "D-001",
            category="LONG_TERM_DEFERRED_EXPENSE",
            usage="admin",
            original="12000.00",
            term=24,
            in_service="2026-06",
            cumulative="2000.00",
        )
        cases = (
            ("term-null", "termMonths", None),
            ("original-null", "originalAmount", None),
            ("original-number", "originalAmount", 36000),
            ("original-scale", "originalAmount", "36000.001"),
        )
        for label, field, value in cases:
            item = _item("I-001")
            item[field] = value
            state = os.path.join(self.root, "contract-" + label)
            document = _document([item, valid])
            path = self._document_file(document, label + ".json")
            out = os.path.join(self.root, label + "-out")
            with self.assertRaises(EfsError):
                batch.run_amortize(
                    _args(
                        period="2026-11",
                        input=path,
                        save_basis=True,
                        state=state,
                        out=out,
                        company=COMPANY,
                        ledger=LEDGER,
                    )
                )
            basis = os.path.join(
                state,
                batch.state_component(COMPANY),
                batch.state_component(LEDGER),
                "generic-amortization",
                "basis.json",
            )
            self.assertFalse(os.path.isfile(basis), label)


class LegacyBasisReadTest(BatchTestCase):
    def test_r2_shaped_basis_without_new_fields_still_continues(self):
        self._init(_document(_two_items()))
        basis_path = self._basis_path()
        basis = _read_json(basis_path)
        basis.pop("accountRevisions", None)
        basis.pop("blockedRows", None)
        for item in basis["items"]:
            item.pop("supersededRevisions", None)
        _write_json(basis_path, basis)
        result = self._amortize("2026-11", out=os.path.join(self.root, "nov"))
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["totals"]["totalPeriodAmortization"], "1500.00")
        self.assertEqual(result["voucherStatus"], "candidate")


class DotIdentityTest(BatchTestCase):
    def test_dot_and_swapped_identities_coexist(self):
        self.assertNotEqual(batch.state_component("."), ".")
        self.assertNotEqual(batch.state_component(".."), "..")
        self.assertNotEqual(
            batch.state_component("."), batch.state_component("..")
        )
        lower = _document([_item("S-001")])
        lower["companyId"] = "."
        lower["ledgerId"] = "ledger-dot"
        upper = _document(
            [
                _item(
                    "S-001",
                    original="72000.00",
                    term=36,
                    cumulative="18000.00",
                )
            ]
        )
        upper["companyId"] = "ledger-dot"
        upper["ledgerId"] = "."
        self._init(lower, name="dot-company.json")
        upper_path = self._document_file(upper, "dot-ledger.json")
        batch.run_basis(
            _args(action="init", state=self.state, input=upper_path)
        )
        self.assertTrue(
            os.path.isfile(self._basis_path(company=".", ledger="ledger-dot"))
        )
        self.assertTrue(
            os.path.isfile(self._basis_path(company="ledger-dot", ledger="."))
        )
        first = self._amortize(
            "2026-11",
            company=".",
            ledger="ledger-dot",
            out=os.path.join(self.root, "dot-company-out"),
        )
        second = self._amortize(
            "2026-11",
            company="ledger-dot",
            ledger=".",
            out=os.path.join(self.root, "dot-ledger-out"),
        )
        self.assertEqual(
            first["details"][0]["periodAmortization"], "1000.00"
        )
        self.assertEqual(
            second["details"][0]["periodAmortization"], "2000.00"
        )
        self.assertEqual(
            _read_json(self._basis_path(company="ledger-dot", ledger="."))[
                "ledgerId"
            ],
            ".",
        )


class FutureCorrectionTest(BatchTestCase):
    def test_future_effective_fix_does_not_clear_the_historical_block(self):
        valid = _item(
            "D-001",
            category="LONG_TERM_DEFERRED_EXPENSE",
            usage="admin",
            original="12000.00",
            term=24,
            in_service="2026-06",
            cumulative="2000.00",
        )
        document = _document([_item("I-001", term=0), valid])
        path = self._document_file(document, "future-fix-first.json")
        first_out = os.path.join(self.root, "future-fix-first")
        batch.run_amortize(
            _args(
                period="2026-11",
                input=path,
                save_basis=True,
                state=self.state,
                out=first_out,
                company=COMPANY,
                ledger=LEDGER,
            )
        )
        first = _read_json(
            os.path.join(first_out, "amortization-batch-result.json")
        )
        self.assertEqual(first["status"], "partial_blocked")
        run_path = os.path.join(self._state_dir(), "runs", "2026-11.json")
        archive_before = (
            _read_bytes(run_path),
            os.stat(run_path).st_mtime_ns,
        )
        basis_before = _read_bytes(self._basis_path())
        fix = _document(
            [_item("I-001", baselinePeriod="2026-10")],
            period="2026-12",
            effective="2026-12",
            policy=None,
        )
        self._add(fix, name="future-fix.json")
        self.assertNotEqual(_read_bytes(self._basis_path()), basis_before)
        after_add = _read_bytes(self._basis_path())
        retro_out = os.path.join(self.root, "future-fix-retro")
        retro = self._amortize("2026-11", out=retro_out)
        self.assertEqual(retro["status"], "partial_blocked")
        self.assertEqual(retro["voucherStatus"], "blocked")
        self.assertEqual(
            [item["objectId"] for item in retro["blockedItems"]], ["I-001"]
        )
        self.assertEqual(retro["notEffectiveObjectIds"], [])
        self.assertEqual(retro["candidateVouchers"], [])
        self.assertFalse(
            os.path.isfile(os.path.join(retro_out, "voucher.json"))
        )
        self.assertEqual(
            archive_before,
            (_read_bytes(run_path), os.stat(run_path).st_mtime_ns),
        )
        self.assertEqual(_read_bytes(self._basis_path()), after_add)
        december = self._amortize("2026-12", out=os.path.join(self.root, "dec"))
        self.assertEqual(december["status"], "computed")
        self.assertEqual(december["totals"]["totalPeriodAmortization"], "1500.00")
        self.assertTrue(
            os.path.isfile(os.path.join(self.root, "dec", "voucher.json"))
        )


class CombinedContractMaskTest(BatchTestCase):
    def test_business_conflicts_do_not_mask_contract_errors(self):
        valid = _item(
            "D-001",
            category="LONG_TERM_DEFERRED_EXPENSE",
            usage="admin",
            original="12000.00",
            term=24,
            in_service="2026-06",
            cumulative="2000.00",
        )
        duplicate_scale = [
            _item("I-001"),
            _item("I-001", original="36000.001"),
            valid,
        ]
        zero_term_null = []
        item = _item("I-001", term=0)
        item["originalAmount"] = None
        zero_term_null = [item, valid]
        duplicate_usage = [_item("I-001"), _item("I-001", usage=7), valid]
        duplicate_name = [_item("I-001"), _item("I-001", objectName=[]), valid]
        missing_service = dict(_item("I-001"))
        del missing_service["inServicePeriod"]
        duplicate_service = [_item("I-001"), missing_service, valid]
        zero_term_account = _item("I-001", term=0)
        zero_term_account["expenseAccountCode"] = []
        missing_source = dict(_item("I-001"))
        del missing_source["baselineSource"]
        zero_months_missing = dict(_item("I-001"))
        zero_months_missing["baselineCumulativeAmortization"] = "0.00"
        del zero_months_missing["baselineSource"]
        zero_months_initial = dict(
            zero_months_missing, baselineSource="initial_zero"
        )
        baseline_not_before = dict(_item("I-001"), baselinePeriod="2026-11")
        nonzero_before_start = _item(
            "I-001",
            in_service="2026-11",
            baselinePeriod="2026-10",
            cumulative="1.00",
        )
        for label, items in (
            ("duplicate-scale", duplicate_scale),
            ("zero-term-null", zero_term_null),
            ("duplicate-usage", duplicate_usage),
            ("duplicate-name", duplicate_name),
            ("duplicate-missing-service", duplicate_service),
            ("zero-term-account", [zero_term_account, valid]),
            ("missing-source-alone", [missing_source, valid]),
            (
                "missing-source-duplicate",
                [_item("I-001"), missing_source, valid],
            ),
            (
                "missing-source-zero-term",
                [dict(missing_source, term=0), valid],
            ),
            ("zero-months-missing-source", [zero_months_missing, valid]),
            (
                "zero-months-missing-source-duplicate",
                [_item("I-001"), zero_months_missing, valid],
            ),
            (
                "zero-months-missing-source-term-zero",
                [dict(zero_months_missing, term=0), valid],
            ),
            ("zero-months-initial-zero", [zero_months_initial, valid]),
            (
                "zero-months-initial-zero-duplicate",
                [_item("I-001"), zero_months_initial, valid],
            ),
            ("baseline-not-before", [baseline_not_before, valid]),
            (
                "baseline-not-before-duplicate",
                [_item("I-001"), baseline_not_before, valid],
            ),
            (
                "baseline-not-before-term-zero",
                [dict(baseline_not_before, term=0), valid],
            ),
            ("nonzero-before-start", [nonzero_before_start, valid]),
            (
                "nonzero-before-start-duplicate",
                [_item("I-001"), nonzero_before_start, valid],
            ),
            (
                "nonzero-before-start-term-zero",
                [dict(nonzero_before_start, term=0), valid],
            ),
        ):
            state = os.path.join(self.root, "masked-" + label)
            document = _document(items)
            path = self._document_file(document, label + ".json")
            out = os.path.join(self.root, label + "-out")
            with self.assertRaises(EfsError):
                batch.run_amortize(
                    _args(
                        period="2026-11",
                        input=path,
                        save_basis=True,
                        state=state,
                        out=out,
                        company=COMPANY,
                        ledger=LEDGER,
                    )
                )
            basis = os.path.join(
                state,
                batch.state_component(COMPANY),
                batch.state_component(LEDGER),
                "generic-amortization",
                "basis.json",
            )
            self.assertFalse(os.path.isfile(basis), label)
            self.assertFalse(os.path.isdir(out), label)
        zero_months = dict(
            _item(
                "I-001",
                in_service="2026-10",
                cumulative="0.00",
            )
        )
        del zero_months["baselineSource"]
        legal = self._amortize(
            "2026-11",
            document=_document([zero_months]),
            state=None,
        )
        self.assertEqual(legal["status"], "computed")


class UpdateNullAmountTest(BatchTestCase):
    def test_explicit_null_amount_is_rejected_but_omission_is_kept(self):
        self._init(_document([_item("I-001")]))
        before = _read_bytes(self._basis_path())
        update = _document(
            [{"objectId": "I-001", "originalAmount": None}],
            period="2027-01",
            effective="2027-01",
            policy=None,
        )
        with self.assertRaises(EfsError):
            self._update(update, name="null-amount-update.json")
        self.assertEqual(_read_bytes(self._basis_path()), before)
        self._update(
            _document(
                [{"objectId": "I-001", "objectName": "仅改名"}],
                period="2027-01",
                effective="2027-01",
                policy=None,
            ),
            name="omitted-amount-update.json",
        )
        record = self._basis()["items"][0]
        self.assertEqual(record["revisions"][-1]["effectivePeriod"], "2027-01")
        self.assertEqual(record["revisions"][-1]["originalAmount"], "36000.00")


class LegacyMixedCaseStateTest(BatchTestCase):
    def test_legacy_literal_mixed_case_basis_is_read(self):
        upper = "LEDGER-005"
        document = _document([_item("S-001")])
        document["ledgerId"] = upper
        path = self._document_file(document, "legacy-upper.json")
        batch.run_basis(_args(action="init", state=self.state, input=path))
        encoded = os.path.join(
            self.state,
            batch.state_component(COMPANY),
            batch.state_component(upper),
            "generic-amortization",
        )
        legacy = os.path.join(
            self.state, COMPANY, upper, "generic-amortization"
        )
        os.makedirs(os.path.dirname(legacy), exist_ok=True)
        os.rename(encoded, legacy)
        basis_path = os.path.join(legacy, "basis.json")
        basis = _read_json(basis_path)
        basis.pop("accountRevisions", None)
        basis.pop("blockedRows", None)
        for item in basis["items"]:
            item.pop("supersededRevisions", None)
        _write_json(basis_path, basis)
        saved = _read_bytes(basis_path)
        result = self._amortize(
            "2026-12",
            ledger=upper,
            out=os.path.join(self.root, "legacy-out"),
        )
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["totals"]["totalPeriodAmortization"], "1000.00")
        detail = result["details"][0]
        self.assertEqual(detail["openingCumulative"], "10000.00")
        self.assertEqual(_read_bytes(basis_path), saved)
        self.assertFalse(
            os.path.isdir(
                os.path.join(
                    self.state,
                    batch.state_component(COMPANY),
                    batch.state_component(upper),
                    "generic-amortization",
                )
            )
        )
        new_lower = _document(
            [
                _item(
                    "S-002",
                    original="72000.00",
                    term=36,
                    cumulative="18000.00",
                )
            ]
        )
        new_lower["ledgerId"] = "ledger-005"
        lower_path = self._document_file(new_lower, "new-lower.json")
        batch.run_basis(
            _args(action="init", state=self.state, input=lower_path)
        )
        alt_basis = os.path.join(self._alt_state_dir(ledger="ledger-005"), "basis.json")
        self.assertTrue(os.path.isfile(alt_basis))
        self.assertEqual(_read_bytes(basis_path), saved)
        lower = self._amortize(
            "2026-12",
            ledger="ledger-005",
            out=os.path.join(self.root, "new-lower-out"),
        )
        self.assertEqual(lower["totals"]["totalPeriodAmortization"], "2000.00")
        upper_again = self._amortize(
            "2026-12",
            ledger=upper,
            out=os.path.join(self.root, "old-upper-out"),
        )
        self.assertEqual(
            upper_again["totals"]["totalPeriodAmortization"], "1000.00"
        )
        self.assertEqual(_read_bytes(basis_path), saved)


class ArchivedBlockCorrectionTest(BatchTestCase):
    def test_archived_pre_block_month_keeps_the_block(self):
        blocked_doc = _document([_item("I-001", term=0)])
        blocked_path = self._document_file(blocked_doc, "blocked-first.json")
        batch.run_amortize(
            _args(
                period="2026-11",
                input=blocked_path,
                save_basis=True,
                state=self.state,
                out=os.path.join(self.root, "blocked-first"),
                company=COMPANY,
                ledger=LEDGER,
            )
        )
        valid = _item(
            "D-001",
            category="LONG_TERM_DEFERRED_EXPENSE",
            usage="admin",
            original="12000.00",
            term=24,
            in_service="2026-06",
            cumulative="1500.00",
            baselinePeriod="2026-09",
        )
        self._add(
            _document([valid], period="2026-10", effective="2026-10", policy=None),
            name="add-october.json",
        )
        out = os.path.join(self.root, "oct-before")
        before = self._amortize("2026-10", out=out)
        self.assertEqual(before["status"], "partial_blocked")
        self.assertEqual(before["totals"]["totalPeriodAmortization"], "500.00")
        self.assertFalse(os.path.isfile(os.path.join(out, "voucher.json")))
        run_path = os.path.join(self._state_dir(), "runs", "2026-10.json")
        archive_before = (_read_bytes(run_path), os.stat(run_path).st_mtime_ns)
        fix = _document(
            [_item("I-001", baselinePeriod="2026-10")],
            period="2026-11",
            effective="2026-11",
            policy=None,
        )
        self._add(fix, name="fix-november.json")
        block = self._basis()["blockedRows"][0]
        self.assertEqual(block["clearedFrom"], "2026-11")
        again_out = os.path.join(self.root, "oct-after")
        again = self._amortize("2026-10", out=again_out)
        self.assertEqual(again["status"], "partial_blocked")
        self.assertEqual(again["candidateVouchers"], [])
        self.assertFalse(
            os.path.isfile(os.path.join(again_out, "voucher.json"))
        )
        self.assertEqual(
            archive_before,
            (_read_bytes(run_path), os.stat(run_path).st_mtime_ns),
        )
        november = self._amortize("2026-11", out=os.path.join(self.root, "nov"))
        self.assertEqual(november["totals"]["totalPeriodAmortization"], "1500.00")
        self.assertTrue(
            os.path.isfile(os.path.join(self.root, "nov", "voucher.json"))
        )

    def _blocked_state(self, state):
        document = _document([_item("I-001", term=0)])
        path = self._document_file(document, "blocked-" + str(abs(hash(state))) + ".json")
        batch.run_amortize(
            _args(
                period="2026-11",
                input=path,
                save_basis=True,
                state=state,
                out=os.path.join(state, "first-out"),
                company=COMPANY,
                ledger=LEDGER,
            )
        )

    def _add_d(self, state):
        valid = _item(
            "D-001",
            category="LONG_TERM_DEFERRED_EXPENSE",
            usage="admin",
            original="12000.00",
            term=24,
            in_service="2026-06",
            cumulative="1500.00",
            baselinePeriod="2026-09",
        )
        doc = _document([valid], period="2026-10", effective="2026-10", policy=None)
        path = self._document_file(doc, "add-d-" + str(abs(hash(state))) + ".json")
        batch.run_basis(_args(action="add", state=state, input=path))

    def _add_fix(self, state):
        doc = _document(
            [_item("I-001", baselinePeriod="2026-10")],
            period="2026-11",
            effective="2026-11",
            policy=None,
        )
        path = self._document_file(doc, "fix-" + str(abs(hash(state))) + ".json")
        batch.run_basis(_args(action="add", state=state, input=path))

    def test_removed_query_archive_does_not_change_block_authorization(self):
        state = os.path.join(self.root, "removed-archive")
        self._blocked_state(state)
        self._add_d(state)
        before = self._amortize(
            "2026-10", state=state, out=os.path.join(self.root, "removed-oct-before")
        )
        self.assertEqual(before["status"], "partial_blocked")
        run_path = os.path.join(
            state,
            batch.state_component(COMPANY),
            batch.state_component(LEDGER),
            "generic-amortization",
            "runs",
            "2026-10.json",
        )
        os.unlink(run_path)
        history = os.path.join(os.path.dirname(run_path), "..", "blocked-history.json")
        self.assertTrue(os.path.isfile(os.path.normpath(history)))
        self._add_fix(state)
        after = self._amortize(
            "2026-10", state=state, out=os.path.join(self.root, "removed-oct-after")
        )
        self.assertEqual(after["status"], "partial_blocked")
        self.assertEqual(after["candidateVouchers"], [])
        self.assertFalse(
            os.path.isfile(os.path.join(self.root, "removed-oct-after", "voucher.json"))
        )
        self.assertEqual(after, before)
        november = self._amortize(
            "2026-11", state=state, out=os.path.join(self.root, "removed-nov")
        )
        self.assertEqual(november["totals"]["totalPeriodAmortization"], "1500.00")

    def _module_dir(self, state):
        return os.path.join(
            state,
            batch.state_component(COMPANY),
            batch.state_component(LEDGER),
            "generic-amortization",
        )

    def _fix_via(self, state, name):
        doc = _document(
            [_item("I-001", baselinePeriod="2026-10")],
            period="2026-11",
            effective="2026-11",
            policy=None,
        )
        path = self._document_file(doc, name)
        batch.run_basis(_args(action="add", state=state, input=path))

    def test_invalid_history_shapes_reject_before_basis_change(self):
        for label, kind in (
            ("wrong-version", "text"),
            ("missing-version", "text"),
            ("directory", "dir"),
        ):
            state = os.path.join(self.root, "invalid-history-" + label)
            self._blocked_state(state)
            self._add_d(state)
            self._amortize(
                "2026-10", state=state, out=os.path.join(self.root, label + "-oct")
            )
            module = self._module_dir(state)
            runs = os.path.join(module, "runs")
            os.rename(runs, os.path.join(module, "query-backup"))
            history = os.path.join(module, "blocked-history.json")
            if kind == "dir":
                os.unlink(history)
                os.mkdir(history)
            elif label == "wrong-version":
                with open(history, "w") as handle:
                    handle.write(
                        '{"schemaVersion":"wrong","applied":{}}'
                    )
            else:
                with open(history, "w") as handle:
                    handle.write('{"applied":{}}')
            basis_before = _read_bytes(os.path.join(module, "basis.json"))
            with self.assertRaises(EfsError):
                self._fix_via(state, "invalid-history-fix-" + label + ".json")
            self.assertEqual(
                _read_bytes(os.path.join(module, "basis.json")), basis_before
            )

    def test_invalid_run_blocked_items_fail_before_new_archive(self):
        for variant, value in (
            ("null", None),
            ("number", 1),
            ("dict", {"objectId": "I-001"}),
        ):
            state = os.path.join(self.root, "query-shape-" + variant)
            self._blocked_state(state)
            self._add_d(state)
            self._amortize(
                "2026-10", state=state, out=os.path.join(self.root, variant + "-oct")
            )
            module = self._module_dir(state)
            # Simulate a legacy state without a complete durable history, so the
            # old archive is the only migration source.
            os.unlink(os.path.join(module, "blocked-history.json"))
            run_path = os.path.join(module, "runs", "2026-10.json")
            payload = _read_json(run_path)
            payload["blockedItems"] = value
            _write_json(run_path, payload)
            with self.assertRaises(EfsError):
                self._amortize(
                    "2026-12",
                    state=state,
                    out=os.path.join(self.root, variant + "-dec"),
                )
            self.assertFalse(
                os.path.isfile(os.path.join(module, "runs", "2026-12.json"))
            )

    def test_corrupt_history_rejects_before_writing_a_run(self):
        state = os.path.join(self.root, "corrupt-before-run")
        self._blocked_state(state)
        self._add_d(state)
        self._amortize(
            "2026-10", state=state, out=os.path.join(self.root, "corrupt-oct")
        )
        module = self._module_dir(state)
        with open(os.path.join(module, "blocked-history.json"), "w") as handle:
            handle.write("{")
        with self.assertRaises(EfsError):
            self._amortize(
                "2026-12",
                state=state,
                out=os.path.join(self.root, "corrupt-dec"),
            )
        self.assertFalse(
            os.path.isfile(os.path.join(module, "runs", "2026-12.json"))
        )

    def test_unreadable_legacy_run_fails_closed(self):
        state = os.path.join(self.root, "legacy-unreadable")
        self._blocked_state(state)
        self._add_d(state)
        self._amortize(
            "2026-10", state=state, out=os.path.join(self.root, "legacy-oct")
        )
        module = self._module_dir(state)
        os.unlink(os.path.join(module, "blocked-history.json"))
        with open(os.path.join(module, "runs", "2026-10.json"), "w") as handle:
            handle.write("{")
        basis_before = _read_bytes(os.path.join(module, "basis.json"))
        with self.assertRaises(EfsError):
            self._fix_via(state, "legacy-unreadable-fix.json")
        self.assertEqual(
            _read_bytes(os.path.join(module, "basis.json")), basis_before
        )

    def test_complete_history_ignores_corrupt_query_archives(self):
        state = os.path.join(self.root, "complete-history")
        self._blocked_state(state)
        self._add_d(state)
        self._amortize(
            "2026-10", state=state, out=os.path.join(self.root, "complete-oct")
        )
        module = self._module_dir(state)
        run_path = os.path.join(module, "runs", "2026-10.json")
        payload = _read_json(run_path)
        payload["blockedItems"] = None
        _write_json(run_path, payload)
        december = self._amortize(
            "2026-12", state=state, out=os.path.join(self.root, "complete-dec")
        )
        self.assertEqual(december["status"], "partial_blocked")
        os.unlink(run_path)
        december_again = self._amortize(
            "2026-12", state=state, out=os.path.join(self.root, "complete-dec2")
        )
        self.assertEqual(december_again["status"], "partial_blocked")
        self.assertEqual(december, december_again)

    def test_rejected_conflict_does_not_migrate_history(self):
        state = os.path.join(self.root, "rejected-conflict")
        self._blocked_state(state)
        self._add_d(state)
        self._amortize(
            "2026-10", state=state, out=os.path.join(self.root, "conflict-oct")
        )
        module = self._module_dir(state)
        history = os.path.join(module, "blocked-history.json")
        os.unlink(history)
        basis_before = _read_bytes(os.path.join(module, "basis.json"))
        conflict = _document(_two_items())
        path = self._document_file(conflict, "conflict-full.json")
        out = os.path.join(self.root, "conflict-dec")
        with self.assertRaises(EfsError):
            batch.run_amortize(
                _args(
                    period="2026-12",
                    input=path,
                    save_basis=True,
                    state=state,
                    out=out,
                    company=COMPANY,
                    ledger=LEDGER,
                )
            )
        self.assertFalse(os.path.exists(history))
        self.assertFalse(os.path.exists(os.path.join(module, "runs", "2026-12.json")))
        self.assertFalse(os.path.isdir(out))
        self.assertEqual(
            _read_bytes(os.path.join(module, "basis.json")), basis_before
        )

    def test_basis_update_rejects_invalid_history(self):
        state = os.path.join(self.root, "invalid-history-update")
        self._blocked_state(state)
        self._add_d(state)
        self._amortize(
            "2026-10", state=state, out=os.path.join(self.root, "update-oct")
        )
        module = self._module_dir(state)
        with open(os.path.join(module, "blocked-history.json"), "w") as handle:
            handle.write("{")
        basis_before = _read_bytes(os.path.join(module, "basis.json"))
        update = _document(
            [{"objectId": "D-001", "objectName": "Renamed"}],
            period="2026-12",
            effective="2026-12",
            policy=None,
        )
        path = self._document_file(update, "invalid-history-update.json")
        with self.assertRaises(EfsError):
            batch.run_basis(_args(action="update", state=state, input=path))
        self.assertEqual(
            _read_bytes(os.path.join(module, "basis.json")), basis_before
        )

    def test_legacy_archive_missing_or_empty_blocked_items_fails_closed(self):
        for label in ("missing-blocked-field", "empty-object"):
            state = os.path.join(self.root, label)
            self._blocked_state(state)
            self._add_d(state)
            self._amortize(
                "2026-10", state=state, out=os.path.join(self.root, label + "-oct")
            )
            module = self._module_dir(state)
            os.unlink(os.path.join(module, "blocked-history.json"))
            run_path = os.path.join(module, "runs", "2026-10.json")
            if label == "missing-blocked-field":
                payload = _read_json(run_path)
                del payload["blockedItems"]
                _write_json(run_path, payload)
            else:
                with open(run_path, "w") as handle:
                    handle.write("{}")
            with self.assertRaises(EfsError):
                self._amortize(
                    "2026-12",
                    state=state,
                    out=os.path.join(self.root, label + "-dec"),
                )
            self.assertFalse(
                os.path.isfile(os.path.join(module, "runs", "2026-12.json"))
            )

    def test_legacy_fifo_archive_fails_without_blocking(self):
        state = os.path.join(self.root, "legacy-fifo")
        self._blocked_state(state)
        self._add_d(state)
        self._amortize(
            "2026-10", state=state, out=os.path.join(self.root, "fifo-oct")
        )
        module = self._module_dir(state)
        os.unlink(os.path.join(module, "blocked-history.json"))
        run_path = os.path.join(module, "runs", "2026-10.json")
        os.unlink(run_path)
        os.mkfifo(run_path)
        try:
            with self.assertRaises(EfsError):
                self._amortize(
                    "2026-12",
                    state=state,
                    out=os.path.join(self.root, "fifo-dec"),
                )
        finally:
            os.unlink(run_path)

    def test_authoritative_history_rejects_illegal_object_ids(self):
        for label, key in (("empty", ""), ("slash", "bad/id")):
            state = os.path.join(self.root, "bad-id-" + label)
            self._blocked_state(state)
            self._add_d(state)
            self._amortize(
                "2026-10", state=state, out=os.path.join(self.root, label + "-oct")
            )
            module = self._module_dir(state)
            history_path = os.path.join(module, "blocked-history.json")
            history = _read_json(history_path)
            history["applied"] = {key: ["2026-10"]}
            _write_json(history_path, history)
            history_before = _read_bytes(history_path)
            basis_before = _read_bytes(os.path.join(module, "basis.json"))
            with self.assertRaises(EfsError):
                self._fix_via(state, "bad-id-fix-" + label + ".json")
            self.assertEqual(
                _read_bytes(os.path.join(module, "basis.json")), basis_before
            )
            self.assertEqual(_read_bytes(history_path), history_before)

    def test_history_replace_failure_rolls_back_the_new_run(self):
        state = os.path.join(self.root, "history-replace-failure")
        self._blocked_state(state)
        self._add_d(state)
        module = self._module_dir(state)
        history_path = os.path.join(module, "blocked-history.json")
        history_before = _read_bytes(history_path)
        run_path = os.path.join(module, "runs", "2026-10.json")
        real_replace = os.replace

        def failing(source, destination):
            if os.path.basename(destination) == "blocked-history.json":
                raise OSError("injected history replace failure")
            return real_replace(source, destination)

        os.replace = failing
        try:
            with self.assertRaises(EfsError):
                self._amortize(
                    "2026-10",
                    state=state,
                    out=os.path.join(self.root, "history-fail-oct"),
                )
        finally:
            os.replace = real_replace
        self.assertFalse(os.path.isfile(run_path))
        self.assertEqual(_read_bytes(history_path), history_before)
        self.assertFalse(
            os.path.isdir(os.path.join(self.root, "history-fail-oct"))
        )

    def test_run_replace_failure_writes_nothing(self):
        state = os.path.join(self.root, "run-replace-failure")
        self._blocked_state(state)
        self._add_d(state)
        module = self._module_dir(state)
        run_path = os.path.join(module, "runs", "2026-10.json")
        real_replace = os.replace

        def failing(source, destination):
            if os.path.realpath(destination) == os.path.realpath(run_path):
                raise OSError("injected run replace failure")
            return real_replace(source, destination)

        os.replace = failing
        try:
            with self.assertRaises(EfsError):
                self._amortize(
                    "2026-10",
                    state=state,
                    out=os.path.join(self.root, "run-fail-oct"),
                )
        finally:
            os.replace = real_replace
        self.assertFalse(os.path.isfile(run_path))

    def test_rollback_failure_leaves_a_transaction_marker(self):
        state = os.path.join(self.root, "rollback-failure")
        self._blocked_state(state)
        self._add_d(state)
        module = self._module_dir(state)
        run_path = os.path.join(module, "runs", "2026-12.json")
        _write_json(run_path, {"old": True})
        real_replace = os.replace
        counts = {"run": 0}

        def failing(source, destination):
            if os.path.basename(destination) == "blocked-history.json":
                raise OSError("injected history replace failure")
            if os.path.realpath(destination) == os.path.realpath(run_path):
                counts["run"] += 1
                if counts["run"] >= 2:
                    raise OSError("injected run rollback failure")
            return real_replace(source, destination)

        os.replace = failing
        try:
            with self.assertRaises(EfsError):
                self._amortize(
                    "2026-12",
                    state=state,
                    out=os.path.join(self.root, "rollback-fail-dec"),
                )
        finally:
            os.replace = real_replace
        marker = os.path.join(module, "blocked-history.txn.json")
        self.assertTrue(os.path.isfile(marker))
        with self.assertRaises(EfsError):
            self._amortize(
                "2026-12",
                state=state,
                out=os.path.join(self.root, "rollback-marker-dec"),
            )

    def test_legacy_archive_status_must_match_blocked_items(self):
        for label in ("empty-array-conflict", "missing-run-structure"):
            state = os.path.join(self.root, "archive-consistency-" + label)
            self._blocked_state(state)
            self._add_d(state)
            self._amortize(
                "2026-10", state=state, out=os.path.join(self.root, label + "-oct")
            )
            module = self._module_dir(state)
            os.unlink(os.path.join(module, "blocked-history.json"))
            run_path = os.path.join(module, "runs", "2026-10.json")
            if label == "empty-array-conflict":
                payload = _read_json(run_path)
                payload["blockedItems"] = []
                _write_json(run_path, payload)
            else:
                with open(run_path, "w") as handle:
                    handle.write('{"blockedItems": []}')
            basis_before = _read_bytes(os.path.join(module, "basis.json"))
            with self.assertRaises(EfsError):
                self._fix_via(state, "consistency-fix-" + label + ".json")
            self.assertEqual(
                _read_bytes(os.path.join(module, "basis.json")), basis_before
            )

    def test_valid_computed_run_without_blocks_still_migrates(self):
        state = os.path.join(self.root, "valid-computed")
        self._amortize(
            "2026-11",
            document=_document(_two_items()),
            state=state,
            save=True,
            out=os.path.join(self.root, "valid-computed-nov"),
        )
        module = self._module_dir(state)
        os.unlink(os.path.join(module, "blocked-history.json"))
        december = self._amortize(
            "2026-12", state=state, out=os.path.join(self.root, "valid-computed-dec")
        )
        self.assertEqual(december["status"], "computed")

    def test_pending_intent_cannot_drop_an_archived_month(self):
        state = os.path.join(self.root, "drop-archived-month")
        self._blocked_state(state)
        self._add_d(state)
        self._amortize(
            "2026-10", state=state, out=os.path.join(self.root, "drop-oct")
        )
        self._amortize(
            "2026-12", state=state, out=os.path.join(self.root, "drop-dec")
        )
        module = self._module_dir(state)
        run = _read_json(os.path.join(module, "runs", "2026-12.json"))
        marker = os.path.join(module, "blocked-history.txn.json")
        _write_json(
            marker,
            {
                "schemaVersion": "efs/amortization-block-transaction/v1",
                "status": "pending",
                "period": "2026-12",
                "run": run,
                "history": {"applied": {"I-001": ["2026-12"]}},
            },
        )
        basis_before = _read_bytes(os.path.join(module, "basis.json"))
        with self.assertRaises(EfsError):
            self._fix_via(state, "drop-archived-month-fix.json")
        self.assertTrue(os.path.isfile(marker))
        self.assertEqual(
            _read_bytes(os.path.join(module, "basis.json")), basis_before
        )

    def test_intent_directory_fsync_failure_does_not_commit(self):
        state = os.path.join(self.root, "intent-fsync")
        self._blocked_state(state)
        self._add_d(state)
        module = self._module_dir(state)
        history_path = os.path.join(module, "blocked-history.json")
        history_before = _read_bytes(history_path)
        run_path = os.path.join(module, "runs", "2026-10.json")
        real_fsync = os.fsync

        def failing(descriptor):
            if stat.S_ISDIR(os.fstat(descriptor).st_mode):
                raise OSError("injected directory fsync failure")
            return real_fsync(descriptor)

        os.fsync = failing
        try:
            with self.assertRaises(EfsError):
                self._amortize(
                    "2026-10",
                    state=state,
                    out=os.path.join(self.root, "intent-fsync-oct"),
                )
        finally:
            os.fsync = real_fsync
        marker = os.path.join(module, "blocked-history.txn.json")
        self.assertTrue(os.path.isfile(marker))
        self.assertFalse(os.path.isfile(run_path))
        self.assertEqual(_read_bytes(history_path), history_before)
        recovered = self._amortize(
            "2026-10",
            state=state,
            out=os.path.join(self.root, "intent-fsync-after"),
        )
        self.assertEqual(recovered["status"], "partial_blocked")
        self.assertFalse(os.path.exists(marker))

    def test_interrupted_transaction_recovers_before_authorizing(self):
        state = os.path.join(self.root, "interrupted")
        self._blocked_state(state)
        self._add_d(state)
        module = self._module_dir(state)
        history_path = os.path.join(module, "blocked-history.json")
        run_path = os.path.join(module, "runs", "2026-10.json")
        out = os.path.join(self.root, "interrupted-oct")
        entry = os.path.join(SCRIPTS, "amortization_cli.py")
        injector = (
            "import os, runpy, sys\n"
            "real = os.replace\n"
            "def fail(src, dst):\n"
            "    if os.path.basename(dst) == 'blocked-history.json':\n"
            "        os._exit(91)\n"
            "    return real(src, dst)\n"
            "os.replace = fail\n"
            "sys.argv = sys.argv[1:]\n"
            "sys.path.insert(0, os.path.dirname(sys.argv[0]))\n"
            "runpy.run_path(sys.argv[0], run_name='__main__')\n"
        )
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-S",
                "-c",
                injector,
                entry,
                "amortize",
                "--period",
                "2026-10",
                "--state",
                state,
                "--out",
                out,
                "--company",
                COMPANY,
                "--ledger",
                LEDGER,
            ],
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 91, result.stderr)
        marker = os.path.join(module, "blocked-history.txn.json")
        self.assertTrue(os.path.isfile(marker))
        self.assertEqual(_read_json(marker)["status"], "pending")
        self.assertTrue(os.path.isfile(run_path))
        self.assertNotIn(
            "2026-10", _read_json(history_path)["applied"]["I-001"]
        )
        self._fix_via(state, "interrupted-fix.json")
        self.assertFalse(os.path.exists(marker))
        october = self._amortize(
            "2026-10", state=state, out=os.path.join(self.root, "interrupted-after")
        )
        self.assertEqual(october["status"], "partial_blocked")
        self.assertEqual(october["candidateVouchers"], [])

    def test_genuine_compute_block_pending_recovers(self):
        state = os.path.join(self.root, "genuine-compute-block")
        tiny = _item(
            "I-001",
            original="0.01",
            residual="0.00",
            term=60,
            in_service="2026-11",
            cumulative="0.00",
            source="user_provided",
            baselinePeriod="2026-10",
        )
        deferred = _item(
            "D-001",
            category="LONG_TERM_DEFERRED_EXPENSE",
            usage="admin",
            original="12000.00",
            term=24,
            in_service="2026-06",
            cumulative="1500.00",
            baselinePeriod="2026-09",
        )
        self._amortize(
            "2026-11",
            document=_document([tiny, deferred]),
            state=state,
            save=True,
            out=os.path.join(self.root, "genuine-nov"),
        )
        module = self._module_dir(state)
        entry = os.path.join(SCRIPTS, "amortization_cli.py")
        injector = (
            "import os, runpy, sys\n"
            "real = os.replace\n"
            "def fail(src, dst):\n"
            "    if os.path.basename(dst) == '2026-12.json':\n"
            "        os._exit(92)\n"
            "    return real(src, dst)\n"
            "os.replace = fail\n"
            "sys.argv = sys.argv[1:]\n"
            "sys.path.insert(0, os.path.dirname(sys.argv[0]))\n"
            "runpy.run_path(sys.argv[0], run_name='__main__')\n"
        )
        result = subprocess.run(
            [
                sys.executable, "-I", "-B", "-S", "-c", injector, entry,
                "amortize", "--period", "2026-12", "--state", state,
                "--out", os.path.join(self.root, "genuine-dec"),
                "--company", COMPANY, "--ledger", LEDGER,
            ],
            cwd=self.root, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 92, result.stderr)
        marker = os.path.join(module, "blocked-history.txn.json")
        self.assertTrue(os.path.isfile(marker))
        intent = _read_json(marker)
        self.assertEqual(intent["status"], "pending")
        self.assertEqual(intent["run"]["status"], "partial_blocked")
        self.assertTrue(intent["run"]["blockedItems"])
        self.assertIn(
            "2026-12",
            intent["history"]["applied"]["I-001"],
        )
        self.assertEqual(
            batch.run_basis(
                _args(action="show", state=state, company=COMPANY, ledger=LEDGER)
            ),
            0,
        )
        self.assertFalse(os.path.exists(marker))
        self.assertIn(
            "2026-12",
            _read_json(os.path.join(module, "blocked-history.json"))["applied"]["I-001"],
        )

    def test_staged_intent_fsync_failure_is_controlled(self):
        state = os.path.join(self.root, "intent-file-fsync")
        self._blocked_state(state)
        self._add_d(state)
        real_stage = batch.StateStore._stage

        def failing(self, path, data):
            if os.path.basename(path) == "blocked-history.txn.json":
                raise OSError("injected intent staging fsync failure")
            return real_stage(self, path, data)

        batch.StateStore._stage = failing
        try:
            with self.assertRaises(EfsError):
                self._amortize(
                    "2026-10", state=state, out=os.path.join(self.root, "intent-file-out")
                )
        finally:
            batch.StateStore._stage = real_stage
        module = self._module_dir(state)
        self.assertFalse(
            os.path.exists(os.path.join(module, "runs", "2026-10.json"))
        )

    def test_run_and_history_directory_fsync_failures_are_controlled(self):
        for target in ("2026-10.json", "blocked-history.json"):
            state = os.path.join(self.root, "dir-fsync-" + target.replace(".", "-"))
            self._blocked_state(state)
            self._add_d(state)
            module = self._module_dir(state)
            run_path = os.path.join(module, "runs", "2026-10.json")
            history_path = os.path.join(module, "blocked-history.json")
            history_before = _read_bytes(history_path)
            real_commit = batch.StateStore._commit_staged

            def failing(self, temp, path, strict=False, on_replaced=None):
                if os.path.basename(path) == target and strict:
                    os.replace(temp, path)
                    if on_replaced is not None:
                        on_replaced()
                    raise OSError("injected directory fsync failure")
                return real_commit(self, temp, path, strict, on_replaced)

            batch.StateStore._commit_staged = failing
            try:
                with self.assertRaises(EfsError):
                    self._amortize(
                        "2026-10",
                        state=state,
                        out=os.path.join(self.root, "dir-fsync-out-" + target),
                    )
            finally:
                batch.StateStore._commit_staged = real_commit
            self.assertFalse(os.path.exists(run_path))
            self.assertEqual(_read_bytes(history_path), history_before)
            self.assertTrue(
                os.path.isfile(os.path.join(module, "blocked-history.txn.json"))
            )

    def test_basis_init_directory_fsync_failure_is_controlled(self):
        state = os.path.join(self.root, "basis-fsync")
        real_commit = batch.StateStore._commit_staged

        def failing(self, temp, path, strict=False, on_replaced=None):
            if os.path.basename(path) == "basis.json" and strict:
                os.replace(temp, path)
                raise OSError("injected basis directory fsync failure")
            return real_commit(self, temp, path, strict, on_replaced)

        batch.StateStore._commit_staged = failing
        try:
            with self.assertRaises(EfsError):
                self._amortize(
                    "2026-11",
                    document=_document(_two_items()),
                    state=state,
                    save=True,
                    out=os.path.join(self.root, "basis-fsync-out"),
                )
        finally:
            batch.StateStore._commit_staged = real_commit
        self.assertFalse(
            os.path.exists(os.path.join(self._module_dir(state), "basis.json"))
        )

    def test_pending_intent_contradictions_are_rejected(self):
        variants = ("blocked-status", "duplicate-ids", "empty-key", "null-periods")
        for label in variants:
            state = os.path.join(self.root, "intent-contradiction-" + label)
            self._blocked_state(state)
            self._add_d(state)
            self._amortize(
                "2026-10",
                state=state,
                out=os.path.join(self.root, label + "-oct"),
            )
            module = self._module_dir(state)
            run = _read_json(os.path.join(module, "runs", "2026-10.json"))
            applied = _read_json(
                os.path.join(module, "blocked-history.json")
            )["applied"]
            intent = {
                "schemaVersion": "efs/amortization-block-transaction/v1",
                "status": "pending",
                "period": "2026-10",
                "run": run,
                "history": {"applied": applied},
            }
            if label == "blocked-status":
                intent["run"]["status"] = "blocked"
            elif label == "duplicate-ids":
                intent["run"]["blockedItems"] = [
                    intent["run"]["blockedItems"][0]
                ] * 2
                intent["run"]["totals"]["blockedCount"] = 2
            elif label == "empty-key":
                intent["history"]["applied"][""] = ["2026-10"]
            else:
                intent["history"]["applied"]["I-001"] = None
            marker = os.path.join(module, "blocked-history.txn.json")
            _write_json(marker, intent)
            basis_before = _read_bytes(os.path.join(module, "basis.json"))
            with self.assertRaises(EfsError):
                self._fix_via(state, "intent-contradiction-fix-" + label + ".json")
            self.assertTrue(os.path.isfile(marker))
            self.assertEqual(
                _read_bytes(os.path.join(module, "basis.json")), basis_before
            )

    def test_same_period_correction_pending_recovers(self):
        state = os.path.join(self.root, "same-period-correction")
        tiny = _item(
            "I-001",
            original="0.01",
            residual="0.00",
            term=60,
            in_service="2026-10",
            cumulative="0.00",
            source="user_provided",
            baselinePeriod="2026-09",
        )
        deferred = _item(
            "D-001",
            category="LONG_TERM_DEFERRED_EXPENSE",
            usage="admin",
            original="12000.00",
            term=24,
            in_service="2026-06",
            cumulative="1500.00",
            baselinePeriod="2026-09",
        )
        self._amortize(
            "2026-11",
            document=_document([tiny, deferred]),
            state=state,
            save=True,
            out=os.path.join(self.root, "same-period-nov"),
        )
        update = _document(
            [
                {
                    "objectId": "I-001",
                    "originalAmount": "60.00",
                }
            ],
            period="2026-11",
            effective="2026-11",
            policy=None,
        )
        path = self._document_file(update, "same-period-update.json")
        batch.run_basis(_args(action="update", state=state, input=path))
        module = self._module_dir(state)
        run_path = os.path.join(module, "runs", "2026-11.json")
        real_replace = os.replace

        def failing(source, destination):
            if os.path.realpath(destination) == os.path.realpath(run_path):
                raise OSError("injected run replace failure")
            return real_replace(source, destination)

        os.replace = failing
        try:
            with self.assertRaises(EfsError):
                self._amortize(
                    "2026-11", state=state, out=os.path.join(self.root, "corr-out")
                )
        finally:
            os.replace = real_replace
        marker = os.path.join(module, "blocked-history.txn.json")
        self.assertTrue(os.path.isfile(marker))
        intent = _read_json(marker)
        self.assertEqual(intent["run"]["status"], "computed")
        self.assertIn("2026-11", intent["history"]["applied"]["I-001"])
        self.assertEqual(
            batch.run_basis(
                _args(action="show", state=state, company=COMPANY, ledger=LEDGER)
            ),
            0,
        )
        self.assertFalse(os.path.exists(marker))

    def test_recovery_staging_failure_does_not_tear_state(self):
        state = os.path.join(self.root, "recovery-staging")
        self._blocked_state(state)
        self._add_d(state)
        module = self._module_dir(state)
        history_path = os.path.join(module, "blocked-history.json")
        history_before = _read_bytes(history_path)
        entry = os.path.join(SCRIPTS, "amortization_cli.py")
        injector = (
            "import os, runpy, sys\n"
            "real = os.replace\n"
            "def fail(src, dst):\n"
            "    if os.path.basename(dst) == '2026-10.json':\n"
            "        os._exit(92)\n"
            "    return real(src, dst)\n"
            "os.replace = fail\n"
            "sys.argv = sys.argv[1:]\n"
            "sys.path.insert(0, os.path.dirname(sys.argv[0]))\n"
            "runpy.run_path(sys.argv[0], run_name='__main__')\n"
        )
        result = subprocess.run(
            [
                sys.executable, "-I", "-B", "-S", "-c", injector, entry,
                "amortize", "--period", "2026-10", "--state", state,
                "--out", os.path.join(self.root, "recovery-crash"),
                "--company", COMPANY, "--ledger", LEDGER,
            ],
            cwd=self.root, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 92, result.stderr)
        marker = os.path.join(module, "blocked-history.txn.json")
        self.assertTrue(os.path.isfile(marker))
        real_commit = batch.StateStore._commit_staged

        failed = [False]

        def failing(self, temp, path, strict=False, on_replaced=None):
            if (
                os.path.basename(path) == "blocked-history.json"
                and strict
                and not failed[0]
            ):
                failed[0] = True
                os.replace(temp, path)
                if on_replaced is not None:
                    on_replaced()
                raise OSError("injected recovery history fsync failure")
            return real_commit(self, temp, path, strict, on_replaced)

        batch.StateStore._commit_staged = failing
        try:
            with self.assertRaises(EfsError):
                self._amortize(
                    "2026-10",
                    state=state,
                    out=os.path.join(self.root, "recovery-fail"),
                )
        finally:
            batch.StateStore._commit_staged = real_commit
        self.assertTrue(os.path.isfile(marker))
        self.assertEqual(_read_bytes(history_path), history_before)

    def test_migration_history_fsync_failure_is_controlled(self):
        state = os.path.join(self.root, "migration-fsync")
        self._blocked_state(state)
        self._add_d(state)
        self._amortize(
            "2026-10", state=state, out=os.path.join(self.root, "migration-oct")
        )
        module = self._module_dir(state)
        os.unlink(os.path.join(module, "blocked-history.json"))
        real_commit = batch.StateStore._commit_staged

        def failing(self, temp, path, strict=False, on_replaced=None):
            if os.path.basename(path) == "blocked-history.json" and strict:
                os.replace(temp, path)
                raise OSError("injected migration history fsync failure")
            return real_commit(self, temp, path, strict, on_replaced)

        batch.StateStore._commit_staged = failing
        try:
            with self.assertRaises(EfsError):
                self._amortize(
                    "2026-12",
                    state=state,
                    out=os.path.join(self.root, "migration-fail"),
                )
        finally:
            batch.StateStore._commit_staged = real_commit
        self.assertFalse(
            os.path.isfile(os.path.join(module, "runs", "2026-12.json"))
        )

    def test_pending_blocked_ids_must_be_configured_and_not_computed(self):
        for label, mutate in (
            ("unconfigured", lambda intent: intent["run"]["blockedItems"][0].__setitem__("objectId", "different")),
            ("computed-peer", lambda intent: intent["run"]["blockedItems"][0].__setitem__("objectId", "D-001")),
        ):
            state = os.path.join(self.root, "pending-id-" + label)
            self._blocked_state(state)
            self._add_d(state)
            self._amortize(
                "2026-10", state=state, out=os.path.join(self.root, label + "-oct")
            )
            module = self._module_dir(state)
            run = _read_json(os.path.join(module, "runs", "2026-10.json"))
            applied = _read_json(
                os.path.join(module, "blocked-history.json")
            )["applied"]
            intent = {
                "schemaVersion": "efs/amortization-block-transaction/v1",
                "status": "pending",
                "period": "2026-10",
                "run": run,
                "history": {"applied": applied},
            }
            mutate(intent)
            marker = os.path.join(module, "blocked-history.txn.json")
            _write_json(marker, intent)
            history_before = _read_bytes(
                os.path.join(module, "blocked-history.json")
            )
            with self.assertRaises(EfsError):
                self._fix_via(state, "pending-id-fix-" + label + ".json")
            self.assertTrue(os.path.isfile(marker))
            self.assertEqual(
                _read_bytes(os.path.join(module, "blocked-history.json")),
                history_before,
            )

    def test_migration_replace_failure_leaves_no_staged_file(self):
        state = os.path.join(self.root, "migration-replace")
        self._blocked_state(state)
        self._add_d(state)
        module = self._module_dir(state)
        os.unlink(os.path.join(module, "blocked-history.json"))
        history_path = os.path.join(module, "blocked-history.json")
        real_replace = os.replace

        def failing(source, destination):
            if os.path.realpath(destination) == os.path.realpath(history_path):
                raise OSError("injected migration replace failure")
            return real_replace(source, destination)

        os.replace = failing
        try:
            with self.assertRaises(EfsError):
                self._amortize(
                    "2026-12",
                    state=state,
                    out=os.path.join(self.root, "migration-replace-fail"),
                )
        finally:
            os.replace = real_replace
        self.assertFalse(os.path.exists(history_path))
        self.assertEqual(
            glob.glob(os.path.join(module, ".blocked-history.json.txn.*")), []
        )
        december = self._amortize(
            "2026-12", state=state, out=os.path.join(self.root, "migration-replace-ok")
        )
        self.assertEqual(december["status"], "partial_blocked")
        self.assertEqual(
            glob.glob(os.path.join(module, ".blocked-history.json.txn.*")), []
        )

    def test_migration_stage_open_failure_is_controlled(self):
        state = os.path.join(self.root, "migration-stage-open")
        self._blocked_state(state)
        self._add_d(state)
        module = self._module_dir(state)
        os.unlink(os.path.join(module, "blocked-history.json"))
        real_stage = batch.StateStore._stage

        def failing(self, path, data):
            if os.path.basename(path) == "blocked-history.json":
                raise OSError("injected history staging open failure")
            return real_stage(self, path, data)

        batch.StateStore._stage = failing
        try:
            with self.assertRaises(EfsError):
                self._amortize(
                    "2026-12",
                    state=state,
                    out=os.path.join(self.root, "migration-stage-fail"),
                )
        finally:
            batch.StateStore._stage = real_stage
        self.assertFalse(os.path.exists(os.path.join(module, "blocked-history.json")))
        self.assertEqual(
            glob.glob(os.path.join(module, ".blocked-history.json.txn.*")), []
        )
        december = self._amortize(
            "2026-12", state=state, out=os.path.join(self.root, "migration-stage-ok")
        )
        self.assertEqual(december["status"], "partial_blocked")

    def test_malformed_pending_detail_is_rejected(self):
        state = os.path.join(self.root, "malformed-detail")
        self._blocked_state(state)
        self._add_d(state)
        self._amortize(
            "2026-10", state=state, out=os.path.join(self.root, "malformed-oct")
        )
        module = self._module_dir(state)
        run = _read_json(os.path.join(module, "runs", "2026-10.json"))
        applied = _read_json(
            os.path.join(module, "blocked-history.json")
        )["applied"]
        run["details"][0] = {}
        marker = os.path.join(module, "blocked-history.txn.json")
        _write_json(
            marker,
            {
                "schemaVersion": "efs/amortization-block-transaction/v1",
                "status": "pending",
                "period": "2026-10",
                "run": run,
                "history": {"applied": applied},
            },
        )
        basis_before = _read_bytes(os.path.join(module, "basis.json"))
        with self.assertRaises(EfsError):
            self._fix_via(state, "malformed-detail-fix.json")
        self.assertTrue(os.path.isfile(marker))
        self.assertEqual(
            _read_bytes(os.path.join(module, "basis.json")), basis_before
        )

    def test_recovery_rollback_failure_marks_rollback_failed(self):
        state = os.path.join(self.root, "recovery-rollback")
        self._blocked_state(state)
        self._add_d(state)
        self._amortize(
            "2026-10", state=state, out=os.path.join(self.root, "recovery-rollback-oct")
        )
        self._amortize(
            "2026-12", state=state, out=os.path.join(self.root, "recovery-rollback-dec")
        )
        module = self._module_dir(state)
        run = _read_json(os.path.join(module, "runs", "2026-12.json"))
        applied = _read_json(
            os.path.join(module, "blocked-history.json")
        )["applied"]
        marker = os.path.join(module, "blocked-history.txn.json")
        _write_json(
            marker,
            {
                "schemaVersion": "efs/amortization-block-transaction/v1",
                "status": "pending",
                "period": "2026-12",
                "run": run,
                "history": {"applied": applied},
            },
        )
        real_commit = batch.StateStore._commit_staged
        real_restore = batch.StateStore._restore_file

        def failing_commit(self, temp, path, strict=False, on_replaced=None):
            if os.path.basename(path) == "blocked-history.json" and strict:
                os.replace(temp, path)
                if on_replaced is not None:
                    on_replaced()
                raise OSError("injected recovery history fsync failure")
            return real_commit(self, temp, path, strict, on_replaced)

        def failing_restore(self, path, old):
            raise OSError("injected recovery rollback failure")

        batch.StateStore._commit_staged = failing_commit
        batch.StateStore._restore_file = failing_restore
        try:
            with self.assertRaises(EfsError):
                batch.run_basis(
                    _args(action="show", state=state, company=COMPANY, ledger=LEDGER)
                )
        finally:
            batch.StateStore._commit_staged = real_commit
            batch.StateStore._restore_file = real_restore
        self.assertEqual(_read_json(marker)["status"], "rollback-failed")
        with self.assertRaises(EfsError):
            batch.run_basis(
                _args(action="show", state=state, company=COMPANY, ledger=LEDGER)
            )

    def test_upgrade_first_history_write_migrates_existing_runs(self):
        state = os.path.join(self.root, "upgrade-state")
        self._blocked_state(state)
        self._add_d(state)
        self._amortize(
            "2026-10", state=state, out=os.path.join(self.root, "upgrade-oct")
        )
        module = os.path.join(
            state,
            batch.state_component(COMPANY),
            batch.state_component(LEDGER),
            "generic-amortization",
        )
        history = os.path.join(module, "blocked-history.json")
        os.unlink(history)
        self._amortize(
            "2026-12", state=state, out=os.path.join(self.root, "upgrade-dec")
        )
        applied = _read_json(history)["applied"]["I-001"]
        self.assertIn("2026-10", applied)
        self.assertIn("2026-11", applied)
        self._add_fix(state)
        after = self._amortize(
            "2026-10", state=state, out=os.path.join(self.root, "upgrade-oct-after")
        )
        self.assertEqual(after["status"], "partial_blocked")
        self.assertEqual(after["candidateVouchers"], [])

    def test_corrupt_block_history_is_a_controlled_error(self):
        for label, contents in (
            ("syntax", "{"),
            (
                "null-value",
                '{"schemaVersion":"efs/amortization-block-history/v1",'
                '"applied":{"I-001":null}}',
            ),
        ):
            state = os.path.join(self.root, "corrupt-" + label)
            self._blocked_state(state)
            self._add_d(state)
            self._amortize(
                "2026-10", state=state, out=os.path.join(self.root, "corrupt-oct")
            )
            module = os.path.join(
                state,
                batch.state_component(COMPANY),
                batch.state_component(LEDGER),
                "generic-amortization",
            )
            with open(os.path.join(module, "blocked-history.json"), "w") as handle:
                handle.write(contents)
            fix = _document(
                [_item("I-001", baselinePeriod="2026-10")],
                period="2026-11",
                effective="2026-11",
                policy=None,
            )
            path = self._document_file(fix, "corrupt-fix-" + label + ".json")
            with self.assertRaises(EfsError):
                batch.run_basis(_args(action="add", state=state, input=path))

    def test_failed_run_archive_does_not_record_the_month(self):
        state = os.path.join(self.root, "run-failure")
        self._blocked_state(state)
        self._add_d(state)
        module = os.path.join(
            state,
            batch.state_component(COMPANY),
            batch.state_component(LEDGER),
            "generic-amortization",
        )
        runs = os.path.join(module, "runs")
        backup = os.path.join(module, "runs-backup")
        os.rename(runs, backup)
        with open(runs, "w") as handle:
            handle.write("not a directory")
        with self.assertRaises(EfsError):
            self._amortize(
                "2026-10", state=state, out=os.path.join(self.root, "fail-oct")
            )
        applied = _read_json(os.path.join(module, "blocked-history.json"))[
            "applied"
        ]["I-001"]
        self.assertNotIn("2026-10", applied)
        marker = os.path.join(module, "blocked-history.txn.json")
        self.assertTrue(os.path.isfile(marker))
        os.unlink(runs)
        os.rename(backup, runs)
        self._add_fix(state)
        self.assertFalse(os.path.exists(marker))
        october = self._amortize(
            "2026-10", state=state, out=os.path.join(self.root, "fail-oct-after")
        )
        self.assertEqual(october["status"], "partial_blocked")
        self.assertEqual(october["candidateVouchers"], [])

    def test_never_archived_earlier_month_can_use_the_correction(self):
        state = os.path.join(self.root, "never-archived")
        self._blocked_state(state)
        self._add_d(state)
        self._add_fix(state)
        october = self._amortize(
            "2026-10", state=state, out=os.path.join(self.root, "never-oct")
        )
        self.assertEqual(october["status"], "computed")
        self.assertEqual(october["totals"]["totalPeriodAmortization"], "500.00")
        self.assertTrue(
            os.path.isfile(os.path.join(self.root, "never-oct", "voucher.json"))
        )
        basis_path = os.path.join(
            state,
            batch.state_component(COMPANY),
            batch.state_component(LEDGER),
            "generic-amortization",
            "basis.json",
        )
        self.assertEqual(_read_json(basis_path)["blockedRows"], [])

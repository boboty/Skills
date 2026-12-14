"""EFS-02 batch depreciation entry, business memory and voucher aggregation.

Every material here is invented and written to a temporary directory outside the
source tree. The checks drive the same public functions the CLI uses
(``run_basis`` / ``run_depreciate``), so they cover parsing, versioning,
isolation, the single calculation core and the candidate voucher output.
"""

import decimal
import json
import os
import shutil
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

import depreciation  # noqa: E402
import depreciation_batch as batch  # noqa: E402
import enterprise_month_end as entry  # noqa: E402
from efs_core.errors import EfsError  # noqa: E402
from efs_core.voucher import parse_voucher  # noqa: E402

from tests import asset_support as A  # noqa: E402

COMPANY = "demo-batch"
LEDGER = "ledger-batch"
CURRENCY = "CNY"
EXPENSE = "560207"
ACCUMULATED = "160201"

POLICY = {
    "scale": 2,
    "rounding": "HALF_UP",
    "depreciationMethod": "STRAIGHT_LINE",
    "startRule": "MONTH_AFTER_IN_SERVICE",
    "endRule": "DISPOSAL_MONTH",
}


def _asset(
    asset_id,
    cost,
    residual=None,
    rate=None,
    life=36,
    in_service="2024-01",
    months=0,
    cumulative="0.00",
    source="book_confirmed",
    expense=EXPENSE,
    accumulated=ACCUMULATED,
    **extra
):
    row = {
        "assetId": asset_id,
        "assetName": "测试资产 " + asset_id,
        "originalCost": cost,
        "usefulLifeMonths": life,
        "inServicePeriod": in_service,
        "monthsDepreciated": months,
        "baselineCumulativeDepreciation": cumulative,
        "baselineSource": source,
    }
    if rate is not None:
        row["residualRate"] = rate
    if residual is not None:
        row["residualValue"] = residual
    if expense is not None:
        row["expenseAccountCode"] = expense
    if accumulated is not None:
        row["accumulatedDepreciationCode"] = accumulated
    row.update(extra)
    return row


def _document(assets, period="2026-11", effective=None, policy=POLICY):
    doc = {
        "schemaVersion": "efs/asset-basis/v1",
        "companyId": COMPANY,
        "ledgerId": LEDGER,
        "currency": CURRENCY,
        "periodId": period,
        "accounts": [
            {"code": ACCUMULATED, "name": "累计折旧"},
            {"code": EXPENSE, "name": "管理费用-折旧费"},
        ],
        "assets": assets,
    }
    if policy is not None:
        doc["policy"] = dict(policy)
    if effective is not None:
        doc["effectivePeriod"] = effective
    return doc


def _four_assets():
    """A-001..A-004 with CLOSING month counts stated for the 2026-11 sheet."""
    return [
        _asset("A-001", "10000.00", rate="5", life=36, in_service="2024-01",
               months=34, cumulative="8708.37"),
        _asset("A-002", "6000.00", residual="300.00", life=60,
               in_service="2026-09", months=2, cumulative="95.00"),
        _asset("A-003", "3600.00", rate="0", life=12, in_service="2026-06",
               months=5, cumulative="1200.00"),
        _asset("A-004", "1200.00", rate="0", life=12, in_service="2024-01",
               months=12, cumulative="1200.00"),
    ]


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


class BatchTestCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="efs02-batch-")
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
        return batch.run_basis(
            _args(action="init", state=self.state, input=path)
        )

    def _add(self, doc):
        path = self._document_file(doc, "add.json")
        return batch.run_basis(_args(action="add", state=self.state, input=path))

    def _update(self, doc, name="update.json"):
        path = self._document_file(doc, name)
        return batch.run_basis(
            _args(action="update", state=self.state, input=path)
        )

    def _depreciate(self, period, out=None, state=None, document=None, save=False):
        out = out or os.path.join(self.root, "out-" + period)
        args = _args(
            period=period,
            out=out,
            state=state if state is not None else self.state,
            company=COMPANY,
            ledger=LEDGER,
            save_basis=save,
        )
        if document is not None:
            args.input = self._document_file(document, "depreciate-%s.json" % period)
        batch.run_depreciate(args)
        return _read_json(os.path.join(out, "depreciation-batch-result.json"))


class VersionAndLayoutTest(BatchTestCase):
    def test_module_version_is_exposed_and_legacy_stays(self):
        self.assertEqual(batch.MODULE_VERSION, "1.1.0")
        self.assertEqual(depreciation.MODULE_VERSION, "1.0.0")

    def test_state_root_inside_installation_is_rejected(self):
        for candidate in (ROOT, SCRIPTS, os.path.join(ROOT, ".cache")):
            with self.assertRaises(EfsError) as caught:
                batch.resolve_state_root(candidate)
            self.assertEqual(caught.exception.code, batch.E_BATCH_LAYOUT)

    def test_symlink_alias_resolves_to_the_same_store(self):
        real = os.path.join(self.root, "real-state")
        link = os.path.join(self.root, "alias-state")
        os.symlink(real, link)
        self.assertEqual(
            batch.resolve_state_root(link), batch.resolve_state_root(real)
        )
        document = _document(_four_assets())
        path = self._document_file(document)
        batch.run_basis(_args(action="init", state=link, input=path))
        summary = batch.run_basis(
            _args(action="show", state=link, company=COMPANY, ledger=LEDGER)
        )
        self.assertEqual(summary, 0)
        self.assertTrue(
            os.path.isfile(
                os.path.join(real, COMPANY, LEDGER, "fixed-asset-depreciation", "basis.json")
            )
        )


class FirstImportTest(BatchTestCase):
    def test_first_import_computes_and_builds_one_voucher(self):
        document = _document(_four_assets())
        path = self._document_file(document)
        batch.run_basis(_args(action="init", state=self.state, input=path))
        result = self._depreciate("2026-11", out=self.out)

        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["voucherStatus"], "candidate")
        self.assertEqual(result["moduleVersion"], "1.1.0")
        self.assertFalse(result["posted"])
        self.assertEqual(result["totals"]["totalPeriodDepreciation"], "658.89")
        self.assertEqual(result["totals"]["assetCount"], 4)
        self.assertEqual(
            [item["assetId"] for item in result["details"]],
            ["A-001", "A-002", "A-003", "A-004"],
        )
        amounts = {item["assetId"]: item["periodDepreciation"] for item in result["details"]}
        self.assertEqual(amounts["A-001"], "263.89")
        self.assertEqual(amounts["A-002"], "95.00")
        self.assertEqual(amounts["A-003"], "300.00")
        self.assertEqual(amounts["A-004"], "0.00")
        self.assertEqual(
            {item["assetId"]: item["openingBasis"] for item in result["details"]}["A-001"],
            "book_confirmed",
        )
        self.assertEqual(len(result["candidateVouchers"]), 1)
        voucher = result["candidateVouchers"][0]
        parse_voucher(voucher)
        self.assertEqual(
            result["voucherGroups"],
            [
                {
                    "expenseAccountCode": EXPENSE,
                    "accumulatedDepreciationCode": ACCUMULATED,
                    "amount": "658.89",
                    "assetIds": ["A-001", "A-002", "A-003"],
                }
            ],
        )
        self.assertEqual(voucher["status"], "candidate")
        self.assertEqual(
            [(item["accountCode"], item["side"], item["amount"]) for item in voucher["entries"]],
            [(EXPENSE, "debit", "658.89"), (ACCUMULATED, "credit", "658.89")],
        )
        self.assertEqual(voucher["summary"], "2026-11 固定资产折旧计提")
        self.assertNotIn("虚构", json.dumps(result, ensure_ascii=False))
        self.assertTrue(
            os.path.isfile(os.path.join(self.out, "voucher.json"))
        )
        self.assertTrue(os.path.isfile(os.path.join(self.out, "summary.md")))
        self.assertTrue(os.path.isfile(os.path.join(self.out, "details.csv")))
        basis = _read_json(
            os.path.join(self.state, COMPANY, LEDGER, "fixed-asset-depreciation", "basis.json")
        )
        self.assertEqual(basis["schemaVersion"], "efs/asset-basis/v1")
        self.assertEqual(basis["moduleVersion"], "1.1.0")
        self.assertEqual([item["code"] for item in basis["accounts"]], [ACCUMULATED, EXPENSE])
        self.assertEqual(
            basis["assets"][0]["revisions"][0]["effectivePeriod"], "2026-11"
        )
        self.assertEqual(
            basis["assets"][0]["revisions"][0]["baselinePeriod"], "2026-10"
        )
        self.assertEqual(
            basis["assets"][0]["revisions"][0]["baselineMonthsDepreciated"], 33
        )
        # The query archive mirrors the delivered result and is never a base.
        run = _read_json(
            os.path.join(
                self.state, COMPANY, LEDGER, "fixed-asset-depreciation",
                "runs", "2026-11.json",
            )
        )
        self.assertEqual(run, result)

    def test_single_asset_batch(self):
        document = _document([_asset("A-003", "3600.00", rate="0", life=12,
                                     in_service="2026-06", months=5,
                                     cumulative="1200.00")])
        path = self._document_file(document)
        batch.run_basis(_args(action="init", state=self.state, input=path))
        result = self._depreciate("2026-11")
        self.assertEqual(result["totals"]["totalPeriodDepreciation"], "300.00")
        self.assertEqual(result["candidateVouchers"][0]["entries"][0]["amount"], "300.00")

    def test_initial_zero_asset_starts_in_a_later_month(self):
        document = _document(
            [_asset("NEW-001", "12000.00", rate="5", life=36,
                    in_service="2026-12", months=0, cumulative="0.00",
                    source="initial_zero")]
        )
        path = self._document_file(document)
        batch.run_basis(_args(action="init", state=self.state, input=path))
        december = self._depreciate("2026-12", out=os.path.join(self.root, "dec"))
        self.assertEqual(december["details"][0]["status"], "no-depreciation")
        self.assertEqual(december["details"][0]["periodDepreciation"], "0.00")
        self.assertEqual(december["voucherStatus"], "no_depreciation")
        self.assertEqual(december["candidateVouchers"], [])
        january = self._depreciate("2027-01", out=os.path.join(self.root, "jan"))
        self.assertEqual(january["details"][0]["periodDepreciation"], "316.67")
        self.assertEqual(january["totals"]["totalPeriodDepreciation"], "316.67")
        self.assertEqual(len(january["candidateVouchers"]), 1)


class MonthBasisTest(BatchTestCase):
    def test_closing_and_opening_declarations_agree(self):
        closing = _document(_four_assets())
        path = self._document_file(closing)
        batch.run_basis(_args(action="init", state=self.state, input=path))
        first = self._depreciate("2026-11", out=os.path.join(self.root, "c"))

        opening_assets = []
        for row in _four_assets():
            copy = dict(row)
            copy["monthsDepreciated"] = copy["monthsDepreciated"] - (
                1 if copy["assetId"] != "A-004" else 0
            )
            copy["monthsBasis"] = "OPENING"
            opening_assets.append(copy)
        other_state = os.path.join(self.root, "state-opening")
        other_path = self._document_file(_document(opening_assets), "opening.json")
        batch.run_basis(_args(action="init", state=other_state, input=other_path))
        second = self._depreciate(
            "2026-11", state=other_state, out=os.path.join(self.root, "o")
        )
        self.assertEqual(
            [item["periodDepreciation"] for item in first["details"]],
            [item["periodDepreciation"] for item in second["details"]],
        )
        self.assertEqual(
            [item["openingMonthsDepreciated"] for item in first["details"]],
            [33, 1, 4, 12],
        )

    def test_inconsistent_month_count_is_rejected_with_expected_value(self):
        assets = _four_assets()
        assets[0]["monthsDepreciated"] = 30
        path = self._document_file(_document(assets))
        with self.assertRaises(EfsError) as caught:
            batch.run_basis(_args(action="init", state=self.state, input=path))
        self.assertEqual(caught.exception.code, batch.E_BATCH_INPUT)
        self.assertIn("expects 33", caught.exception.message)
        self.assertFalse(
            os.path.isfile(
                os.path.join(self.state, COMPANY, LEDGER, "fixed-asset-depreciation", "basis.json")
            )
        )

    def test_duplicate_asset_id_is_rejected(self):
        assets = _four_assets()
        assets.append(dict(assets[0]))
        path = self._document_file(_document(assets))
        with self.assertRaises(EfsError) as caught:
            batch.run_basis(_args(action="init", state=self.state, input=path))
        self.assertEqual(caught.exception.code, batch.E_BATCH_DUPLICATE)


class ContinuousUseTest(BatchTestCase):
    def _ready_state(self):
        path = self._document_file(_document(_four_assets()))
        batch.run_basis(_args(action="init", state=self.state, input=path))

    def test_continuous_months_and_final_month_top_up(self):
        self._ready_state()
        december = self._depreciate("2026-12", out=os.path.join(self.root, "dec"))
        self.assertEqual(december["totals"]["totalPeriodDepreciation"], "658.89")
        for item in december["details"]:
            self.assertEqual(item["openingBasis"], "projected")
        january = self._depreciate("2027-01", out=os.path.join(self.root, "jan"))
        amounts = {item["assetId"]: item["periodDepreciation"] for item in january["details"]}
        self.assertEqual(amounts["A-001"], "263.85")
        self.assertEqual(amounts["A-002"], "95.00")
        self.assertEqual(amounts["A-003"], "300.00")
        self.assertEqual(january["totals"]["totalPeriodDepreciation"], "658.85")
        a1 = next(item for item in january["details"] if item["assetId"] == "A-001")
        self.assertTrue(a1["isFinalMonth"])
        self.assertEqual(a1["closingCumulative"], "9500.00")
        self.assertEqual(a1["netBookValue"], "500.00")
        february = self._depreciate("2027-02", out=os.path.join(self.root, "feb"))
        self.assertEqual(february["totals"]["totalPeriodDepreciation"], "395.00")

    def test_recompute_is_idempotent_and_runs_are_not_a_base(self):
        self._ready_state()
        first = self._depreciate("2026-11", out=os.path.join(self.root, "first"))
        second = self._depreciate("2026-11", out=os.path.join(self.root, "second"))
        self.assertEqual(first, second)
        run_path = os.path.join(
            self.state, COMPANY, LEDGER, "fixed-asset-depreciation", "runs", "2026-11.json"
        )
        with open(run_path, "w", encoding="utf-8") as handle:
            handle.write('{"corrupted": true}')
        third = self._depreciate("2026-11", out=os.path.join(self.root, "third"))
        self.assertEqual(first, third)
        self.assertEqual(
            _read_json(run_path)["totals"]["totalPeriodDepreciation"], "658.89"
        )
        # A later month is derived from the basis, not from the saved run.
        december = self._depreciate("2026-12", out=os.path.join(self.root, "dec"))
        self.assertEqual(december["totals"]["totalPeriodDepreciation"], "658.89")

    def test_month_chain_is_continuous_and_self_consistent(self):
        self._ready_state()
        previous = None
        for period in ("2026-11", "2026-12", "2027-01", "2027-02", "2027-03", "2027-04"):
            result = self._depreciate(period, out=os.path.join(self.root, period))
            current = {item["assetId"]: item for item in result["details"]}
            for item in result["details"]:
                self.assertEqual(
                    decimal.Decimal(item["closingCumulative"]),
                    decimal.Decimal(item["openingCumulative"])
                    + decimal.Decimal(item["periodDepreciation"]),
                )
            self.assertEqual(
                sum(
                    decimal.Decimal(item["periodDepreciation"])
                    for item in result["details"]
                ),
                decimal.Decimal(result["totals"]["totalPeriodDepreciation"]),
            )
            if previous is not None:
                for asset_id, item in current.items():
                    self.assertEqual(
                        item["openingCumulative"],
                        previous[asset_id]["closingCumulative"],
                    )
                    self.assertEqual(
                        item["openingMonthsDepreciated"],
                        previous[asset_id]["closingMonthsDepreciated"],
                    )
            previous = current

    def test_confirmed_new_baseline_is_book_confirmed_then_projected(self):
        self._ready_state()
        baseline_update = _document(
            [
                {
                    "assetId": "A-003",
                    "monthsDepreciated": 7,
                    "baselineCumulativeDepreciation": "1801.00",
                    "baselineSource": "book_confirmed",
                }
            ],
            period="2027-01",
            effective="2027-01",
            policy=None,
        )
        self._update(baseline_update)
        december = self._depreciate("2026-12", out=os.path.join(self.root, "dec"))
        a3 = next(item for item in december["details"] if item["assetId"] == "A-003")
        self.assertEqual(a3["periodDepreciation"], "300.00")
        self.assertEqual(a3["closingCumulative"], "1800.00")

        january = self._depreciate("2027-01", out=os.path.join(self.root, "jan"))
        a3 = next(item for item in january["details"] if item["assetId"] == "A-003")
        self.assertEqual(a3["openingBasis"], "book_confirmed")
        self.assertEqual(a3["openingCumulative"], "1801.00")
        self.assertEqual(a3["priorScheduleDelta"], "1.00")
        self.assertEqual(a3["closingCumulative"], "2101.00")

        february = self._depreciate("2027-02", out=os.path.join(self.root, "feb"))
        a3 = next(item for item in february["details"] if item["assetId"] == "A-003")
        self.assertEqual(a3["openingBasis"], "projected")
        self.assertEqual(a3["openingCumulative"], "2101.00")

    def test_update_effective_period_keeps_earlier_history(self):
        self._ready_state()
        before = self._depreciate("2026-11", out=os.path.join(self.root, "before"))
        update = _document(
            [{"assetId": "A-001", "originalCost": "20000.00", "residualValue": "1000.00"}],
            period="2027-01",
            effective="2027-01",
            policy=None,
        )
        self._update(update)
        after = self._depreciate("2026-11", out=os.path.join(self.root, "after"))
        self.assertEqual(before, after)
        january = self._depreciate("2027-01", out=os.path.join(self.root, "jan"))
        a1 = next(item for item in january["details"] if item["assetId"] == "A-001")
        self.assertEqual(a1["originalCost"], "20000.00")
        self.assertEqual(a1["effectivePeriod"], "2027-01")

    def test_disposal_update_stops_after_the_disposal_month(self):
        self._ready_state()
        before = self._depreciate("2026-11", out=os.path.join(self.root, "before"))
        update = _document(
            [{"assetId": "A-002", "disposalPeriod": "2027-02"}],
            period="2027-02",
            effective="2027-02",
            policy=None,
        )
        self._update(update)
        after = self._depreciate("2026-11", out=os.path.join(self.root, "after"))
        self.assertEqual(before, after)
        february = self._depreciate("2027-02", out=os.path.join(self.root, "feb"))
        a2 = next(item for item in february["details"] if item["assetId"] == "A-002")
        self.assertEqual(a2["disposalPeriod"], "2027-02")
        self.assertEqual(a2["periodDepreciation"], "95.00")
        march = self._depreciate("2027-03", out=os.path.join(self.root, "mar"))
        a2 = next(item for item in march["details"] if item["assetId"] == "A-002")
        self.assertEqual(a2["status"], "no-depreciation")
        self.assertEqual(a2["periodDepreciation"], "0.00")
        self.assertEqual(a2["closingCumulative"], "475.00")

    def test_added_asset_is_ignored_before_its_effective_period(self):
        self._ready_state()
        add = _document(
            [_asset("NEW-002", "7200.00", rate="0", life=24, in_service="2026-12",
                    months=0, cumulative="0.00", source="initial_zero")],
            period="2026-12",
            effective="2026-12",
            policy=None,
        )
        self._add(add)
        november = self._depreciate("2026-11", out=os.path.join(self.root, "nov"))
        self.assertIn("NEW-002", november["notEffectiveAssetIds"])
        december = self._depreciate("2026-12", out=os.path.join(self.root, "dec"))
        new = next(item for item in december["details"] if item["assetId"] == "NEW-002")
        self.assertEqual(new["periodDepreciation"], "0.00")
        january = self._depreciate("2027-01", out=os.path.join(self.root, "jan"))
        new = next(item for item in january["details"] if item["assetId"] == "NEW-002")
        self.assertEqual(new["periodDepreciation"], "300.00")

    def test_duplicate_add_conflicts_and_replay_is_idempotent(self):
        self._ready_state()
        conflicting = _document(
            [_asset("A-001", "99999.00", rate="5", life=36, in_service="2024-01",
                    months=34, cumulative="8708.37")],
            period="2026-11",
            effective="2026-11",
            policy=None,
        )
        path = self._document_file(conflicting, "conflict.json")
        with self.assertRaises(EfsError) as caught:
            batch.run_basis(_args(action="add", state=self.state, input=path))
        self.assertEqual(caught.exception.code, batch.E_BATCH_CONFLICT)
        self.assertIn("A-001", caught.exception.message)
        self.assertIn("originalCost", caught.exception.message)
        # Replaying the exact original delta is an idempotent no-op.
        replay = _document(
            [_asset("A-005", "5000.00", rate="0", life=24, in_service="2024-01",
                    months=24, cumulative="5000.00")],
            period="2026-11",
            effective="2026-11",
            policy=None,
        )
        self._add(replay)
        self._add(replay)
        basis = _read_json(
            os.path.join(self.state, COMPANY, LEDGER, "fixed-asset-depreciation", "basis.json")
        )
        self.assertEqual([item["assetId"] for item in basis["assets"]],
                         ["A-001", "A-002", "A-003", "A-004", "A-005"])


class AccountsAndVoucherTest(BatchTestCase):
    def _state_with_missing_accounts(self):
        assets = _four_assets()
        assets[2].pop("expenseAccountCode")
        assets[2].pop("accumulatedDepreciationCode")
        path = self._document_file(_document(assets))
        batch.run_basis(_args(action="init", state=self.state, input=path))

    def test_missing_accounts_still_compute_then_complete(self):
        self._state_with_missing_accounts()
        result = self._depreciate("2026-11", out=self.out)
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["voucherStatus"], "accounts_incomplete")
        self.assertEqual(result["totals"]["totalPeriodDepreciation"], "658.89")
        self.assertEqual(result["candidateVouchers"], [])
        self.assertEqual(
            result["missingAccounts"],
            [
                {
                    "assetId": "A-003",
                    "missing": ["expenseAccountCode", "accumulatedDepreciationCode"],
                }
            ],
        )
        self.assertFalse(os.path.isfile(os.path.join(self.out, "voucher.json")))
        update = _document(
            [{"assetId": "A-003", "expenseAccountCode": EXPENSE,
              "accumulatedDepreciationCode": ACCUMULATED}],
            period="2026-11",
            effective="2026-11",
            policy=None,
        )
        self._update(update)
        completed = self._depreciate("2026-11", out=self.out)
        self.assertEqual(completed["voucherStatus"], "candidate")
        self.assertEqual(completed["totals"]["totalPeriodDepreciation"], "658.89")
        self.assertEqual(len(completed["candidateVouchers"]), 1)

    def test_partial_failure_blocks_voucher_and_reports_coverage(self):
        assets = _four_assets()
        assets.append(
            _asset("A-900", "1000.00", rate="0", life=12, in_service="2024-01",
                   months=12, cumulative="1200.00")
        )
        path = self._document_file(_document(assets))
        batch.run_basis(_args(action="init", state=self.state, input=path))
        result = self._depreciate("2026-11", out=self.out)
        self.assertEqual(result["status"], "partial_blocked")
        self.assertEqual(result["voucherStatus"], "blocked")
        self.assertEqual(result["candidateVouchers"], [])
        self.assertEqual(result["totals"]["coveredDepreciation"], "658.89")
        self.assertEqual(result["totals"]["uncoveredAssetIds"], ["A-900"])
        self.assertEqual(len(result["blockedAssets"]), 1)
        self.assertEqual(result["blockedAssets"][0]["error"]["code"], "EFS_ASSET_STATE_INVALID")
        self.assertFalse(os.path.isfile(os.path.join(self.out, "voucher.json")))

    def test_all_blocked_status(self):
        path = self._document_file(
            _document(
                [_asset("A-901", "1000.00", rate="0", life=12,
                        in_service="2024-01", months=12, cumulative="1200.00")]
            )
        )
        batch.run_basis(_args(action="init", state=self.state, input=path))
        result = self._depreciate("2026-11", out=self.out)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["voucherStatus"], "blocked")
        self.assertEqual(result["totals"]["coveredDepreciation"], "0.00")

    def test_external_current_depreciation_comparison(self):
        assets = _four_assets()
        assets[0]["externalCurrentDepreciation"] = "263.90"
        assets[1]["externalCurrentDepreciation"] = "95.00"
        document = _document(assets)
        path = self._document_file(document)
        batch.run_basis(_args(action="init", state=self.state, input=path))
        result = self._depreciate("2026-11", document=document)
        comparison = result["externalComparison"]
        self.assertTrue(comparison["provided"])
        self.assertEqual(comparison["totalExternal"], "358.90")
        self.assertEqual(comparison["totalComputed"], "358.89")
        self.assertEqual(comparison["difference"], "-0.01")
        self.assertEqual(
            {item["assetId"]: item["difference"] for item in comparison["items"]},
            {"A-001": "-0.01", "A-002": "0.00"},
        )
        # External values are a review aid, never remembered as basis facts.
        basis = _read_json(
            os.path.join(self.state, COMPANY, LEDGER, "fixed-asset-depreciation", "basis.json")
        )
        self.assertNotIn("externalCurrentDepreciation", json.dumps(basis))

    def test_multiple_account_pairs_aggregate_into_groups(self):
        assets = [
            _asset("A-003", "3600.00", rate="0", life=12, in_service="2026-06",
                   months=5, cumulative="1200.00"),
            _asset("A-002", "6000.00", residual="300.00", life=60,
                   in_service="2026-09", months=2, cumulative="95.00",
                   expense="660101", accumulated="160202"),
        ]
        path = self._document_file(_document(assets))
        batch.run_basis(_args(action="init", state=self.state, input=path))
        result = self._depreciate("2026-11", out=self.out)
        self.assertEqual(result["totals"]["totalPeriodDepreciation"], "395.00")
        self.assertEqual(
            result["voucherGroups"],
            [
                {
                    "expenseAccountCode": EXPENSE,
                    "accumulatedDepreciationCode": ACCUMULATED,
                    "amount": "300.00",
                    "assetIds": ["A-003"],
                },
                {
                    "expenseAccountCode": "660101",
                    "accumulatedDepreciationCode": "160202",
                    "amount": "95.00",
                    "assetIds": ["A-002"],
                },
            ],
        )
        voucher = result["candidateVouchers"][0]
        parse_voucher(voucher)
        debits = [e for e in voucher["entries"] if e["side"] == "debit"]
        credits = [e for e in voucher["entries"] if e["side"] == "credit"]
        self.assertEqual(
            [(e["accountCode"], e["amount"]) for e in debits],
            [(EXPENSE, "300.00"), ("660101", "95.00")],
        )
        self.assertEqual(
            [(e["accountCode"], e["amount"]) for e in credits],
            [("160201", "300.00"), ("160202", "95.00")],
        )


class IsolationAndConcurrencyTest(BatchTestCase):
    def test_cross_ledger_isolation(self):
        path = self._document_file(_document(_four_assets()))
        batch.run_basis(_args(action="init", state=self.state, input=path))
        first = self._depreciate("2026-11", out=os.path.join(self.root, "l1"))
        other = _document(
            [_asset("A-001", "20000.00", rate="5", life=36, in_service="2024-01",
                    months=34, cumulative="17416.74")]
        )
        other["ledgerId"] = "ledger-other"
        other_path = self._document_file(other, "other.json")
        batch.run_basis(_args(action="init", state=self.state, input=other_path))
        args = _args(period="2026-11", out=os.path.join(self.root, "l2"),
                     state=self.state, company=COMPANY, ledger="ledger-other")
        batch.run_depreciate(args)
        second = _read_json(os.path.join(self.root, "l2", "depreciation-batch-result.json"))
        self.assertEqual(first["ledgerId"], LEDGER)
        self.assertEqual(second["ledgerId"], "ledger-other")
        self.assertEqual(first["totals"]["totalPeriodDepreciation"], "658.89")
        self.assertEqual(second["totals"]["totalPeriodDepreciation"], "527.78")
        self.assertNotEqual(
            os.path.join(self.state, COMPANY, LEDGER),
            os.path.join(self.state, COMPANY, "ledger-other"),
        )

    def test_cross_company_isolation_with_the_same_asset_id(self):
        path = self._document_file(_document(_four_assets()))
        batch.run_basis(_args(action="init", state=self.state, input=path))
        first = self._depreciate("2026-11", out=os.path.join(self.root, "company-1"))
        other = _document(
            [_asset("A-001", "20000.00", rate="5", life=36, in_service="2024-01",
                    months=34, cumulative="17416.74")]
        )
        other["companyId"] = "demo-other"
        other_path = self._document_file(other, "other-company.json")
        batch.run_basis(_args(action="init", state=self.state, input=other_path))
        out = os.path.join(self.root, "company-2")
        batch.run_depreciate(
            _args(period="2026-11", out=out, state=self.state,
                  company="demo-other", ledger=LEDGER)
        )
        second = _read_json(os.path.join(out, "depreciation-batch-result.json"))
        self.assertEqual(first["companyId"], COMPANY)
        self.assertEqual(second["companyId"], "demo-other")
        self.assertEqual(second["totals"]["totalPeriodDepreciation"], "527.78")
        self.assertEqual(
            sorted(os.listdir(os.path.join(self.state))), ["demo-batch", "demo-other"]
        )
        self.assertTrue(
            os.path.isfile(
                os.path.join(self.state, "demo-other", LEDGER,
                             "fixed-asset-depreciation", "basis.json")
            )
        )

    def test_concurrent_runs_are_serialised_and_consistent(self):
        path = self._document_file(_document(_four_assets()))
        batch.run_basis(_args(action="init", state=self.state, input=path))
        periods = ["2026-11", "2026-12", "2027-01", "2027-02"]
        errors = []

        def worker(period):
            try:
                out = os.path.join(self.root, "thread-" + period)
                batch.run_depreciate(
                    _args(period=period, out=out, state=self.state,
                          company=COMPANY, ledger=LEDGER)
                )
            except BaseException as error:  # pragma: no cover - failure branch
                errors.append(error)

        import threading

        threads = [threading.Thread(target=worker, args=(period,)) for period in periods * 2]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        for period in periods:
            first = _read_json(
                os.path.join(self.root, "thread-" + period,
                             "depreciation-batch-result.json")
            )
            serial = self._depreciate(period, out=os.path.join(self.root, "serial-" + period))
            self.assertEqual(first, serial)
            self.assertFalse(first["posted"])


class InterfaceTest(BatchTestCase):
    def test_basis_show_and_update_result(self):
        path = self._document_file(_document(_four_assets()))
        batch.run_basis(_args(action="init", state=self.state, input=path))
        self.assertEqual(
            batch.run_basis(
                _args(action="show", state=self.state, company=COMPANY, ledger=LEDGER,
                      out=os.path.join(self.root, "show-out"))
            ),
            0,
        )
        summary = _read_json(os.path.join(self.root, "show-out", "basis-summary.json"))
        self.assertEqual(summary["schemaVersion"], "efs/asset-basis-summary/v1")
        self.assertEqual(summary["assetCount"], 4)
        self.assertEqual([item["assetId"] for item in summary["assets"]],
                         ["A-001", "A-002", "A-003", "A-004"])
        self.assertTrue(all(item["accountsComplete"] for item in summary["assets"]))

    def test_cli_runs_isolated_and_reports_exit_codes(self):
        script = os.path.join(SCRIPTS, "enterprise_month_end.py")
        document = _document(_four_assets())
        input_path = self._document_file(document)
        init = subprocess.run(
            [sys.executable, "-I", "-B", "-S", script, "basis", "--action", "init",
             "--state", self.state, "--input", input_path],
            capture_output=True, text=True, cwd=tempfile.gettempdir(),
        )
        self.assertEqual(init.returncode, 0, init.stderr)
        out = os.path.join(self.root, "cli-out")
        run = subprocess.run(
            [sys.executable, "-I", "-B", "-S", script, "depreciate", "--period", "2026-11",
             "--state", self.state, "--company", COMPANY, "--ledger", LEDGER,
             "--out", out],
            capture_output=True, text=True, cwd=tempfile.gettempdir(),
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        result = _read_json(os.path.join(out, "depreciation-batch-result.json"))
        self.assertEqual(result["totals"]["totalPeriodDepreciation"], "658.89")
        broken = _document(_four_assets())
        broken["assets"][0]["monthsDepreciated"] = 30
        broken_path = self._document_file(broken, "broken.json")
        failed = subprocess.run(
            [sys.executable, "-I", "-B", "-S", script, "basis", "--action", "init",
             "--state", os.path.join(self.root, "broken-state"), "--input", broken_path],
            capture_output=True, text=True, cwd=tempfile.gettempdir(),
        )
        self.assertEqual(failed.returncode, 2)
        self.assertIn("EFS_BATCH_FAILED", failed.stderr)

    def test_legacy_run_and_verify_entry_still_work(self):
        materials = A.build_materials("2026-12")
        directory = os.path.join(self.root, "legacy-materials")
        A.write_materials(directory, materials)
        store = os.path.join(self.root, "legacy-store")
        A.seed_opening(store, materials)
        out = os.path.join(self.root, "legacy-out")
        self.assertEqual(
            entry.main(
                [
                    "run",
                    "--materials", directory,
                    "--store", store,
                    "--out", out,
                    "--execution-id", A.EXEC_2026_12,
                    "--started-at", A.start_of("2026-12"),
                ]
            ),
            0,
        )
        self.assertTrue(os.path.isfile(os.path.join(out, "month-end-result.json")))
        for name in ("month-end-result.json", "execution-record.json",
                     "depreciation-result.json"):
            shutil.copy(os.path.join(out, name), os.path.join(directory, name))
        voucher_path = os.path.join(out, "voucher.json")
        if os.path.isfile(voucher_path):
            shutil.copy(voucher_path, os.path.join(directory, "voucher.json"))
        self.assertEqual(
            entry.main(["verify", "--materials", directory, "--store", store]), 0
        )


class RuleAndModeTest(BatchTestCase):
    def test_end_rule_month_before_disposal(self):
        policy = dict(POLICY)
        policy["endRule"] = "MONTH_BEFORE_DISPOSAL"
        document = _document(
            [_asset("A-002", "6000.00", residual="300.00", life=60,
                    in_service="2026-09", months=2, cumulative="95.00")],
            policy=policy,
        )
        path = self._document_file(document)
        batch.run_basis(_args(action="init", state=self.state, input=path))
        update = _document(
            [{"assetId": "A-002", "disposalPeriod": "2027-02"}],
            period="2027-02",
            effective="2027-02",
            policy=None,
        )
        self._update(update)
        february = self._depreciate("2027-02", out=os.path.join(self.root, "feb"))
        self.assertEqual(february["details"][0]["periodDepreciation"], "0.00")
        self.assertEqual(february["details"][0]["closingCumulative"], "380.00")
        january = self._depreciate("2027-01", out=os.path.join(self.root, "jan"))
        self.assertEqual(january["details"][0]["periodDepreciation"], "95.00")

    def test_in_service_month_start_rule(self):
        policy = dict(POLICY)
        policy["startRule"] = "IN_SERVICE_MONTH"
        document = _document(
            [_asset("A-100", "1200.00", rate="0", life=12,
                    in_service="2026-11", months=0, cumulative="0.00",
                    source="initial_zero")],
            period="2026-11",
            policy=policy,
        )
        path = self._document_file(document)
        batch.run_basis(_args(action="init", state=self.state, input=path))
        november = self._depreciate("2026-11", out=os.path.join(self.root, "nov"))
        self.assertEqual(november["details"][0]["startMonth"], "2026-11")
        self.assertEqual(november["details"][0]["periodDepreciation"], "100.00")

    def test_stateless_input_mode_writes_no_state(self):
        document = _document(_four_assets())
        path = self._document_file(document)
        out = os.path.join(self.root, "stateless")
        batch.run_depreciate(_args(period="2026-11", out=out, input=path))
        self.assertTrue(os.path.isfile(os.path.join(out, "depreciation-batch-result.json")))
        self.assertFalse(os.path.isdir(self.state))

    def test_details_csv_matches_the_result(self):
        document = _document(_four_assets())
        path = self._document_file(document)
        batch.run_basis(_args(action="init", state=self.state, input=path))
        result = self._depreciate("2026-11", out=self.out)
        with open(os.path.join(self.out, "details.csv"), encoding="utf-8") as handle:
            lines = handle.read().splitlines()
        header = lines[0].split(",")
        self.assertIn("assetId", header)
        self.assertIn("periodDepreciation", header)
        asset_column = header.index("assetId")
        amount_column = header.index("periodDepreciation")
        rows = {
            line.split(",")[asset_column]: line.split(",")[amount_column]
            for line in lines[1:]
        }
        self.assertEqual(rows["A-001"], "263.89")
        self.assertEqual(rows["A-004"], "0.00")
        self.assertEqual(rows["A-003"], "300.00")
        self.assertEqual(
            sum(decimal.Decimal(value) for value in rows.values()),
            decimal.Decimal(result["totals"]["totalPeriodDepreciation"]),
        )

    def test_save_basis_requires_a_state_root(self):
        path = self._document_file(_document(_four_assets()))
        with self.assertRaises(EfsError) as caught:
            batch.run_depreciate(
                _args(period="2026-11", out=self.out, input=path, save_basis=True)
            )
        self.assertEqual(caught.exception.code, "EFS_INPUT_REQUIRED")

    def test_add_requires_an_existing_basis(self):
        path = self._document_file(
            _document(
                [_asset("A-001", "10000.00", rate="5", life=36,
                        in_service="2024-01", months=34, cumulative="8708.37")],
                effective="2026-11",
                policy=None,
            )
        )
        with self.assertRaises(EfsError) as caught:
            batch.run_basis(_args(action="add", state=self.state, input=path))
        self.assertEqual(caught.exception.code, batch.E_BATCH_BASIS_MISSING)

    def test_residual_not_below_cost_is_rejected(self):
        path = self._document_file(
            _document(
                [_asset("A-001", "1000.00", residual="1000.00", life=12,
                        in_service="2026-10", months=0, cumulative="0.00",
                        source="initial_zero")]
            )
        )
        with self.assertRaises(EfsError) as caught:
            batch.run_basis(_args(action="init", state=self.state, input=path))
        self.assertEqual(caught.exception.code, batch.E_BATCH_INPUT)
        self.assertIn("below the original cost", caught.exception.message)

    def test_noop_future_effective_period_keeps_one_revision(self):
        document = _document(_four_assets())
        path = self._document_file(document)
        batch.run_basis(_args(action="init", state=self.state, input=path))
        update = _document(
            [{"assetId": "A-001"}],
            period="2027-01",
            effective="2027-01",
            policy=None,
        )
        self._update(update)
        basis = _read_json(
            os.path.join(self.state, COMPANY, LEDGER, "fixed-asset-depreciation", "basis.json")
        )
        record = next(item for item in basis["assets"] if item["assetId"] == "A-001")
        self.assertEqual(len(record["revisions"]), 1)
        january = self._depreciate("2027-01", out=os.path.join(self.root, "jan"))
        a1 = next(item for item in january["details"] if item["assetId"] == "A-001")
        self.assertEqual(a1["effectivePeriod"], "2026-11")


if __name__ == "__main__":
    unittest.main()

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


class AccountSideConflictTest(BatchTestCase):
    """P1-1: one non-zero line with the same debit and credit account withholds
    the whole batch voucher while every computed fact stays delivered."""

    CONFLICT_CODE = "EFS_ASSET_ACCOUNT_CONFLICT"

    def _normal_asset(self):
        """A-002 from the existing ``_four_assets()`` normal coverage."""
        return dict(_four_assets()[1])

    def _conflict_asset(self, asset_id="A-902"):
        asset = self._normal_asset()
        asset["assetId"] = asset_id
        asset["expenseAccountCode"] = "1602"
        asset["accumulatedDepreciationCode"] = "1602"
        return asset

    def _zero_asset(self):
        """A-004 from the existing ``_four_assets()`` coverage, zero amount."""
        asset = dict(_four_assets()[3])
        asset["expenseAccountCode"] = "1602"
        asset["accumulatedDepreciationCode"] = "1602"
        return asset

    def _missing_asset(self):
        """A-003 from ``_four_assets()`` with both accounts absent."""
        asset = dict(_four_assets()[2])
        asset.pop("expenseAccountCode", None)
        asset.pop("accumulatedDepreciationCode", None)
        return asset

    def _run(self, document, out):
        path = self._document_file(
            document, "stateless-%s.json" % os.path.basename(out)
        )
        batch.run_depreciate(_args(period="2026-11", out=out, input=path))
        return _read_json(os.path.join(out, "depreciation-batch-result.json"))

    def _conflict_warnings(self, result):
        return [
            warning
            for warning in result["warnings"]
            if warning["code"] == self.CONFLICT_CODE
        ]

    def test_v1_single_line_conflict_withholds_only_the_voucher(self):
        # A-002 is the existing normal-control fixture: the normal 95.00 period
        # and 190.00 closing of the init.json facts are already covered by the
        # shared ``_four_assets()`` assertions in
        # ``FirstImportTest.test_first_import_computes_and_builds_one_voucher``,
        # so this case only switches the two account codes to the conflict.
        conflict_out = os.path.join(self.root, "v1-conflict")
        conflict = self._run(_document([self._conflict_asset()]), conflict_out)

        detail = conflict["details"][0]
        self.assertEqual(detail["openingCumulative"], "95.00")
        self.assertEqual(detail["periodDepreciation"], "95.00")
        self.assertEqual(detail["closingCumulative"], "190.00")
        # The aggregate equals the normal control of the same facts.
        self.assertEqual(conflict["totals"]["totalPeriodDepreciation"], "95.00")
        self.assertEqual(conflict["totals"]["totalClosingCumulative"], "190.00")
        self.assertEqual(conflict["totals"]["coveredDepreciation"], "95.00")
        self.assertEqual(conflict["totals"]["totalNetBookValue"], "5810.00")
        self.assertEqual(conflict["status"], "computed")
        self.assertEqual(conflict["voucherStatus"], "accounts_incomplete")
        self.assertFalse(conflict["posted"])
        self.assertEqual(len(conflict["details"]), 1)
        self.assertEqual(conflict["missingAccounts"], [])
        self.assertEqual(conflict["blockedAssets"], [])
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
        self.assertIn("A-902", message)
        self.assertIn("1602", message)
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
                    self._normal_asset(),
                    self._conflict_asset("A-902"),
                ]
            ),
            out,
        )
        self.assertEqual(
            [detail["assetId"] for detail in result["details"]],
            ["A-002", "A-902"],
        )
        self.assertEqual(result["totals"]["totalPeriodDepreciation"], "190.00")
        self.assertEqual(result["voucherStatus"], "accounts_incomplete")
        self.assertEqual(result["candidateVouchers"], [])
        self.assertFalse(os.path.isfile(os.path.join(out, "voucher.json")))
        self.assertEqual(result["missingAccounts"], [])
        self.assertEqual(result["blockedAssets"], [])
        warnings = self._conflict_warnings(result)
        self.assertEqual(len(warnings), 1)
        self.assertIn("A-902", warnings[0]["message"])
        self.assertNotIn("A-002", warnings[0]["message"])

    def test_v3_missing_and_conflict_are_disclosed_together(self):
        out = os.path.join(self.root, "v3-mixed")
        result = self._run(
            _document([self._missing_asset(), self._conflict_asset()]), out
        )
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["voucherStatus"], "accounts_incomplete")
        self.assertEqual(
            result["missingAccounts"],
            [
                {
                    "assetId": "A-003",
                    "missing": [
                        "expenseAccountCode",
                        "accumulatedDepreciationCode",
                    ],
                }
            ],
        )
        self.assertEqual(len(self._conflict_warnings(result)), 1)
        self.assertFalse(os.path.isfile(os.path.join(out, "voucher.json")))

    def test_v3_zero_amount_conflict_row_does_not_block_a_normal_voucher(self):
        out = os.path.join(self.root, "v3-zero")
        result = self._run(
            _document([self._normal_asset(), self._zero_asset()]), out
        )
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["voucherStatus"], "candidate")
        self.assertEqual(result["totals"]["totalPeriodDepreciation"], "95.00")
        self.assertEqual(len(result["candidateVouchers"]), 1)
        self.assertEqual(self._conflict_warnings(result), [])
        self.assertEqual(
            [group["assetIds"] for group in result["voucherGroups"]],
            [["A-002"]],
        )
        self.assertTrue(os.path.isfile(os.path.join(out, "voucher.json")))

    def test_v3_all_zero_pure_missing_and_partial_block_keep_the_old_behaviour(
        self,
    ):
        zero_result = self._run(
            _document([self._zero_asset()]),
            os.path.join(self.root, "v3-all-zero"),
        )
        self.assertEqual(zero_result["status"], "computed")
        self.assertEqual(zero_result["voucherStatus"], "no_depreciation")
        self.assertEqual(zero_result["candidateVouchers"], [])
        self.assertEqual(self._conflict_warnings(zero_result), [])

        missing_result = self._run(
            _document([self._missing_asset()]),
            os.path.join(self.root, "v3-pure-missing"),
        )
        self.assertEqual(missing_result["status"], "computed")
        self.assertEqual(missing_result["voucherStatus"], "accounts_incomplete")
        self.assertEqual(
            missing_result["missingAccounts"],
            [
                {
                    "assetId": "A-003",
                    "missing": [
                        "expenseAccountCode",
                        "accumulatedDepreciationCode",
                    ],
                }
            ],
        )
        self.assertEqual(self._conflict_warnings(missing_result), [])

        blocked = _asset(
            "A-900",
            "1000.00",
            rate="0",
            life=12,
            in_service="2024-01",
            months=12,
            cumulative="1200.00",
        )
        blocked_result = self._run(
            _document([self._conflict_asset(), blocked]),
            os.path.join(self.root, "v3-blocked"),
        )
        self.assertEqual(blocked_result["status"], "partial_blocked")
        self.assertEqual(blocked_result["voucherStatus"], "blocked")
        self.assertEqual(blocked_result["candidateVouchers"], [])
        blocked_codes = [
            warning["code"] for warning in blocked_result["warnings"]
        ]
        self.assertIn("EFS_ASSET_BATCH_BLOCKED", blocked_codes)
        self.assertIn(self.CONFLICT_CODE, blocked_codes)

    def test_conflict_warning_is_one_per_conflicting_object(self):
        result = self._run(
            _document(
                [
                    self._conflict_asset("A-902"),
                    self._conflict_asset("A-903"),
                ]
            ),
            os.path.join(self.root, "per-object"),
        )
        warnings = self._conflict_warnings(result)
        self.assertEqual(len(warnings), 2)
        messages = sorted(warning["message"] for warning in warnings)
        self.assertIn("A-902", messages[0])
        self.assertIn("A-903", messages[1])

    def test_v4_the_same_output_directory_recovers_after_the_fix(self):
        out = os.path.join(self.root, "v4")
        voucher_path = os.path.join(out, "voucher.json")

        first = self._run(_document([self._normal_asset()]), out)
        self.assertEqual(first["voucherStatus"], "candidate")
        self.assertTrue(os.path.isfile(voucher_path))

        conflict = self._run(_document([self._conflict_asset()]), out)
        self.assertEqual(conflict["voucherStatus"], "accounts_incomplete")
        self.assertEqual(conflict["candidateVouchers"], [])
        self.assertFalse(os.path.isfile(voucher_path))

        corrected_asset = self._conflict_asset()
        corrected_asset["expenseAccountCode"] = "6602"
        corrected = self._run(_document([corrected_asset]), out)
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


class CrossVersionContinuityTest(BatchTestCase):
    """A parameter change continues the previously stored monthly chain.

    Every amount below is invented and compared with :class:`decimal.Decimal`.
    The fixtures mirror the independent acceptance sample but are inline, so the
    tests never read an external evidence directory.
    """

    @staticmethod
    def _period_range(first, last):
        year, month = (int(part) for part in first.split("-"))
        end_year, end_month = (int(part) for part in last.split("-"))
        periods = []
        while (year, month) <= (end_year, end_month):
            periods.append("%04d-%02d" % (year, month))
            month += 1
            if month == 13:
                year, month = year + 1, 1
        return periods

    @staticmethod
    def _a002(residual="300.00"):
        return _asset(
            "A-002",
            "6000.00",
            residual=residual,
            life=60,
            in_service="2026-09",
            months=2,
            monthsBasis="CLOSING",
            monthsPeriod="2026-11",
            cumulative="95.00",
        )

    def _init_a002(self):
        self._init(_document([self._a002()]))

    def _update_residual(self, residual, effective="2027-01"):
        self._update(
            _document(
                [{"assetId": "A-002", "residualValue": residual}],
                period=effective,
                effective=effective,
                policy=None,
            )
        )

    def _only_detail(self, result, asset_id="A-002"):
        return next(item for item in result["details"] if item["assetId"] == asset_id)

    def _dec(self, value):
        return decimal.Decimal(value)

    def test_v1_residual_change_continues_from_the_previous_closing(self):
        self._init_a002()
        november = self._depreciate("2026-11", out=os.path.join(self.root, "nov"))
        december = self._depreciate("2026-12", out=os.path.join(self.root, "dec"))
        self._update_residual("600.00")
        january = self._depreciate("2027-01", out=os.path.join(self.root, "jan"))
        february = self._depreciate("2027-02", out=os.path.join(self.root, "feb"))

        baseline = self._only_detail(november)
        self.assertEqual(baseline["openingMonthsDepreciated"], 1)
        self.assertEqual(self._dec(baseline["openingCumulative"]), self._dec("95.00"))
        self.assertEqual(self._dec(baseline["periodDepreciation"]), self._dec("95.00"))
        self.assertEqual(baseline["openingBasis"], "book_confirmed")

        closing = self._only_detail(december)
        self.assertEqual(self._dec(closing["periodDepreciation"]), self._dec("95.00"))
        self.assertEqual(self._dec(closing["closingCumulative"]), self._dec("285.00"))

        opening = self._only_detail(january)
        self.assertEqual(opening["openingMonthsDepreciated"], 3)
        self.assertEqual(self._dec(opening["openingCumulative"]), self._dec("285.00"))
        self.assertEqual(opening["openingBasis"], "projected")
        self.assertEqual(self._dec(opening["periodDepreciation"]), self._dec("90.00"))
        self.assertEqual(self._dec(opening["closingCumulative"]), self._dec("375.00"))
        self.assertEqual(self._dec(opening["netBookValue"]), self._dec("5625.00"))

        next_month = self._only_detail(february)
        self.assertEqual(next_month["openingMonthsDepreciated"], 4)
        self.assertEqual(self._dec(next_month["openingCumulative"]), self._dec("375.00"))

    def test_v2_monthly_chain_and_final_closure(self):
        self._init_a002()
        self._update_residual("600.00")
        periods = self._period_range("2026-11", "2031-10")
        self.assertEqual(len(periods), 60)

        previous = None
        accrued = self._dec("0.00")
        for period in periods:
            result = self._depreciate(period, out=os.path.join(self.root, period))
            self.assertEqual(len(result["details"]), 1)
            item = self._only_detail(result)
            opening = self._dec(item["openingCumulative"])
            current = self._dec(item["periodDepreciation"])
            closing = self._dec(item["closingCumulative"])
            self.assertEqual(closing, opening + current)
            if previous is not None:
                self.assertEqual(opening, self._dec(previous["closingCumulative"]))
                self.assertEqual(
                    item["openingMonthsDepreciated"],
                    previous["closingMonthsDepreciated"],
                )
            if current != 0:
                self.assertEqual(result["voucherStatus"], "candidate")
                self.assertFalse(result["posted"])
                voucher = result["candidateVouchers"][0]
                self.assertEqual(voucher["status"], "candidate")
                debits = sum(
                    decimal.Decimal(entry["amount"])
                    for entry in voucher["entries"]
                    if entry["side"] == "debit"
                )
                credits = sum(
                    decimal.Decimal(entry["amount"])
                    for entry in voucher["entries"]
                    if entry["side"] == "credit"
                )
                self.assertEqual(debits, current)
                self.assertEqual(credits, current)
                accrued += current
            else:
                self.assertEqual(result["voucherStatus"], "no_depreciation")
                self.assertEqual(result["candidateVouchers"], [])
            if period == "2031-08":
                self.assertEqual(closing, self._dec("5325.00"))
            if period == "2031-09":
                self.assertEqual(current, self._dec("75.00"))
                self.assertEqual(closing, self._dec("5400.00"))
                self.assertEqual(self._dec(item["netBookValue"]), self._dec("600.00"))
            if period == "2031-10":
                self.assertEqual(current, self._dec("0.00"))
                self.assertEqual(closing, self._dec("5400.00"))
            previous = item

        self.assertEqual(accrued, self._dec("5305.00"))
        self.assertEqual(self._dec("95.00") + accrued, self._dec("5400.00"))

    def test_v3_history_multi_version_direct_jump_and_repeat(self):
        self._init_a002()
        before = self._depreciate("2026-12", out=os.path.join(self.root, "dec-before"))
        self._update_residual("600.00")
        after = self._depreciate("2026-12", out=os.path.join(self.root, "dec-after"))
        self.assertEqual(before, after)

        direct = self._depreciate("2027-01", out=os.path.join(self.root, "jan-direct"))
        repeat = self._depreciate("2027-01", out=os.path.join(self.root, "jan-repeat"))
        self.assertEqual(direct, repeat)
        self._depreciate("2026-11", out=os.path.join(self.root, "nov"))
        sequential = self._depreciate("2027-01", out=os.path.join(self.root, "jan-seq"))
        self.assertEqual(direct, sequential)
        self.assertEqual(
            self._dec(self._only_detail(sequential)["closingCumulative"]),
            self._dec("375.00"),
        )

        self._update(
            _document(
                [
                    {
                        "assetId": "A-002",
                        "originalCost": "7200.00",
                        "usefulLifeMonths": 66,
                    }
                ],
                period="2027-02",
                effective="2027-02",
                policy=None,
            )
        )
        february = self._only_detail(
            self._depreciate("2027-02", out=os.path.join(self.root, "feb"))
        )
        self.assertEqual(february["originalCost"], "7200.00")
        self.assertEqual(february["usefulLifeMonths"], 66)
        self.assertEqual(february["openingMonthsDepreciated"], 4)
        self.assertEqual(self._dec(february["openingCumulative"]), self._dec("375.00"))
        self.assertEqual(self._dec(february["periodDepreciation"]), self._dec("100.00"))
        self.assertEqual(self._dec(february["closingCumulative"]), self._dec("475.00"))
        # History stays on the terms that were in force in those months.
        self.assertEqual(
            before, self._depreciate("2026-12", out=os.path.join(self.root, "dec-final"))
        )

    def test_v4_carry_over_limit_blocks_without_a_candidate(self):
        self._init_a002()
        self._update_residual("5800.00")
        january = self._depreciate("2027-01", out=os.path.join(self.root, "jan"))
        self.assertEqual(january["status"], "blocked")
        self.assertEqual(january["voucherStatus"], "blocked")
        self.assertEqual(january["candidateVouchers"], [])
        self.assertEqual(january["details"], [])
        self.assertEqual(len(january["blockedAssets"]), 1)
        blocked = january["blockedAssets"][0]
        self.assertEqual(blocked["assetId"], "A-002")
        self.assertEqual(blocked["error"]["code"], "EFS_ASSET_STATE_INVALID")
        self.assertEqual(blocked["error"]["path"], "/openingCumulativeDepreciation")
        self.assertIn("exceeds the depreciable amount", blocked["error"]["message"])

    def test_v4_confirmed_new_baseline_still_takes_priority(self):
        self._init(
            _document(
                [
                    _asset(
                        "A-003",
                        "3600.00",
                        rate="0",
                        life=12,
                        in_service="2026-06",
                        months=5,
                        cumulative="1200.00",
                    )
                ]
            )
        )
        self._update(
            _document(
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
        )
        january = self._only_detail(
            self._depreciate("2027-01", out=os.path.join(self.root, "jan")), "A-003"
        )
        self.assertEqual(january["openingBasis"], "book_confirmed")
        self.assertEqual(self._dec(january["openingCumulative"]), self._dec("1801.00"))
        self.assertEqual(self._dec(january["periodDepreciation"]), self._dec("300.00"))
        self.assertEqual(self._dec(january["closingCumulative"]), self._dec("2101.00"))
        february = self._only_detail(
            self._depreciate("2027-02", out=os.path.join(self.root, "feb")), "A-003"
        )
        self.assertEqual(february["openingBasis"], "projected")
        self.assertEqual(self._dec(february["openingCumulative"]), self._dec("2101.00"))


class BasisDigestTest(BatchTestCase):
    """``basisDigest`` must cover the revisions actually walked for the opening.

    Two states can hold the same target revision yet different earlier terms on
    the same carried baseline.  Those earlier terms change the month's opening
    and closing, so they must also change the provenance digest.  The fixtures
    are inline and invented, and amounts are compared as Decimal.
    """

    # Captured from the single-revision behaviour before the segment fix; the
    # single-revision canonical form must stay byte-for-byte compatible.
    SINGLE_VERSION_DIGEST = (
        "b7461a77bcfe322bbf8653cdf410d329ec087ab99c600a6aa6056b8d76d44155"
    )

    @staticmethod
    def _a002(residual):
        return _asset(
            "A-002",
            "6000.00",
            residual=residual,
            life=60,
            in_service="2026-09",
            months=2,
            monthsBasis="CLOSING",
            monthsPeriod="2026-11",
            cumulative="95.00",
        )

    def _state(self, tag, residual):
        state = os.path.join(self.root, tag, "state")
        path = os.path.join(self.root, tag, "init.json")
        _write_json(path, _document([self._a002(residual)]))
        batch.run_basis(_args(action="init", state=state, input=path))
        return state

    def _change_residual(self, state, tag, residual, effective="2027-01"):
        path = os.path.join(self.root, tag, "update-" + effective + ".json")
        _write_json(
            path,
            _document(
                [{"assetId": "A-002", "residualValue": residual}],
                period=effective,
                effective=effective,
                policy=None,
            ),
        )
        batch.run_basis(_args(action="update", state=state, input=path))

    def test_digest_distinguishes_history_that_changes_the_opening(self):
        state_a = self._state("a", "300.00")
        self._change_residual(state_a, "a", "600.00")
        january_a = self._depreciate(
            "2027-01", out=os.path.join(self.root, "a", "jan"), state=state_a
        )

        state_b = self._state("b", "480.00")
        self._change_residual(state_b, "b", "600.00")
        january_b = self._depreciate(
            "2027-01", out=os.path.join(self.root, "b", "jan"), state=state_b
        )

        first = january_a["details"][0]
        other = january_b["details"][0]
        # The target-month revision is identical in both states ...
        for key in (
            "effectivePeriod",
            "originalCost",
            "residualValue",
            "usefulLifeMonths",
            "baselinePeriod",
            "baselineSource",
        ):
            self.assertEqual(first[key], other[key])
        self.assertEqual(first["residualValue"], "600.00")
        # ... but the earlier applied history differs and moves the opening.
        self.assertEqual(
            decimal.Decimal(first["openingCumulative"]), decimal.Decimal("285.00")
        )
        self.assertEqual(
            decimal.Decimal(first["closingCumulative"]), decimal.Decimal("375.00")
        )
        self.assertEqual(
            decimal.Decimal(other["openingCumulative"]), decimal.Decimal("279.00")
        )
        self.assertEqual(
            decimal.Decimal(other["closingCumulative"]), decimal.Decimal("369.00")
        )
        self.assertNotEqual(january_a["basisDigest"], january_b["basisDigest"])

    def test_digest_is_stable_and_ignores_future_revisions(self):
        state = self._state("stable", "300.00")
        self._change_residual(state, "stable", "600.00")
        january = self._depreciate(
            "2027-01", out=os.path.join(self.root, "stable", "jan"), state=state
        )
        repeated = self._depreciate(
            "2027-01", out=os.path.join(self.root, "stable", "jan-repeat"), state=state
        )
        self.assertEqual(january["basisDigest"], repeated["basisDigest"])
        self.assertEqual(january, repeated)

        # A later revision must not rewrite an earlier month's provenance.
        self._change_residual(state, "stable", "900.00", effective="2028-01")
        after_future = self._depreciate(
            "2027-01", out=os.path.join(self.root, "stable", "jan-future"), state=state
        )
        self.assertEqual(january["basisDigest"], after_future["basisDigest"])
        self.assertEqual(january["details"], after_future["details"])

    def test_single_version_digest_keeps_its_established_value(self):
        state = self._state("single", "300.00")
        november = self._depreciate(
            "2026-11", out=os.path.join(self.root, "single", "nov"), state=state
        )
        self.assertEqual(november["basisDigest"], self.SINGLE_VERSION_DIGEST)


if __name__ == "__main__":
    unittest.main()

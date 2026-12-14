"""EFS-02 fixed-asset depreciation: straight line, schedule and boundaries.

Every material here is invented and written to a temporary directory. The
checks drive the packaged entry through the shared month-end assembly, so they
cover the same path a real invocation uses (parse -> validate -> compute).
"""

import os
import shutil
import tempfile
import unittest
import decimal

from tests import asset_support as A

import depreciation
import enterprise_month_end as entry
import month_end_snapshot as snap
from efs_core import errors as E
from efs_core.errors import EfsError

EXEC = "44444444-4444-4444-8444-444444444444"


def _run(period_id="2026-12", ledger=None, policy=None, opening_period=None):
    root = tempfile.mkdtemp(prefix="efs02-calc-")
    store_dir = os.path.join(root, "store")
    materials = A.build_materials(
        period_id, ledger=ledger, policy=policy, opening_period=opening_period
    )
    directory = os.path.join(root, "materials")
    A.write_materials(directory, materials)
    A.seed_opening(store_dir, materials, opening_period=opening_period)
    assembled, _store, _ledger, _policy, _identity = A.run_month(
        directory, store_dir, os.path.join(root, "out"), EXEC, A.start_of(period_id)
    )
    return assembled, materials, store_dir, root


def _run_custom_opening(period_id, mutate, ledger=None, policy=None, opening_period=None):
    root = tempfile.mkdtemp(prefix="efs02-calc-")
    store_dir = os.path.join(root, "store")
    materials = A.build_materials(
        period_id, ledger=ledger, policy=policy, opening_period=opening_period
    )
    directory = os.path.join(root, "materials")
    A.write_materials(directory, materials)
    opening_period = opening_period or snap.previous_period(period_id)
    snapshot, confirmation = A.custom_opening(
        materials["asset-ledger.json"],
        materials["depreciation-policy.json"],
        opening_period,
        mutate,
    )
    A.seed_raw_opening(
        store_dir, materials["asset-ledger.json"], snapshot, confirmation
    )
    assembled, _store, _ledger, _policy, _identity = A.run_month(
        directory, store_dir, os.path.join(root, "out"), EXEC, A.start_of(period_id)
    )
    return assembled, materials, root


def _run_book_opening(period_id, cumulative_text, ledger=None, policy=None, opening_period=None):
    root = tempfile.mkdtemp(prefix="efs02-calc-")
    store_dir = os.path.join(root, "store")
    materials = A.build_materials(
        period_id, ledger=ledger, policy=policy, opening_period=opening_period
    )
    directory = os.path.join(root, "materials")
    A.write_materials(directory, materials)
    opening_period = opening_period or snap.previous_period(period_id)
    snapshot, confirmation = A.book_confirmed_opening(
        materials["asset-ledger.json"],
        materials["depreciation-policy.json"],
        opening_period,
        cumulative_text,
    )
    A.seed_raw_opening(
        store_dir, materials["asset-ledger.json"], snapshot, confirmation
    )
    assembled, _store, _ledger, _policy, _identity = A.run_month(
        directory, store_dir, os.path.join(root, "out"), EXEC, A.start_of(period_id)
    )
    return assembled, materials, root


def _core(**changes):
    data = {
        "period_id": "2026-12",
        "scale": 2,
        "rounding": "HALF_UP",
        "start_rule": "MONTH_AFTER_IN_SERVICE",
        "end_rule": "DISPOSAL_MONTH",
        "asset_id": "asset-001",
        "original_cost": "120000.00",
        "residual_value": "6000.00",
        "useful_life_months": 60,
        "in_service_period": "2026-01",
        "opening_months_depreciated": 10,
        "opening_cumulative_depreciation": "19000.00",
        "opening_basis": "book_confirmed",
    }
    data.update(changes)
    return depreciation.compute_asset_depreciation(**data)


class DepreciationTest(unittest.TestCase):
    def setUp(self):
        self.roots = []

    def tearDown(self):
        for root in self.roots:
            shutil.rmtree(root, ignore_errors=True)

    def keep(self, root):
        self.roots.append(root)
        return root

    def assert_blocked(self, assembled, code):
        result = assembled.result
        self.assertEqual(result.execution_record.status, "blocked")
        self.assertEqual(result.candidate_vouchers, ())
        self.assertIsNone(assembled.holder.get("outcome"))
        codes = [issue.code for issue in result.issues]
        self.assertIn(code, codes)
        self.assertTrue(all(issue.severity == "blocking" for issue in result.issues))

    def test_straight_line_current_month(self):
        assembled, _materials, _store, root = _run()
        self.keep(root)
        outcome = assembled.holder["outcome"]
        self.assertEqual(outcome.status, "accrued")
        self.assertEqual(outcome.amount_text, "1900.00")
        self.assertEqual(outcome.cumulative_text, "20900.00")
        self.assertEqual(outcome.remaining_months, 49)
        self.assertEqual(outcome.net_book_text, "99100.00")
        self.assertFalse(outcome.is_final)
        self.assertEqual(
            outcome.schedule,
            {
                "startMonth": "2026-02",
                "lastDepreciationMonth": "2031-01",
                "isFinalMonth": False,
            },
        )
        result = assembled.result
        self.assertEqual(result.execution_record.status, "success")
        self.assertEqual(result.execution_record.decision, "new")
        self.assertEqual(len(result.candidate_vouchers), 1)
        voucher = result.candidate_vouchers[0]
        sides = {(entry.account_code, entry.side) for entry in voucher.entries}
        self.assertEqual(sides, {("5101", "debit"), ("1602", "credit")})
        self.assertEqual({entry.amount for entry in voucher.entries}, {"1900.00"})

    def test_start_after_service_versus_in_service_month(self):
        after, _m, _s, root = _run()
        self.keep(root)
        self.assertEqual(after.holder["outcome"].schedule["startMonth"], "2026-02")
        same, _m, _s, root = _run(
            "2026-02",
            ledger=A.ledger_obj(usefulLifeMonths=3),
            policy=A.policy_obj(startRule="IN_SERVICE_MONTH"),
        )
        self.keep(root)
        self.assertEqual(same.holder["outcome"].schedule["startMonth"], "2026-01")
        self.assertEqual(same.holder["outcome"].amount_text, "38000.00")

    def test_final_month_tops_up_without_crossing_residual(self):
        ledger = A.ledger_obj(
            originalCost="1000.00", residualValue="100.00", usefulLifeMonths=7
        )
        assembled, _materials, _store, root = _run("2026-08", ledger=ledger)
        self.keep(root)
        outcome = assembled.holder["outcome"]
        self.assertTrue(outcome.is_final)
        self.assertEqual(outcome.amount_text, "128.58")
        self.assertEqual(assembled.result.execution_record.status, "success")
        self.assertEqual(
            outcome.professional["computation"]["tailTopUp"], "0.01"
        )
        self.assertEqual(outcome.cumulative_text, "900.00")
        self.assertEqual(outcome.net_book_text, "100.00")
        self.assertEqual(outcome.remaining_months, 0)
        # Scheduled monthly amount is 900/7 = 128.57 after HALF_UP quantization.
        self.assertEqual(
            outcome.professional["computation"]["monthlyDepreciation"], "128.57"
        )

    def test_fully_depreciated_stops(self):
        assembled, _materials, _store, root = _run(
            "2026-04", ledger=A.ledger_obj(usefulLifeMonths=2)
        )
        self.keep(root)
        outcome = assembled.holder["outcome"]
        self.assertEqual(outcome.status, "no-depreciation")
        self.assertEqual(outcome.amount_text, "0.00")
        self.assertEqual(outcome.cumulative_text, "114000.00")
        self.assertEqual(outcome.net_book_text, "6000.00")
        self.assertEqual(outcome.remaining_months, 0)
        self.assertEqual(assembled.result.candidate_vouchers, ())

    def test_before_start_month_does_not_depreciate(self):
        assembled, _m, _s, root = _run(
            "2026-01",
            ledger=A.ledger_obj(inServiceDate="2026-03-15"),
            opening_period="2025-12",
        )
        self.keep(root)
        outcome = assembled.holder["outcome"]
        self.assertEqual(outcome.status, "no-depreciation")
        self.assertEqual(outcome.amount_text, "0.00")

    def test_disposal_month_included(self):
        assembled, _m, _s, root = _run(
            "2026-06", ledger=A.ledger_obj(disposalDate="2026-06-10")
        )
        self.keep(root)
        outcome = assembled.holder["outcome"]
        self.assertEqual(outcome.status, "accrued")
        self.assertEqual(outcome.amount_text, "1900.00")
        self.assertEqual(
            outcome.schedule["lastDepreciationMonth"], "2026-06"
        )

    def test_disposal_month_excluded(self):
        assembled, _m, _s, root = _run(
            "2026-06",
            ledger=A.ledger_obj(disposalDate="2026-06-10"),
            policy=A.policy_obj(endRule="MONTH_BEFORE_DISPOSAL"),
        )
        self.keep(root)
        outcome = assembled.holder["outcome"]
        self.assertEqual(outcome.status, "no-depreciation")
        self.assertEqual(outcome.schedule["lastDepreciationMonth"], "2026-05")

    def test_disposal_in_in_service_month_before_start_is_zero(self):
        assembled, _m, _s, root = _run(
            "2026-06",
            ledger=A.ledger_obj(
                inServiceDate="2026-05-10", disposalDate="2026-05-20"
            ),
            policy=A.policy_obj(endRule="MONTH_BEFORE_DISPOSAL"),
        )
        self.keep(root)
        outcome = assembled.holder["outcome"]
        self.assertEqual(outcome.status, "no-depreciation")
        self.assertEqual(outcome.amount_text, "0.00")
        self.assertEqual(outcome.months_depreciated, 0)
        self.assertEqual(outcome.schedule["lastDepreciationMonth"], "2026-04")
        self.assertEqual(assembled.result.candidate_vouchers, ())

    def test_mid_term_onboarding_continues(self):
        assembled, _materials, _store, root = _run(
            "2026-09", ledger=A.ledger_obj(inServiceDate="2026-05-10")
        )
        self.keep(root)
        outcome = assembled.holder["outcome"]
        self.assertEqual(outcome.schedule["startMonth"], "2026-06")
        self.assertEqual(outcome.professional["prior"]["monthsDepreciated"], 3)
        self.assertEqual(outcome.amount_text, "1900.00")
        self.assertEqual(outcome.cumulative_text, "7600.00")

    def test_missing_usage_mapping_blocks(self):
        assembled, _materials, _store, root = _run(
            policy=A.policy_obj(
                usageAccounts=[
                    {
                        "usage": "admin",
                        "expenseAccountCode": "5101",
                        "accumulatedDepreciationCode": "1602",
                    }
                ]
            )
        )
        self.keep(root)
        self.assert_blocked(assembled, "EFS_ASSET_MAPPING_MISSING")

    def test_residual_leaves_no_base_blocks(self):
        assembled, _m, _s, root = _run(
            ledger=A.ledger_obj(originalCost="1000.00", residualValue="1000.00")
        )
        self.keep(root)
        self.assert_blocked(assembled, "EFS_ASSET_TERM_INVALID")

    def test_wrong_prior_cost_blocks(self):
        def mutate(content):
            content["originalCost"] = "120001.00"

        assembled, _m, root = _run_custom_opening("2026-12", mutate)
        self.keep(root)
        self.assert_blocked(assembled, "EFS_ASSET_PRIOR_MISMATCH")

    def test_wrong_prior_life_blocks(self):
        def mutate(content):
            content["usefulLifeMonths"] = 59

        assembled, _m, root = _run_custom_opening("2026-12", mutate)
        self.keep(root)
        self.assert_blocked(assembled, "EFS_ASSET_PRIOR_MISMATCH")

    def test_consistent_book_prior_cumulative_is_not_blocked(self):
        # A book-confirmed opening that differs from the theoretical schedule is
        # accepted and disclosed; it is no longer a hard block.
        def mutate(content):
            content["cumulativeDepreciation"] = "19001.00"
            content["netBookValue"] = "100999.00"

        assembled, _m, root = _run_custom_opening("2026-12", mutate)
        self.keep(root)
        result = assembled.result
        self.assertEqual(result.execution_record.status, "success")
        self.assertEqual(result.issues, ())
        self.assertEqual(len(result.candidate_vouchers), 1)
        outcome = assembled.holder["outcome"]
        self.assertEqual(outcome.amount_text, "1900.00")
        self.assertEqual(outcome.cumulative_text, "20901.00")
        self.assertEqual(outcome.professional["opening"]["priorScheduleDelta"], "1.00")
        self.assertEqual(
            [issue["code"] for issue in outcome.professional["issues"]],
            [depreciation.E_ASSET_PRIOR_SCHEDULE_DIFF],
        )
        self.assertTrue(
            all(issue["severity"] == "warning" for issue in outcome.professional["issues"])
        )

    def test_inconsistent_prior_net_book_still_blocks(self):
        # Structural inconsistency (a cumulative that does not match its net book
        # value) remains a hard prior mismatch block.
        def mutate(content):
            content["cumulativeDepreciation"] = "19001.00"

        assembled, _m, root = _run_custom_opening("2026-12", mutate)
        self.keep(root)
        self.assert_blocked(assembled, "EFS_ASSET_PRIOR_MISMATCH")

    def test_book_opening_difference_is_disclosed_not_blocked(self):
        ledger = A.ledger_obj(
            assetId="000020",
            assetName="虚构零二零",
            originalCost="21415.93",
            residualValue="1070.80",
            usefulLifeMonths=36,
            inServiceDate="2024-06-15",
        )
        assembled, _materials, root = _run_book_opening(
            "2026-12", "16389.13", ledger=ledger
        )
        self.keep(root)
        result = assembled.result
        self.assertEqual(result.execution_record.status, "success")
        self.assertEqual(result.issues, ())
        self.assertEqual(len(result.candidate_vouchers), 1)
        outcome = assembled.holder["outcome"]
        self.assertEqual(outcome.status, "accrued")
        self.assertEqual(outcome.amount_text, "565.14")
        self.assertEqual(outcome.monthly_text, "565.14")
        self.assertEqual(outcome.cumulative_text, "16954.27")
        self.assertEqual(outcome.net_book_text, "4461.66")
        self.assertEqual(outcome.months_depreciated, 30)
        professional = outcome.professional
        self.assertEqual(professional["prior"]["cumulativeDepreciation"], "16389.13")
        self.assertEqual(
            professional["opening"]["theoreticalOpeningCumulative"], "16389.06"
        )
        self.assertEqual(professional["opening"]["priorScheduleDelta"], "0.07")
        self.assertEqual(
            professional["issues"][0]["code"], depreciation.E_ASSET_PRIOR_SCHEDULE_DIFF
        )
        voucher = result.candidate_vouchers[0]
        self.assertEqual({entry.amount for entry in voucher.entries}, {"565.14"})
        self.assertEqual(
            {(entry.account_code, entry.side) for entry in voucher.entries},
            {("5101", "debit"), ("1602", "credit")},
        )

    def test_book_opening_is_not_rewritten(self):
        ledger = A.ledger_obj(
            assetId="000020",
            originalCost="21415.93",
            residualValue="1070.80",
            usefulLifeMonths=36,
            inServiceDate="2024-06-15",
        )
        assembled, _materials, root = _run_book_opening(
            "2026-12", "16389.13", ledger=ledger
        )
        self.keep(root)
        outcome = assembled.holder["outcome"]
        self.assertEqual(outcome.professional["prior"]["cumulativeDepreciation"], "16389.13")
        self.assertEqual(outcome.cumulative_text, "16954.27")

    def test_opening_cumulative_above_base_blocks(self):
        assembled, _m, root = _run_book_opening("2026-12", "114000.01")
        self.keep(root)
        self.assert_blocked(assembled, depreciation.E_ASSET_STATE_INVALID)

    def test_zero_month_opening_with_cumulative_blocks(self):
        assembled, _m, root = _run_book_opening(
            "2026-01", "10.00", opening_period="2025-12"
        )
        self.keep(root)
        self.assert_blocked(assembled, depreciation.E_ASSET_STATE_INVALID)

    def test_abnormal_final_tail_warns(self):
        assembled, _m, root = _run_book_opening(
            "2026-03",
            "1000.00",
            ledger=A.ledger_obj(usefulLifeMonths=2),
            opening_period="2026-02",
        )
        self.keep(root)
        result = assembled.result
        self.assertEqual(result.execution_record.status, "success")
        outcome = assembled.holder["outcome"]
        self.assertTrue(outcome.is_final)
        self.assertEqual(outcome.amount_text, "113000.00")
        self.assertEqual(outcome.cumulative_text, "114000.00")
        codes = [issue["code"] for issue in outcome.professional["issues"]]
        self.assertIn(depreciation.E_ASSET_TAIL_TOPUP_REVIEW, codes)
        self.assertIn(depreciation.E_ASSET_PRIOR_SCHEDULE_DIFF, codes)
        self.assertEqual(
            len(assembled.result.candidate_vouchers), 1
        )

    def test_wrong_prior_remaining_blocks(self):
        def mutate(content):
            content["remainingMonths"] = 0

        assembled, _m, root = _run_custom_opening("2026-12", mutate)
        self.keep(root)
        self.assert_blocked(assembled, "EFS_ASSET_PRIOR_MISMATCH")

    def test_wrong_prior_depreciable_base_blocks(self):
        def mutate(content):
            content["depreciableBase"] = "114001.00"

        assembled, _m, root = _run_custom_opening("2026-12", mutate)
        self.keep(root)
        self.assert_blocked(assembled, "EFS_ASSET_PRIOR_MISMATCH")


class DepreciationCoreTest(unittest.TestCase):
    """The stateless single-asset core is the shared calculation contract."""

    def test_core_book_opening_keeps_book_amount(self):
        result = _core(
            asset_id="000020",
            original_cost="21415.93",
            residual_value="1070.80",
            useful_life_months=36,
            in_service_period="2024-06",
            opening_months_depreciated=29,
            opening_cumulative_depreciation="16389.13",
        )
        self.assertEqual(result.status, "accrued")
        self.assertEqual(result.depreciable_base, decimal.Decimal("20345.13"))
        self.assertEqual(result.monthly_depreciation, decimal.Decimal("565.14"))
        self.assertEqual(result.period_depreciation, decimal.Decimal("565.14"))
        self.assertEqual(result.opening_cumulative, decimal.Decimal("16389.13"))
        self.assertEqual(result.closing_cumulative, decimal.Decimal("16954.27"))
        self.assertEqual(result.net_book_value, decimal.Decimal("4461.66"))
        self.assertEqual(
            result.theoretical_opening_cumulative, decimal.Decimal("16389.06")
        )
        self.assertEqual(result.prior_schedule_delta, decimal.Decimal("0.07"))
        self.assertEqual(result.start_month, "2024-07")
        self.assertEqual(result.last_depreciation_month, "2027-06")
        self.assertEqual(
            [item["code"] for item in result.diagnostics],
            [depreciation.E_ASSET_PRIOR_SCHEDULE_DIFF],
        )
        payload = result.to_dict(2)
        self.assertEqual(payload["priorScheduleDelta"], "0.07")
        self.assertEqual(payload["periodDepreciation"], "565.14")
        self.assertEqual(payload["netBookValue"], "4461.66")

    def test_core_exact_opening_has_no_diagnostics(self):
        result = _core()
        self.assertEqual(result.prior_schedule_delta, decimal.Decimal("0"))
        self.assertEqual(result.diagnostics, ())
        self.assertEqual(result.status, "accrued")

    def test_core_rejects_opening_above_base(self):
        with self.assertRaises(EfsError) as caught:
            _core(opening_cumulative_depreciation="114000.01")
        self.assertEqual(caught.exception.code, depreciation.E_ASSET_STATE_INVALID)

    def test_core_rejects_zero_month_opening_with_cumulative(self):
        with self.assertRaises(EfsError) as caught:
            _core(
                period_id="2026-01",
                in_service_period="2026-01",
                opening_months_depreciated=0,
                opening_cumulative_depreciation="10.00",
            )
        self.assertEqual(caught.exception.code, depreciation.E_ASSET_STATE_INVALID)

    def test_core_rejects_life_end_not_fully_depreciated(self):
        with self.assertRaises(EfsError) as caught:
            _core(
                useful_life_months=2,
                period_id="2026-04",
                opening_months_depreciated=2,
                opening_cumulative_depreciation="100000.00",
            )
        self.assertEqual(caught.exception.code, depreciation.E_ASSET_STATE_INVALID)

    def test_core_rejects_premature_full_depreciation(self):
        with self.assertRaises(EfsError) as caught:
            _core(
                useful_life_months=4,
                period_id="2026-03",
                opening_months_depreciated=1,
                opening_cumulative_depreciation="85500.00",
            )
        self.assertEqual(caught.exception.code, depreciation.E_ASSET_TERM_INVALID)

    def test_core_no_depreciation_after_disposal(self):
        result = _core(
            period_id="2026-06",
            disposal_period="2026-05",
            opening_months_depreciated=4,
            opening_cumulative_depreciation="7600.00",
        )
        self.assertEqual(result.status, "no-depreciation")
        self.assertEqual(result.period_depreciation, decimal.Decimal("0.00"))
        self.assertEqual(result.closing_cumulative, decimal.Decimal("7600.00"))

    def test_core_final_tail_anomaly_warns(self):
        result = _core(
            useful_life_months=2,
            period_id="2026-03",
            opening_months_depreciated=1,
            opening_cumulative_depreciation="1000.00",
        )
        self.assertTrue(result.is_final_month)
        self.assertEqual(result.period_depreciation, decimal.Decimal("113000.00"))
        self.assertEqual(result.closing_cumulative, decimal.Decimal("114000.00"))
        codes = [item["code"] for item in result.diagnostics]
        self.assertIn(depreciation.E_ASSET_TAIL_TOPUP_REVIEW, codes)


class MissingMaterialTest(unittest.TestCase):
    def test_missing_policy_file_is_an_entry_error(self):
        root = tempfile.mkdtemp(prefix="efs02-calc-")
        self.addCleanup(shutil.rmtree, root, True)
        materials = A.build_materials("2026-12")
        directory = os.path.join(root, "materials")
        A.write_materials(directory, materials)
        os.remove(os.path.join(directory, "depreciation-policy.json"))
        with self.assertRaises(EfsError) as caught:
            entry._prepare(
                directory, os.path.join(root, "store"), None, None, EXEC, A.start_of("2026-12")
            )
        self.assertEqual(caught.exception.code, E.E_FILE_MISSING)


if __name__ == "__main__":
    unittest.main()

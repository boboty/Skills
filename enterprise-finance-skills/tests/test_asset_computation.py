"""EFS-02 fixed-asset depreciation: straight line, schedule and boundaries.

Every material here is invented and written to a temporary directory. The
checks drive the packaged entry through the shared month-end assembly, so they
cover the same path a real invocation uses (parse -> validate -> compute).
"""

import os
import shutil
import tempfile
import unittest

from tests import asset_support as A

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

    def test_wrong_prior_cumulative_blocks(self):
        def mutate(content):
            content["cumulativeDepreciation"] = "19001.00"

        assembled, _m, root = _run_custom_opening("2026-12", mutate)
        self.keep(root)
        self.assert_blocked(assembled, "EFS_ASSET_PRIOR_MISMATCH")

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

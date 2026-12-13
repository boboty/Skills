"""EFS-03 generic amortization: straight line, schedule and boundaries.

Every material here is invented and written to a temporary directory. The
checks drive the packaged entry through the shared month-end assembly, so they
cover the same path a real invocation uses (parse -> validate -> compute).
"""

import inspect
import os
import shutil
import tempfile
import unittest

from tests import test_amortization_support as A

import amortization
import amortization_cli as entry
import month_end_snapshot as snap
from efs_core import errors as E
from efs_core.errors import EfsError

EXEC = "44444444-4444-4444-8444-444444444444"


def _run(period_id="2026-12", ledger=None, policy=None, opening_period=None):
    root = tempfile.mkdtemp(prefix="efs03-calc-")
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
    root = tempfile.mkdtemp(prefix="efs03-calc-")
    store_dir = os.path.join(root, "store")
    materials = A.build_materials(
        period_id, ledger=ledger, policy=policy, opening_period=opening_period
    )
    directory = os.path.join(root, "materials")
    A.write_materials(directory, materials)
    opening_period = opening_period or snap.previous_period(period_id)
    snapshot, confirmation = A.custom_opening(
        materials["amortization-ledger.json"],
        materials["amortization-policy.json"],
        opening_period,
        mutate,
    )
    A.seed_raw_opening(
        store_dir, materials["amortization-ledger.json"], snapshot, confirmation
    )
    assembled, _store, _ledger, _policy, _identity = A.run_month(
        directory, store_dir, os.path.join(root, "out"), EXEC, A.start_of(period_id)
    )
    return assembled, materials, root


class AmortizationComputationTest(unittest.TestCase):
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

    def test_module_does_not_import_depreciation(self):
        self.assertNotIn("import depreciation", inspect.getsource(amortization))
        self.assertNotIn("import depreciation", inspect.getsource(entry))
        self.assertNotIn(
            "from depreciation",
            inspect.getsource(amortization),
        )

    def test_straight_line_current_month(self):
        assembled, _materials, _store, root = _run()
        self.keep(root)
        outcome = assembled.holder["outcome"]
        self.assertEqual(outcome.status, "amortized")
        self.assertEqual(outcome.amount_text, "1000.00")
        self.assertEqual(outcome.cumulative_text, "11000.00")
        self.assertEqual(outcome.months_amortized, 11)
        self.assertEqual(outcome.remaining_months, 25)
        self.assertEqual(outcome.net_carrying_text, "25000.00")
        self.assertFalse(outcome.is_final)
        self.assertEqual(
            outcome.schedule,
            {
                "startMonth": "2026-02",
                "lastAmortizationMonth": "2029-01",
                "isFinalMonth": False,
            },
        )
        result = assembled.result
        self.assertEqual(result.execution_record.status, "success")
        self.assertEqual(result.execution_record.decision, "new")
        self.assertEqual(len(result.candidate_vouchers), 1)
        voucher = result.candidate_vouchers[0]
        sides = {(item.account_code, item.side) for item in voucher.entries}
        self.assertEqual(sides, {("6601", "debit"), ("1702", "credit")})
        self.assertEqual({item.amount for item in voucher.entries}, {"1000.00"})
        roles = {item["role"] for item in result.execution_record.evidence}
        self.assertEqual(
            roles, {"chart", "company", "period", "policy", "review", "source", "opening"}
        )

    def test_start_rule_in_service_month(self):
        assembled, _m, _s, root = _run(
            "2026-01",
            ledger=A.ledger_obj(),
            policy=A.policy_obj(startRule="IN_SERVICE_MONTH"),
            opening_period="2025-12",
        )
        self.keep(root)
        outcome = assembled.holder["outcome"]
        self.assertEqual(outcome.schedule["startMonth"], "2026-01")
        self.assertEqual(outcome.schedule["lastAmortizationMonth"], "2028-12")
        self.assertEqual(outcome.amount_text, "1000.00")
        self.assertEqual(outcome.cumulative_text, "1000.00")

    def test_tail_month_tops_up_exactly(self):
        ledger = A.ledger_obj(
            originalAmount="1000.00", residualValue="100.00", termMonths=7
        )
        assembled, _materials, _store, root = _run("2026-08", ledger=ledger)
        self.keep(root)
        outcome = assembled.holder["outcome"]
        self.assertTrue(outcome.is_final)
        self.assertEqual(outcome.amount_text, "128.58")
        self.assertEqual(outcome.professional["computation"]["tailTopUp"], "0.01")
        self.assertEqual(outcome.cumulative_text, "900.00")
        self.assertEqual(outcome.net_carrying_text, "100.00")
        self.assertEqual(outcome.remaining_months, 0)
        # Scheduled monthly amount is 900/7 = 128.57 after HALF_UP quantization.
        self.assertEqual(
            outcome.professional["computation"]["monthlyAmortization"], "128.57"
        )

    def test_final_month_is_the_last_term_month(self):
        assembled, _m, _s, root = _run("2029-01")
        self.keep(root)
        outcome = assembled.holder["outcome"]
        self.assertTrue(outcome.is_final)
        self.assertEqual(outcome.amount_text, "1000.00")
        self.assertEqual(outcome.cumulative_text, "36000.00")
        self.assertEqual(outcome.net_carrying_text, "0.00")
        self.assertEqual(outcome.remaining_months, 0)
        self.assertEqual(
            outcome.schedule["lastAmortizationMonth"], "2029-01"
        )

    def test_maturity_stops_after_last_month(self):
        assembled, _materials, _store, root = _run(
            "2029-02", opening_period="2029-01"
        )
        self.keep(root)
        outcome = assembled.holder["outcome"]
        self.assertEqual(outcome.status, "no-amortization")
        self.assertEqual(outcome.amount_text, "0.00")
        self.assertEqual(outcome.months_amortized, 36)
        self.assertEqual(outcome.remaining_months, 0)
        self.assertEqual(assembled.result.candidate_vouchers, ())

    def test_before_start_month_does_not_amortize(self):
        assembled, _m, _s, root = _run(
            "2026-01",
            ledger=A.ledger_obj(inServiceDate="2026-03-15"),
            opening_period="2025-12",
        )
        self.keep(root)
        outcome = assembled.holder["outcome"]
        self.assertEqual(outcome.status, "no-amortization")
        self.assertEqual(outcome.amount_text, "0.00")
        self.assertEqual(outcome.months_amortized, 0)
        self.assertEqual(assembled.result.candidate_vouchers, ())

    def test_mid_term_onboarding_continues(self):
        assembled, _materials, _store, root = _run(
            "2026-09",
            ledger=A.ledger_obj(inServiceDate="2025-10-15"),
            opening_period="2026-08",
        )
        self.keep(root)
        outcome = assembled.holder["outcome"]
        self.assertEqual(outcome.schedule["startMonth"], "2025-11")
        self.assertEqual(outcome.professional["prior"]["monthsAmortized"], 10)
        self.assertEqual(outcome.amount_text, "1000.00")
        self.assertEqual(outcome.cumulative_text, "11000.00")

    def test_maturity_before_end_rule(self):
        ledger = A.ledger_obj(
            originalAmount="12000.00",
            termMonths=12,
            maturityDate="2027-02-01",
        )
        assembled, _m, _s, root = _run(
            "2027-01",
            ledger=ledger,
            policy=A.policy_obj(endRule="MONTH_BEFORE_MATURITY"),
        )
        self.keep(root)
        outcome = assembled.holder["outcome"]
        self.assertEqual(outcome.schedule["lastAmortizationMonth"], "2027-01")
        self.assertTrue(outcome.is_final)
        self.assertEqual(outcome.amount_text, "1000.00")
        self.assertEqual(outcome.cumulative_text, "12000.00")

    def test_missing_usage_mapping_blocks(self):
        assembled, _materials, _store, root = _run(
            policy=A.policy_obj(
                usageAccounts=[
                    {
                        "usage": "admin",
                        "expenseAccountCode": "6601",
                        "accumulatedAmortizationCode": "1702",
                    }
                ]
            )
        )
        self.keep(root)
        self.assert_blocked(assembled, "EFS_AMORTIZATION_MAPPING_MISSING")

    def test_residual_leaves_no_base_blocks(self):
        assembled, _m, _s, root = _run(
            ledger=A.ledger_obj(originalAmount="1000.00", residualValue="1000.00")
        )
        self.keep(root)
        self.assert_blocked(assembled, "EFS_AMORTIZATION_TERM_INVALID")

    def test_early_termination_blocks(self):
        assembled, _m, _s, root = _run(
            ledger=A.ledger_obj(earlyTerminationDate="2026-10-01")
        )
        self.keep(root)
        self.assert_blocked(assembled, "EFS_AMORTIZATION_TERMINATION_UNSUPPORTED")

    def test_referenced_policy_version_mismatch_blocks(self):
        assembled, _m, _s, root = _run(
            ledger=A.ledger_obj(amortizationPolicyRevision=2)
        )
        self.keep(root)
        self.assert_blocked(assembled, "EFS_AMORTIZATION_POLICY_MISSING")

    def test_policy_currency_mismatch_blocks(self):
        assembled, _m, _s, root = _run(policy=A.policy_obj(currency="USD"))
        self.keep(root)
        self.assert_blocked(assembled, "EFS_AMORTIZATION_POLICY_MISSING")

    def test_unsupported_end_rule_without_maturity_blocks(self):
        ledger = amortization.AmortizationLedger.from_mapping(A.ledger_obj())
        policy = amortization.AmortizationPolicy.from_mapping(
            A.policy_obj(endRule="MONTH_BEFORE_MATURITY")
        )
        with self.assertRaises(EfsError) as caught:
            amortization._schedule(ledger, policy)
        self.assertEqual(caught.exception.code, amortization.E_AMORT_TERM_INVALID)

    def test_maturity_inconsistent_with_term_blocks(self):
        ledger = amortization.AmortizationLedger.from_mapping(
            A.ledger_obj(maturityDate="2028-01-01")
        )
        policy = amortization.AmortizationPolicy.from_mapping(A.policy_obj())
        with self.assertRaises(EfsError) as caught:
            amortization._schedule(ledger, policy)
        self.assertEqual(caught.exception.code, amortization.E_AMORT_TERM_INVALID)

    def test_unsupported_policy_method_is_an_entry_error(self):
        with self.assertRaises(EfsError) as caught:
            amortization.AmortizationPolicy.from_mapping(
                A.policy_obj(amortizationMethod="DOUBLE_DECLINING")
            )
        self.assertEqual(caught.exception.code, E.E_VALUE_ENUM)

    def test_unsupported_category_is_an_entry_error(self):
        with self.assertRaises(EfsError) as caught:
            amortization.AmortizationLedger.from_mapping(
                A.ledger_obj(category="INVENTORY")
            )
        self.assertEqual(caught.exception.code, E.E_VALUE_ENUM)

    def test_wrong_prior_object_blocks(self):
        def mutate(content):
            content["objectId"] = "intangible-002"

        assembled, _m, root = _run_custom_opening("2026-12", mutate)
        self.keep(root)
        self.assert_blocked(assembled, "EFS_AMORTIZATION_PRIOR_MISMATCH")

    def test_wrong_prior_cost_blocks(self):
        def mutate(content):
            content["originalAmount"] = "36001.00"

        assembled, _m, root = _run_custom_opening("2026-12", mutate)
        self.keep(root)
        self.assert_blocked(assembled, "EFS_AMORTIZATION_PRIOR_MISMATCH")

    def test_wrong_prior_term_blocks(self):
        def mutate(content):
            content["termMonths"] = 35

        assembled, _m, root = _run_custom_opening("2026-12", mutate)
        self.keep(root)
        self.assert_blocked(assembled, "EFS_AMORTIZATION_PRIOR_MISMATCH")

    def test_wrong_prior_cumulative_blocks(self):
        def mutate(content):
            content["cumulativeAmortization"] = "10001.00"

        assembled, _m, root = _run_custom_opening("2026-12", mutate)
        self.keep(root)
        self.assert_blocked(assembled, "EFS_AMORTIZATION_PRIOR_MISMATCH")

    def test_wrong_prior_remaining_blocks(self):
        def mutate(content):
            content["remainingMonths"] = 0

        assembled, _m, root = _run_custom_opening("2026-12", mutate)
        self.keep(root)
        self.assert_blocked(assembled, "EFS_AMORTIZATION_PRIOR_MISMATCH")

    def test_wrong_prior_base_blocks(self):
        def mutate(content):
            content["amortizableBase"] = "36001.00"

        assembled, _m, root = _run_custom_opening("2026-12", mutate)
        self.keep(root)
        self.assert_blocked(assembled, "EFS_AMORTIZATION_PRIOR_MISMATCH")

    def test_category_change_blocks(self):
        def mutate(content):
            content["category"] = "LONG_TERM_DEFERRED_EXPENSE"

        assembled, _m, root = _run_custom_opening("2026-12", mutate)
        self.keep(root)
        self.assert_blocked(assembled, "EFS_AMORTIZATION_CHANGE_UNSUPPORTED")


class MissingMaterialTest(unittest.TestCase):
    def test_missing_policy_file_is_an_entry_error(self):
        root = tempfile.mkdtemp(prefix="efs03-calc-")
        self.addCleanup(shutil.rmtree, root, True)
        materials = A.build_materials("2026-12")
        directory = os.path.join(root, "materials")
        A.write_materials(directory, materials)
        os.remove(os.path.join(directory, "amortization-policy.json"))
        with self.assertRaises(EfsError) as caught:
            entry._prepare(
                directory,
                os.path.join(root, "store"),
                None,
                None,
                EXEC,
                A.start_of("2026-12"),
            )
        self.assertEqual(caught.exception.code, E.E_FILE_MISSING)


if __name__ == "__main__":
    unittest.main()

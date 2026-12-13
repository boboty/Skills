"""EFS-05 periodic expense accrual: computation, policy and evidence tests.

All materials are fictional. The tests drive the independent module entry and
the shared month-end assembly; they never touch a real ledger or user directory.
"""

import contextlib
import copy
import io
import os
import shutil
import tempfile
import unittest
from argparse import Namespace

from tests import test_periodic_accrual_support as P

import month_end_snapshot as snap
import periodic_accrual as entry
import periodic_accrual_engine as engine

from efs_core import errors as E
from efs_core.canonical import sha256_hex
from efs_core.errors import EfsError


def _case(root, period_id, item=None, policy=None, opening_period=None, status="unposted"):
    materials = P.build_materials(
        period_id,
        item=item,
        policy=policy,
        opening_period=opening_period,
        status=status,
    )
    directory = os.path.join(root, "materials-" + period_id)
    P.write_materials(directory, materials)
    return materials, directory


def _run(directory, store_dir, root, period_id, execution_id):
    return P.run_month(
        directory,
        store_dir,
        os.path.join(root, "out-" + execution_id),
        execution_id,
        P.start_of(period_id),
    )


def _publish(assembled, store):
    if assembled.result.candidate_vouchers:
        confirmation, evidence = P.posted_confirmation(assembled, assembled.snapshot_draft)
        return store.publish(
            assembled.snapshot_draft,
            confirmation,
            result=assembled.result,
            review=assembled.bundle.review,
            confirmation_evidence=evidence,
        )
    confirmation = P.not_required_confirmation(assembled, assembled.snapshot_draft)
    return store.publish(
        assembled.snapshot_draft,
        confirmation,
        result=assembled.result,
        review=assembled.bundle.review,
    )


class BaseCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="efs05-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def _new(self, period_id, **kwargs):
        materials, directory = _case(self.root, period_id, **kwargs)
        store_dir = os.path.join(self.root, "store")
        if not os.path.isdir(store_dir):
            P.seed_opening(store_dir, materials, kwargs.get("opening_period"))
        return materials, directory, store_dir


class ComputationTest(BaseCase):
    def test_first_month_monthly_accrual(self):
        materials, directory, store_dir = self._new("2026-01")
        assembled, _store, _item, _policy, _identity = _run(
            directory, store_dir, self.root, "2026-01", P.EXEC_2026_01
        )
        record = assembled.result.execution_record
        self.assertEqual(record.decision, "new")
        self.assertEqual(record.status, "success")
        outcome = assembled.holder["outcome"]
        self.assertEqual(outcome.status, engine.STATUS_ACCRUED)
        self.assertEqual(outcome.amount_text, "1200.00")
        self.assertEqual(outcome.per_occurrence_text, "1200.00")
        self.assertEqual(outcome.cumulative_text, "1200.00")
        self.assertEqual(outcome.occurrences_done, 1)
        self.assertEqual(outcome.remaining_occurrences, 11)
        self.assertEqual(len(assembled.result.candidate_vouchers), 1)
        voucher = assembled.result.candidate_vouchers[0]
        self.assertEqual(voucher.to_dict()["status"], "candidate")
        self.assertEqual(voucher.slot, "accrual")
        self.assertEqual(
            [(entry_obj.account_code, entry_obj.side, entry_obj.amount) for entry_obj in voucher.entries],
            [("6602", "debit", "1200.00"), ("2241", "credit", "1200.00")],
        )
        detail = assembled.result.details[0]
        self.assertEqual(detail.raw_amount, "1200.00")
        self.assertEqual(detail.amount, "1200.00")
        self.assertEqual(detail.rounding_delta, "0")
        self.assertEqual(detail.slot, "accrual")
        self.assertIsNotNone(assembled.snapshot_draft)
        self.assertEqual(assembled.snapshot_draft["content"]["occurrencesDone"], 1)
        self.assertEqual(assembled.snapshot_draft["content"]["cumulativeAccrued"], "1200.00")

    def test_quarterly_schedule_accrues_only_on_occurrence_months(self):
        item = P.item_obj(
            frequency="QUARTERLY", amountPerOccurrence="500.00", startPeriod="2026-01"
        )
        materials, directory, store_dir = self._new("2026-01", item=item)
        first, store, _item, _policy, _identity = _run(
            directory, store_dir, self.root, "2026-01", P.EXEC_2026_01
        )
        self.assertEqual(first.holder["outcome"].status, engine.STATUS_ACCRUED)
        self.assertEqual(first.holder["outcome"].cumulative_text, "500.00")
        self.assertEqual(first.holder["outcome"].total_occurrences, 4)
        _publish(first, store)

        materials2, directory2 = _case(self.root, "2026-02", item=item, opening_period="2026-01")
        second, store2, *_ = _run(
            directory2, store_dir, self.root, "2026-02", P.EXEC_2026_02
        )
        outcome = second.holder["outcome"]
        self.assertEqual(outcome.status, engine.STATUS_NOT_SCHEDULED)
        self.assertEqual(outcome.amount_text, "0.00")
        self.assertEqual(outcome.cumulative_text, "500.00")
        self.assertEqual(outcome.occurrences_done, 1)
        self.assertEqual(outcome.remaining_occurrences, 3)
        self.assertEqual(second.result.candidate_vouchers, ())
        self.assertEqual(second.result.details[0].slot, None)
        self.assertIsNotNone(second.snapshot_draft)

    def test_expired_item_stops_accruing(self):
        item = P.item_obj(endPeriod="2026-02")
        materials, directory, store_dir = self._new("2026-01", item=item)
        first, store, *_ = _run(directory, store_dir, self.root, "2026-01", P.EXEC_2026_01)
        _publish(first, store)

        _m2, dir2 = _case(self.root, "2026-02", item=item, opening_period="2026-01")
        second, store2, *_ = _run(dir2, store_dir, self.root, "2026-02", P.EXEC_2026_02)
        self.assertEqual(second.holder["outcome"].status, engine.STATUS_ACCRUED)
        self.assertEqual(second.holder["outcome"].cumulative_text, "2400.00")
        _publish(second, store2)

        _m3, dir3 = _case(self.root, "2026-03", item=item, opening_period="2026-02")
        third, store3, *_ = _run(dir3, store_dir, self.root, "2026-03", P.EXEC_2026_03)
        outcome = third.holder["outcome"]
        self.assertEqual(outcome.status, engine.STATUS_EXPIRED)
        self.assertEqual(outcome.amount_text, "0.00")
        self.assertEqual(outcome.cumulative_text, "2400.00")
        self.assertEqual(outcome.occurrences_done, 2)
        self.assertEqual(outcome.remaining_occurrences, 0)
        self.assertEqual(third.result.candidate_vouchers, ())
        self.assertEqual(third.snapshot_draft["content"]["status"], engine.STATUS_EXPIRED)
        self.assertEqual(
            third.snapshot_draft["content"]["lastOccurrencePeriod"], "2026-02"
        )
        self.assertIsNone(third.snapshot_draft["content"]["nextOccurrencePeriod"])

    def test_not_started_month_has_no_accrual(self):
        item = P.item_obj(startPeriod="2026-03", endPeriod="2026-12")
        materials, directory, store_dir = self._new(
            "2026-01", item=item, opening_period="2025-12"
        )
        assembled, _store, *_ = _run(directory, store_dir, self.root, "2026-01", P.EXEC_2026_01)
        outcome = assembled.holder["outcome"]
        self.assertEqual(outcome.status, engine.STATUS_NOT_STARTED)
        self.assertEqual(outcome.amount_text, "0.00")
        self.assertEqual(outcome.occurrences_done, 0)
        self.assertEqual(assembled.result.candidate_vouchers, ())

    def test_rounding_is_visible_and_exact(self):
        item = P.item_obj(amountPerOccurrence="100.005")
        materials, directory, store_dir = self._new("2026-01", item=item)
        assembled, _store, *_ = _run(directory, store_dir, self.root, "2026-01", P.EXEC_2026_01)
        detail = assembled.result.details[0]
        self.assertEqual(detail.raw_amount, "100.005")
        self.assertEqual(detail.amount, "100.01")
        self.assertEqual(detail.rounding_delta, "0.005")
        self.assertEqual(assembled.holder["outcome"].cumulative_text, "100.01")

    def test_zero_scale_accrual(self):
        materials, directory, store_dir = self._new("2026-01")
        policy = materials["accounting-policy.json"]
        policy["scale"] = 0
        P.write_materials(directory, materials)
        # Rebuild the opening baseline at the new scale so continuity matches.
        from efs_core.contexts import AccountingPolicy

        accounting = AccountingPolicy.from_mapping(policy)
        item = engine.PeriodicItem.from_mapping(materials["periodic-accrual-item.json"])
        content = engine.opening_content(item, accounting, "2025-12")
        snapshot = engine.build_opening_snapshot(
            {
                "companyId": P.COMPANY_ID,
                "ledgerId": P.LEDGER_ID,
                "currency": P.CURRENCY,
                "module": P.MODULE,
                "objectId": P.ITEM_ID,
            },
            "2025-12",
            content,
        )
        confirmation = {
            "schemaVersion": snap.CONFIRMATION_VERSION,
            "id": "opening-zero-scale",
            "kind": snap.CONFIRM_OPENING,
            "companyId": P.COMPANY_ID,
            "ledgerId": P.LEDGER_ID,
            "currency": P.CURRENCY,
            "module": P.MODULE,
            "objectId": P.ITEM_ID,
            "periodId": "2025-12",
            "contentSha256": sha256_hex(content),
            "confirmedAt": "2025-12-31T23:59:59Z",
        }
        shutil.rmtree(store_dir)
        P.make_store(store_dir, materials["periodic-accrual-item.json"]).seed_opening(
            snapshot, confirmation
        )
        assembled, _store, *_ = _run(directory, store_dir, self.root, "2026-01", P.EXEC_2026_01)
        self.assertEqual(assembled.holder["outcome"].amount_text, "1200")
        self.assertEqual(assembled.result.details[0].amount, "1200")


class PolicyEnforcementTest(BaseCase):
    def _blocked(self, item=None, policy=None, period_id="2026-01"):
        materials, directory, store_dir = self._new(period_id, item=item, policy=policy)
        assembled, *_ = _run(directory, store_dir, self.root, period_id, P.EXEC_2026_01)
        record = assembled.result.execution_record
        self.assertEqual(record.status, "blocked")
        self.assertEqual(assembled.result.candidate_vouchers, ())
        self.assertIsNone(assembled.snapshot_draft)
        return assembled

    def test_payment_item_is_not_an_accrual(self):
        assembled = self._blocked(item=P.item_obj(nature="PAYMENT"))
        self.assertIn(
            engine.E_PERIODIC_NATURE_UNSUPPORTED, [issue.code for issue in assembled.result.issues]
        )

    def test_amortization_item_is_not_an_accrual(self):
        assembled = self._blocked(item=P.item_obj(nature="AMORTIZATION"))
        self.assertIn(
            engine.E_PERIODIC_NATURE_UNSUPPORTED, [issue.code for issue in assembled.result.issues]
        )

    def test_automatic_reversal_policy_is_unsupported(self):
        assembled = self._blocked(item=P.item_obj(reversalPolicy="AUTO_NEXT_PERIOD"))
        self.assertIn(
            engine.E_PERIODIC_REVERSAL_UNSUPPORTED,
            [issue.code for issue in assembled.result.issues],
        )

    def test_manual_reversal_policy_is_accepted(self):
        materials, directory, store_dir = self._new(
            "2026-01", item=P.item_obj(reversalPolicy="MANUAL_ONLY")
        )
        assembled, *_ = _run(directory, store_dir, self.root, "2026-01", P.EXEC_2026_01)
        self.assertEqual(assembled.result.execution_record.status, "success")
        outcome = assembled.holder["outcome"]
        self.assertFalse(outcome.professional["computation"]["reversalApplied"])
        self.assertEqual(outcome.professional["computation"]["reversalPolicy"], "MANUAL_ONLY")

    def test_wrong_policy_version_is_missing(self):
        assembled = self._blocked(item=P.item_obj(policyRevision=2))
        self.assertIn(
            engine.E_PERIODIC_POLICY_MISSING, [issue.code for issue in assembled.result.issues]
        )

    def test_policy_must_not_advertise_automatic_reversal(self):
        with self.assertRaises(EfsError) as caught:
            engine.PeriodicPolicy.from_mapping(
                P.policy_obj(supportedReversalPolicies=["NONE", "AUTO_NEXT_PERIOD"])
            )
        self.assertEqual(caught.exception.code, engine.E_PERIODIC_POLICY_INVALID)

    def test_policy_must_not_advertise_payment(self):
        with self.assertRaises(EfsError) as caught:
            engine.PeriodicPolicy.from_mapping(
                P.policy_obj(supportedNatures=["ACCRUAL", "PAYMENT"])
            )
        self.assertEqual(caught.exception.code, engine.E_PERIODIC_POLICY_INVALID)

    def test_frequency_must_be_supported_by_policy(self):
        assembled = self._blocked(
            item=P.item_obj(frequency="QUARTERLY"),
            policy=P.policy_obj(supportedFrequencies=["MONTHLY"]),
        )
        self.assertIn(
            engine.E_PERIODIC_FREQUENCY_UNSUPPORTED,
            [issue.code for issue in assembled.result.issues],
        )

    def test_expense_and_accrual_accounts_must_differ(self):
        assembled = self._blocked(item=P.item_obj(accrualAccountCode="6602"))
        self.assertIn(
            engine.E_PERIODIC_ACCOUNT_INVALID, [issue.code for issue in assembled.result.issues]
        )

    def test_unpostable_account_blocks(self):
        materials, directory, store_dir = self._new("2026-01")
        for account in materials["chart-of-accounts.json"]["accounts"]:
            if account["code"] == "6602":
                account["postable"] = False
        P.write_materials(directory, materials)
        assembled, *_ = _run(directory, store_dir, self.root, "2026-01", P.EXEC_2026_01)
        self.assertEqual(assembled.result.execution_record.status, "blocked")
        self.assertIn(E.E_ACCOUNT_NOT_POSTABLE, [issue.code for issue in assembled.result.issues])

    def test_amount_that_quantizes_to_zero_blocks(self):
        assembled = self._blocked(item=P.item_obj(amountPerOccurrence="0.001"))
        self.assertIn(
            engine.E_PERIODIC_AMOUNT_INVALID, [issue.code for issue in assembled.result.issues]
        )

    def test_non_positive_amount_is_rejected_at_parse(self):
        with self.assertRaises(EfsError) as caught:
            engine.PeriodicItem.from_mapping(P.item_obj(amountPerOccurrence="0"))
        self.assertEqual(caught.exception.code, engine.E_PERIODIC_AMOUNT_INVALID)

    def test_end_before_start_is_rejected_at_parse(self):
        with self.assertRaises(EfsError) as caught:
            engine.PeriodicItem.from_mapping(
                P.item_obj(startPeriod="2026-06", endPeriod="2026-01")
            )
        self.assertEqual(caught.exception.code, engine.E_PERIODIC_TERM_INVALID)

    def test_closed_period_cannot_accrue(self):
        materials, directory, store_dir = self._new("2026-01")
        materials["accounting-period.json"]["status"] = "closed"
        P.write_materials(directory, materials)
        assembled, *_ = _run(directory, store_dir, self.root, "2026-01", P.EXEC_2026_01)
        self.assertEqual(assembled.result.execution_record.status, "blocked")
        self.assertIn(E.E_PERIOD_CLOSED, [issue.code for issue in assembled.result.issues])


class ContinuityEvidenceTest(BaseCase):
    def test_missing_opening_baseline_blocks(self):
        materials = P.build_materials("2026-01")
        directory = os.path.join(self.root, "materials")
        P.write_materials(directory, materials)
        store_dir = os.path.join(self.root, "empty-store")
        os.makedirs(store_dir)
        with self.assertRaises(EfsError) as caught:
            entry._prepare(directory, store_dir, None, None, P.EXEC_2026_01, P.start_of("2026-01"))
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_MISSING)

    def test_tampered_opening_cumulative_blocks(self):
        materials, directory, store_dir = self._new("2026-01")
        snapshot, confirmation = P.opening_objects(
            materials["periodic-accrual-item.json"], "2025-12"
        )
        snapshot["content"]["cumulativeAccrued"] = "99.00"
        confirmation["contentSha256"] = sha256_hex(snapshot["content"])
        shutil.rmtree(store_dir)
        P.make_store(store_dir, materials["periodic-accrual-item.json"]).seed_opening(
            snapshot, confirmation
        )
        assembled, *_ = _run(directory, store_dir, self.root, "2026-01", P.EXEC_2026_01)
        self.assertEqual(assembled.result.execution_record.status, "blocked")
        self.assertIn(
            engine.E_PERIODIC_PRIOR_MISMATCH,
            [issue.code for issue in assembled.result.issues],
        )

    def test_declared_history_without_entry_is_rejected(self):
        materials, directory, store_dir = self._new("2026-01")
        declared = [{"executionId": P.EXEC_RERUN, "sha256": "a" * 64}]
        materials["review.json"]["historyExecutions"] = declared
        materials["review.json"]["currentExecutionId"] = P.EXEC_RERUN
        basis = materials["review-evidence.json"]["basis-2026-01"]
        basis["historyExecutions"] = declared
        materials["review.json"]["basisRef"]["sha256"] = sha256_hex(basis)
        P.write_materials(directory, materials)
        assembled, *_ = _run(directory, store_dir, self.root, "2026-01", P.EXEC_2026_01)
        record = assembled.result.execution_record
        self.assertEqual(record.decision, "rejected")
        self.assertEqual(record.status, "blocked")
        self.assertEqual(assembled.result.candidate_vouchers, ())

    def test_same_month_rerun_is_duplicate_without_new_candidates(self):
        materials, directory, store_dir = self._new("2026-01")
        first, store, *_ = _run(directory, store_dir, self.root, "2026-01", P.EXEC_2026_01)
        before = first.result.to_dict()
        opening = store.read_effective("2025-12")
        source = P.module_source(
            materials["periodic-accrual-item.json"],
            materials["periodic-accrual-policy.json"],
            "2026-01",
        )
        rerun = P.rerun_materials(
            materials, first.result, source, prior_raw=opening.raw, status="unposted"
        )
        rerun_dir = os.path.join(self.root, "rerun")
        P.write_materials(rerun_dir, rerun)
        second, *_ = _run(rerun_dir, store_dir, self.root, "2026-01", P.EXEC_RERUN)
        record = second.result.execution_record
        self.assertEqual(record.decision, "duplicate")
        self.assertEqual(record.status, "success")
        self.assertEqual(second.result.candidate_vouchers, ())
        self.assertEqual(second.result.details, ())
        self.assertEqual(record.previous_execution_id, P.EXEC_2026_01)
        self.assertIsNone(second.snapshot_draft)
        self.assertEqual(first.result.to_dict(), before)

    def test_posted_change_blocks_instead_of_reissuing(self):
        materials, directory, store_dir = self._new("2026-01")
        first, store, *_ = _run(directory, store_dir, self.root, "2026-01", P.EXEC_2026_01)
        opening = store.read_effective("2025-12")
        posted = P.posted_review(materials, first.result, prior_raw=opening.raw)
        changed = copy.deepcopy(posted)
        changed["periodic-accrual-item.json"]["amountPerOccurrence"] = "1300.00"
        changed_dir = os.path.join(self.root, "changed")
        P.write_materials(changed_dir, changed)
        second, *_ = _run(changed_dir, store_dir, self.root, "2026-01", P.EXEC_RERUN)
        record = second.result.execution_record
        self.assertEqual(record.decision, "conflict")
        self.assertEqual(record.status, "blocked")
        self.assertEqual(second.result.candidate_vouchers, ())
        self.assertIn("CONFLICT", [issue.code for issue in second.result.issues])

    def test_professional_evidence_references_prior_and_versions(self):
        materials, directory, store_dir = self._new("2026-01")
        first, store, *_ = _run(directory, store_dir, self.root, "2026-01", P.EXEC_2026_01)
        _publish(first, store)
        _m2, dir2 = _case(self.root, "2026-02", opening_period="2026-01")
        second, store2, *_ = _run(dir2, store_dir, self.root, "2026-02", P.EXEC_2026_02)
        prior = store2.read_effective("2026-01")
        professional = second.holder["outcome"].professional
        self.assertEqual(professional["prior"]["snapshotSha256"], prior.sha256)
        self.assertEqual(professional["prior"]["periodId"], "2026-01")
        self.assertEqual(professional["prior"]["occurrencesDone"], 1)
        self.assertEqual(professional["prior"]["cumulativeAccrued"], "1200.00")
        self.assertEqual(professional["item"]["revision"], 1)
        self.assertEqual(professional["policy"]["revision"], 1)
        self.assertEqual(professional["computation"]["cumulativeAccrued"], "2400.00")
        self.assertEqual(professional["schedule"]["occurrencePeriods"][:2], ["2026-01", "2026-02"])
        evidence = {item["role"]: item["sha256"] for item in second.result.execution_record.evidence}
        self.assertEqual(evidence["previous"], prior.sha256)


class HistoryGuardTest(BaseCase):
    def test_declared_incomplete_history_is_rejected(self):
        materials, directory, store_dir = self._new("2026-01")
        materials["review.json"]["historyComplete"] = False
        basis = materials["review-evidence.json"]["basis-2026-01"]
        basis["historyComplete"] = False
        materials["review.json"]["basisRef"]["sha256"] = sha256_hex(basis)
        P.write_materials(directory, materials)
        assembled, *_ = _run(directory, store_dir, self.root, "2026-01", P.EXEC_2026_01)
        record = assembled.result.execution_record
        self.assertEqual(record.decision, "rejected")
        self.assertEqual(record.status, "blocked")
        self.assertEqual(assembled.result.candidate_vouchers, ())

    def test_unknown_financial_status_is_rejected(self):
        materials, directory, store_dir = self._new("2026-01", status="unknown")
        assembled, *_ = _run(directory, store_dir, self.root, "2026-01", P.EXEC_2026_01)
        record = assembled.result.execution_record
        self.assertEqual(record.decision, "rejected")
        self.assertEqual(record.status, "blocked")
        self.assertEqual(assembled.result.candidate_vouchers, ())

    def test_missing_history_file_blocks_at_entry(self):
        materials, directory, store_dir = self._new("2026-01")
        os.remove(os.path.join(directory, "history.json"))
        with self.assertRaises(EfsError) as caught:
            entry._prepare(directory, store_dir, None, None, P.EXEC_2026_01, P.start_of("2026-01"))
        self.assertEqual(caught.exception.code, E.E_FILE_MISSING)


class EntryPointTest(BaseCase):
    def test_run_writes_complete_outputs(self):
        materials, directory, store_dir = self._new("2026-01")
        out = os.path.join(self.root, "out-" + P.EXEC_2026_01)
        assembled, *_ = _run(directory, store_dir, self.root, "2026-01", P.EXEC_2026_01)
        names = set(os.listdir(out))
        self.assertIn("month-end-result.json", names)
        self.assertIn("execution-record.json", names)
        self.assertIn("voucher.json", names)
        self.assertIn("periodic-accrual-result.json", names)
        self.assertIn("snapshot-draft.json", names)
        self.assertIn("summary.txt", names)
        with open(os.path.join(out, "summary.txt"), "r", encoding="utf-8") as handle:
            summary = handle.read()
        self.assertIn("accrualStatus=accrued", summary)
        self.assertIn("cumulativeAccrued=1200.00", summary)

    def test_verify_reproduces_the_recorded_result(self):
        materials, directory, store_dir = self._new("2026-01")
        assembled, *_ = _run(directory, store_dir, self.root, "2026-01", P.EXEC_2026_01)
        entry._write_outputs(directory, assembled)
        args = Namespace(
            materials=directory,
            store=store_dir,
            opening=None,
            opening_confirmation=None,
            execution_id=None,
            started_at=None,
        )
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(entry._shell_verify(args), 0)
        self.assertIn("OK", output.getvalue())

    def test_verify_detects_a_tampered_professional_result(self):
        materials, directory, store_dir = self._new("2026-01")
        assembled, *_ = _run(directory, store_dir, self.root, "2026-01", P.EXEC_2026_01)
        entry._write_outputs(directory, assembled)
        path = os.path.join(directory, "periodic-accrual-result.json")
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text.replace("1200.00", "1201.00"))
        args = Namespace(
            materials=directory,
            store=store_dir,
            opening=None,
            opening_confirmation=None,
            execution_id=None,
            started_at=None,
        )
        with self.assertRaises(EfsError) as caught:
            entry._shell_verify(args)
        self.assertEqual(caught.exception.code, E.E_RESULT_INCONSISTENT)

    def test_run_requires_explicit_history_after_publication(self):
        materials, directory, store_dir = self._new("2026-01")
        first, store, *_ = _run(directory, store_dir, self.root, "2026-01", P.EXEC_2026_01)
        _publish(first, store)
        args = Namespace(
            materials=directory,
            store=store_dir,
            opening=None,
            opening_confirmation=None,
            execution_id=P.EXEC_RERUN,
            started_at=P.start_of("2026-01"),
            out=os.path.join(self.root, "again"),
        )
        with self.assertRaises(EfsError) as caught:
            entry._shell_run(args)
        self.assertEqual(caught.exception.code, snap.E_SNAPSHOT_ALREADY_PUBLISHED)

    def test_candidate_and_formal_projection_are_separate(self):
        materials, directory, store_dir = self._new("2026-01")
        assembled, store, *_ = _run(directory, store_dir, self.root, "2026-01", P.EXEC_2026_01)
        for voucher in assembled.result.candidate_vouchers:
            self.assertEqual(voucher.to_dict()["status"], "candidate")
            self.assertFalse(voucher.voucher_id.startswith("FI-"))
        # Publication requires an explicit external confirmation file.
        confirmation, evidence = P.posted_confirmation(assembled, assembled.snapshot_draft)
        confirmation_path = os.path.join(self.root, "confirmation.json")
        P._write_json(confirmation_path, confirmation)
        args = Namespace(
            materials=directory,
            store=store_dir,
            opening=None,
            opening_confirmation=None,
            execution_id=None,
            started_at=None,
            result=None,
            confirmation=confirmation_path,
            confirmation_evidence=None,
            out=None,
        )
        entry._write_outputs(directory, assembled)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(entry._shell_publish(args), 0)
        self.assertIn("publish: OK", output.getvalue())
        published = store.read_effective("2026-01")
        self.assertIsNotNone(published)

    def test_blocked_business_result_is_written_without_candidate(self):
        materials = P.build_materials("2026-01", item=P.item_obj(nature="PAYMENT"))
        directory = os.path.join(self.root, "bad")
        P.write_materials(directory, materials)
        store_dir = os.path.join(self.root, "store")
        P.seed_opening(store_dir, materials)
        stderr = io.StringIO()
        stdout = io.StringIO()
        with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(stdout):
            code = entry.main(
                [
                    "run",
                    "--materials",
                    directory,
                    "--store",
                    store_dir,
                    "--out",
                    os.path.join(self.root, "bad-out"),
                ]
            )
        self.assertEqual(code, 0)
        self.assertIn("status=blocked", stdout.getvalue())
        # A direct computation error surfaces the stable code through the engine.
        assembled, *_ = _run(directory, store_dir, self.root, "2026-01", P.EXEC_2026_01)
        self.assertIn(
            engine.E_PERIODIC_NATURE_UNSUPPORTED,
            [issue.code for issue in assembled.result.issues],
        )


if __name__ == "__main__":
    unittest.main()

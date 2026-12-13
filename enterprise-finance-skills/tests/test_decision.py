"""B09, B10, B15, B16, B17, B18 and B19: explicit history and rerun decisions."""

import copy
import decimal
import unittest

from tests import support
from efs_core.errors import EfsError


A_ID = "00000000-0000-4000-8000-0000000000a1"
B_ID = "00000000-0000-4000-8000-0000000000a2"
C_ID = "00000000-0000-4000-8000-0000000000a3"
D_ID = "00000000-0000-4000-8000-0000000000a4"


class DecisionBase(unittest.TestCase):
    def setUp(self):
        self.context = support.base_context()
        self.a = support.initial_attempt(
            self.context, execution_id=A_ID, started_at="2026-12-31T10:00:00Z"
        )
        self.assertEqual(self.a.result.execution_record.decision, "new")
        self.assertEqual(self.a.result.execution_record.status, "success")
        self.assertEqual(len(self.a.result.candidate_vouchers), 1)

    def duplicate_review(self, results, as_of, valid_until, current, context=None):
        context = context or self.context
        return support.build_review(
            context,
            results=results,
            as_of=as_of,
            valid_until=valid_until,
            current=current,
        )


class FirstAndDuplicateTest(DecisionBase):
    def test_first_verified_attempt_is_new(self):
        self.assertEqual(self.a.result.execution_record.input_sha256, support.input_for(self.context))
        self.assertEqual(
            self.a.result.execution_record.business_id, support.business_of(self.context)
        )
        self.assertEqual(self.a.result.execution_record.previous_execution_id, None)

    def test_same_input_and_history_is_duplicate_without_candidates(self):
        review, table = self.duplicate_review(
            [self.a.result], "2026-12-31T10:00:01Z", "2026-12-31T10:00:02Z", A_ID
        )
        attempt = support.run_attempt(
            self.context,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:00:01Z",
        )
        record = attempt.result.execution_record
        self.assertEqual(record.decision, "duplicate")
        self.assertEqual(record.previous_execution_id, A_ID)
        self.assertEqual(record.status, "success")
        self.assertEqual(attempt.result.details, ())
        self.assertEqual(attempt.result.candidate_vouchers, ())
        self.assertEqual(attempt.result.issues, ())
        self.assertNotEqual(
            support.sha256_hex(self.a.review.raw), support.sha256_hex(review.raw)
        )
        self.assertEqual(
            attempt.result.execution_record.input_sha256,
            self.a.result.execution_record.input_sha256,
        )

    def test_warning_original_keeps_one_review_warning(self):
        warning_result = support.with_warning(self.a.result)
        review, table = self.duplicate_review(
            [warning_result], "2026-12-31T10:00:01Z", "2026-12-31T10:00:02Z", A_ID
        )
        attempt = support.run_attempt(
            self.context,
            review,
            table,
            [
                {
                    "result": warning_result.to_dict(),
                    "materials": self.a.history_entry()["materials"],
                }
            ],
            execution_id=B_ID,
            started_at="2026-12-31T10:00:01Z",
        )
        record = attempt.result.execution_record
        self.assertEqual(record.decision, "duplicate")
        self.assertEqual(record.status, "warning")
        self.assertEqual(len(attempt.result.issues), 1)
        self.assertEqual(
            attempt.result.issues[0].path, "/executionRecord/previousExecutionId"
        )
        self.assertEqual(attempt.result.issues[0].severity, "warning")

    def test_unchanged_originals_are_not_mutated(self):
        review, table = self.duplicate_review(
            [self.a.result], "2026-12-31T10:00:01Z", "2026-12-31T10:00:02Z", A_ID
        )
        before = copy.deepcopy((review.raw, table, self.a.result.to_dict()))
        support.run_attempt(
            self.context,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:00:01Z",
        )
        after = copy.deepcopy((review.raw, table, self.a.result.to_dict()))
        self.assertEqual(before, after)


class FingerprintChangeTest(DecisionBase):
    def assert_conflict(self, attempt):
        record = attempt.result.execution_record
        self.assertEqual(record.decision, "conflict")
        self.assertEqual(record.status, "blocked")
        self.assertEqual(record.previous_execution_id, A_ID)
        self.assertEqual(attempt.result.candidate_vouchers, ())

    def changed_source_attempt(self, source):
        review, table = self.duplicate_review(
            [self.a.result], "2026-12-31T10:00:01Z", "2026-12-31T10:00:02Z", A_ID
        )
        return support.run_attempt(
            self.context,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:00:01Z",
            source=source,
        )

    def test_changed_value_mapping_and_snapshot_conflict(self):
        for source in (
            support.replace_source(self.context, amount="10.004"),
            support.replace_source(self.context, debitCode="002"),
        ):
            attempt = self.changed_source_attempt(source)
            self.assert_conflict(attempt)
            self.assertEqual(
                attempt.result.execution_record.business_id,
                support.business_of(self.context),
            )

    def test_changed_policy_and_algorithm_versions_conflict(self):
        review, table = self.duplicate_review(
            [self.a.result], "2026-12-31T10:00:01Z", "2026-12-31T10:00:02Z", A_ID
        )
        policy_data = self.context.policy.to_dict()
        policy_data["revision"] = 2
        new_policy = type(self.context.policy).from_mapping(policy_data)
        changed_context = support.Context(
            self.context.binding,
            self.context.company,
            new_policy,
            self.context.chart,
            self.context.period,
            self.context.source,
        )
        attempt = support.run_attempt(
            changed_context,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:00:01Z",
        )
        self.assert_conflict(attempt)
        attempt = support.run_attempt(
            self.context,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:00:01Z",
            module_version="1.0.1",
        )
        self.assert_conflict(attempt)

    def test_changed_previous_snapshot_digest_conflicts(self):
        review, table = self.duplicate_review(
            [self.a.result], "2026-12-31T10:00:01Z", "2026-12-31T10:00:02Z", A_ID
        )
        opening = {
            "companyId": self.context.company.company_id,
            "ledgerId": self.context.company.ledger_id,
            "currency": self.context.company.currency,
            "module": "fixture",
            "snapshot": "2026-11",
        }
        attempt = support.run_attempt(
            self.context,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:00:01Z",
            opening=opening,
        )
        self.assert_conflict(attempt)

    def test_same_fingerprint_after_withdrawal_is_rejected(self):
        withdrawal = support.withdrawal_object(
            self.context, A_ID, "2026-12-31T10:00:30Z"
        )
        review, table = support.build_review(
            self.context,
            results=[self.a.result],
            as_of="2026-12-31T10:01:00Z",
            valid_until="2026-12-31T10:02:00Z",
            withdrawals=[(A_ID, withdrawal, "withdraw-a")],
            current=None,
        )
        attempt = support.run_attempt(
            self.context,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:01:00Z",
        )
        record = attempt.result.execution_record
        self.assertEqual(record.decision, "rejected")
        self.assertEqual(record.status, "blocked")
        self.assertEqual(attempt.result.candidate_vouchers, ())


class ReplacementTest(DecisionBase):
    def replacement_inputs(self, source):
        new_input = support.input_for(self.context, source=source)
        withdrawal = support.withdrawal_object(
            self.context, A_ID, "2026-12-31T10:01:00Z"
        )
        replacement = support.replacement_object(
            self.context,
            A_ID,
            new_input,
            "withdraw-a",
            withdrawal,
            "2026-12-31T10:02:00Z",
        )
        review, table = support.build_review(
            self.context,
            results=[self.a.result],
            as_of="2026-12-31T10:03:00Z",
            valid_until="2026-12-31T10:04:00Z",
            withdrawals=[(A_ID, withdrawal, "withdraw-a")],
            current=None,
            replacement=("replace-a", replacement),
        )
        return review, table

    def test_authorized_replacement_creates_new_version(self):
        source = support.replace_source(self.context, amount="12.00")
        review, table = self.replacement_inputs(source)
        attempt = support.run_attempt(
            self.context,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:03:00Z",
            source=source,
        )
        record = attempt.result.execution_record
        self.assertEqual(record.decision, "replace")
        self.assertEqual(record.previous_execution_id, A_ID)
        self.assertEqual(record.status, "success")
        self.assertEqual(len(attempt.result.candidate_vouchers), 1)
        self.assertEqual(record.business_id, support.business_of(self.context))
        self.assertNotEqual(record.input_sha256, self.a.result.execution_record.input_sha256)

    def test_replacement_with_failing_business_validation_does_not_activate(self):
        source = support.replace_source(self.context, amount="12.00", debitCode="999")
        review, table = self.replacement_inputs(source)
        attempt = support.run_attempt(
            self.context,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:03:00Z",
            source=source,
        )
        record = attempt.result.execution_record
        self.assertEqual(record.decision, "replace")
        self.assertEqual(record.status, "blocked")
        self.assertEqual(record.previous_execution_id, A_ID)
        self.assertEqual(attempt.result.candidate_vouchers, ())
        self.assertIsNone(attempt.result.details[0].slot)

    def test_repeat_after_successful_replacement_is_duplicate_of_new_tail(self):
        source = support.replace_source(self.context, amount="12.00")
        review, table = self.replacement_inputs(source)
        replaced = support.run_attempt(
            self.context,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:03:00Z",
            source=source,
        )
        self.assertEqual(replaced.result.execution_record.decision, "replace")
        review2, table2 = support.build_review(
            self.context,
            results=[self.a.result, replaced.result],
            as_of="2026-12-31T10:05:00Z",
            valid_until="2026-12-31T10:06:00Z",
            withdrawals=[
                (
                    A_ID,
                    support.withdrawal_object(self.context, A_ID, "2026-12-31T10:01:00Z"),
                    "withdraw-a",
                )
            ],
            current=B_ID,
        )
        attempt = support.run_attempt(
            self.context,
            review2,
            table2,
            [self.a.history_entry(), replaced.history_entry()],
            execution_id=C_ID,
            started_at="2026-12-31T10:05:00Z",
            source=source,
        )
        record = attempt.result.execution_record
        self.assertEqual(record.decision, "duplicate")
        self.assertEqual(record.previous_execution_id, B_ID)
        self.assertEqual(attempt.result.candidate_vouchers, ())

    def test_changed_input_without_withdrawal_conflicts(self):
        source = support.replace_source(self.context, amount="12.00")
        review, table = support.build_review(
            self.context,
            results=[self.a.result],
            as_of="2026-12-31T10:03:00Z",
            valid_until="2026-12-31T10:04:00Z",
            current=A_ID,
        )
        attempt = support.run_attempt(
            self.context,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:03:00Z",
            source=source,
        )
        self.assertEqual(attempt.result.execution_record.decision, "conflict")
        self.assertEqual(attempt.result.candidate_vouchers, ())

    def test_withdrawal_without_authorization_conflicts(self):
        source = support.replace_source(self.context, amount="12.00")
        review, table = support.build_review(
            self.context,
            results=[self.a.result],
            as_of="2026-12-31T10:03:00Z",
            valid_until="2026-12-31T10:04:00Z",
            withdrawals=[
                (
                    A_ID,
                    support.withdrawal_object(self.context, A_ID, "2026-12-31T10:01:00Z"),
                    "withdraw-a",
                )
            ],
            current=None,
        )
        attempt = support.run_attempt(
            self.context,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:03:00Z",
            source=source,
        )
        self.assertEqual(attempt.result.execution_record.decision, "conflict")
        self.assertEqual(attempt.result.candidate_vouchers, ())

    def test_wrong_current_execution_id_is_rejected(self):
        source = support.replace_source(self.context, amount="12.00")
        review, table = self.replacement_inputs(source)
        raw = copy.deepcopy(review.raw)
        raw["currentExecutionId"] = C_ID
        changed = support.mer.parse_review(raw)
        attempt = support.run_attempt(
            self.context,
            changed,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:03:00Z",
            source=source,
        )
        self.assertEqual(attempt.result.execution_record.decision, "rejected")

    def test_replacement_naming_another_fingerprint_is_rejected(self):
        source = support.replace_source(self.context, amount="12.00")
        withdrawal = support.withdrawal_object(
            self.context, A_ID, "2026-12-31T10:01:00Z"
        )
        wrong = support.replacement_object(
            self.context,
            A_ID,
            "0" * 64,
            "withdraw-a",
            withdrawal,
            "2026-12-31T10:02:00Z",
        )
        review, table = support.build_review(
            self.context,
            results=[self.a.result],
            as_of="2026-12-31T10:03:00Z",
            valid_until="2026-12-31T10:04:00Z",
            withdrawals=[(A_ID, withdrawal, "withdraw-a")],
            current=None,
            replacement=("replace-a", wrong),
        )
        attempt = support.run_attempt(
            self.context,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:03:00Z",
            source=source,
        )
        self.assertEqual(attempt.result.execution_record.decision, "rejected")


class FinancialStatusTest(DecisionBase):
    def posted_attempt(self, mutate=None, as_of="2026-12-31T10:02:00Z"):
        posting = support.posting_object(
            self.context,
            A_ID,
            "2026-12-31T10:01:00Z",
            self.a.result.candidate_vouchers,
            mutate=mutate,
        )
        review, table = support.build_review(
            self.context,
            results=[self.a.result],
            as_of=as_of,
            valid_until="2026-12-31T10:03:00Z",
            financial_status="posted",
            posting=posting,
            current=A_ID,
        )
        return support.run_attempt(
            self.context,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at=as_of,
        )

    def test_posted_net_match_is_duplicate(self):
        attempt = self.posted_attempt()
        self.assertEqual(attempt.result.execution_record.decision, "duplicate")
        self.assertEqual(attempt.result.candidate_vouchers, ())

    def test_single_projection_mismatch_is_rejected(self):
        def change_account(entries):
            entries[1]["accountCode"] = "003"

        attempt = self.posted_attempt(mutate=change_account)
        self.assertEqual(attempt.result.execution_record.decision, "rejected")
        self.assertEqual(attempt.result.execution_record.status, "blocked")
        self.assertEqual(attempt.result.candidate_vouchers, ())

    def test_partial_projection_is_rejected(self):
        attempt = self.posted_attempt(mutate=lambda entries: entries.pop())
        self.assertEqual(attempt.result.execution_record.decision, "rejected")

    def test_import_only_in_transit_is_rejected(self):
        review, table = support.build_review(
            self.context,
            results=[self.a.result],
            as_of="2026-12-31T10:01:00Z",
            valid_until="2026-12-31T10:02:00Z",
            in_transit=True,
            current=A_ID,
        )
        attempt = support.run_attempt(
            self.context,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:01:00Z",
        )
        self.assertEqual(attempt.result.execution_record.decision, "rejected")

    def test_unknown_status_is_rejected(self):
        review, table = support.build_review(
            self.context,
            results=[self.a.result],
            as_of="2026-12-31T10:01:00Z",
            valid_until="2026-12-31T10:02:00Z",
            financial_status="unknown",
            current=A_ID,
        )
        attempt = support.run_attempt(
            self.context,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:01:00Z",
        )
        self.assertEqual(attempt.result.execution_record.decision, "rejected")
        self.assertEqual(attempt.result.execution_record.status, "blocked")

    def test_not_required_duplicate_has_no_candidates(self):
        review, table = support.build_review(
            self.context,
            results=(),
            as_of="2026-12-31T10:00:00Z",
            valid_until="2026-12-31T10:00:01Z",
            financial_status="notRequired",
            reason="明确无需入账",
        )
        first = support.run_attempt(
            self.context,
            review,
            table,
            [],
            execution_id=A_ID,
            started_at="2026-12-31T10:00:00Z",
        )
        self.assertEqual(first.result.execution_record.status, "success")
        self.assertEqual(first.result.candidate_vouchers, ())
        self.assertIsNone(first.result.details[0].slot)
        duplicate_review, duplicate_table = support.build_review(
            self.context,
            results=[first.result],
            as_of="2026-12-31T10:01:00Z",
            valid_until="2026-12-31T10:02:00Z",
            financial_status="notRequired",
            reason="明确无需入账",
            current=A_ID,
        )
        second = support.run_attempt(
            self.context,
            duplicate_review,
            duplicate_table,
            [first.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:01:00Z",
        )
        self.assertEqual(second.result.execution_record.decision, "duplicate")
        self.assertEqual(second.result.candidate_vouchers, ())

    def test_posted_then_changed_basis_conflicts_without_full_reissue(self):
        source = support.replace_source(self.context, amount="100.00")
        context = support.Context(
            self.context.binding,
            self.context.company,
            self.context.policy,
            self.context.chart,
            self.context.period,
            source,
        )
        first = support.initial_attempt(
            context, execution_id=A_ID, started_at="2026-12-31T10:00:00Z"
        )
        posting = support.posting_object(
            context, A_ID, "2026-12-31T10:01:00Z", first.result.candidate_vouchers
        )
        review, table = support.build_review(
            context,
            results=[first.result],
            as_of="2026-12-31T10:02:00Z",
            valid_until="2026-12-31T10:03:00Z",
            financial_status="posted",
            posting=posting,
            current=A_ID,
        )
        changed = support.replace_source(context, amount="120.00")
        attempt = support.run_attempt(
            context,
            review,
            table,
            [first.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:02:00Z",
            source=changed,
        )
        self.assertEqual(attempt.result.execution_record.decision, "conflict")
        self.assertEqual(attempt.result.execution_record.status, "blocked")
        self.assertEqual(attempt.result.candidate_vouchers, ())
        # Written arithmetic only; EFS-01 does not implement the adjustment.
        self.assertEqual(decimal.Decimal("120.00") - decimal.Decimal("100.00") - decimal.Decimal("15.00"), decimal.Decimal("5.00"))
        self.assertEqual(decimal.Decimal("5.00") - decimal.Decimal("5.00"), decimal.Decimal("0.00"))


class HistoryValidityTest(DecisionBase):
    def test_incomplete_history_is_rejected(self):
        review, table = support.build_review(
            self.context,
            results=[self.a.result],
            as_of="2026-12-31T10:01:00Z",
            valid_until="2026-12-31T10:02:00Z",
            history_complete=False,
            current=A_ID,
        )
        attempt = support.run_attempt(
            self.context,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:01:00Z",
        )
        self.assertEqual(attempt.result.execution_record.decision, "rejected")

    def test_declared_but_missing_history_is_rejected(self):
        review, table = support.build_review(
            self.context,
            results=[self.a.result],
            as_of="2026-12-31T10:01:00Z",
            valid_until="2026-12-31T10:02:00Z",
            current=A_ID,
        )
        attempt = support.run_attempt(
            self.context,
            review,
            table,
            [],
            execution_id=B_ID,
            started_at="2026-12-31T10:01:00Z",
        )
        self.assertEqual(attempt.result.execution_record.decision, "rejected")

    def test_multiple_first_versions_are_rejected(self):
        second = support.empty_variant(self.a.result, C_ID, "new")
        review, table = support.build_review(
            self.context,
            results=[self.a.result, second],
            as_of="2026-12-31T10:01:00Z",
            valid_until="2026-12-31T10:02:00Z",
            current=None,
        )
        attempt = support.run_attempt(
            self.context,
            review,
            table,
            [self.a.history_entry(), self._entry_for(second)],
            execution_id=D_ID,
            started_at="2026-12-31T10:01:00Z",
        )
        self.assertEqual(attempt.result.execution_record.decision, "rejected")

    def test_orphan_duplicate_is_rejected(self):
        orphan = support.empty_variant(
            self.a.result,
            B_ID,
            "duplicate",
            previous="00000000-0000-4000-8000-0000000000ee",
        )
        review, table = support.build_review(
            self.context,
            results=[orphan],
            as_of="2026-12-31T10:01:00Z",
            valid_until="2026-12-31T10:02:00Z",
            current=None,
        )
        attempt = support.run_attempt(
            self.context,
            review,
            table,
            [self._entry_for(orphan)],
            execution_id=D_ID,
            started_at="2026-12-31T10:01:00Z",
        )
        self.assertEqual(attempt.result.execution_record.decision, "rejected")

    def test_cycle_is_rejected(self):
        first = support.empty_variant(self.a.result, "00000000-0000-4000-8000-0000000000c1", "replace", previous="00000000-0000-4000-8000-0000000000c3")
        second = support.empty_variant(self.a.result, "00000000-0000-4000-8000-0000000000c2", "replace", previous="00000000-0000-4000-8000-0000000000c1")
        third = support.empty_variant(self.a.result, "00000000-0000-4000-8000-0000000000c3", "replace", previous="00000000-0000-4000-8000-0000000000c2")
        review, table = support.build_review(
            self.context,
            results=[first, second, third],
            as_of="2026-12-31T10:01:00Z",
            valid_until="2026-12-31T10:02:00Z",
            current=None,
        )
        attempt = support.run_attempt(
            self.context,
            review,
            table,
            [self._entry_for(first), self._entry_for(second), self._entry_for(third)],
            execution_id=D_ID,
            started_at="2026-12-31T10:01:00Z",
        )
        self.assertEqual(attempt.result.execution_record.decision, "rejected")

    def test_blocked_history_only_allows_a_corrected_first_result(self):
        blocked = support.with_blocked(self.a.result)
        review, table = support.build_review(
            self.context,
            results=[blocked],
            as_of="2026-12-31T10:01:00Z",
            valid_until="2026-12-31T10:02:00Z",
            current=None,
        )
        attempt = support.run_attempt(
            self.context,
            review,
            table,
            [self._entry_for(blocked)],
            execution_id=B_ID,
            started_at="2026-12-31T10:01:00Z",
        )
        self.assertEqual(attempt.result.execution_record.decision, "new")
        self.assertEqual(attempt.result.execution_record.status, "success")

    def test_omitted_history_is_an_entry_error(self):
        review, table = support.build_review(self.context, results=())
        with self.assertRaises(EfsError) as caught:
            support.mer.evaluate(
                self.context.binding,
                self.context.company,
                self.context.policy,
                self.context.chart,
                self.context.period,
                self.context.source,
                review,
                table,
                None,
                "fixture",
                "1.0.0",
                B_ID,
                "2026-12-31T10:00:00Z",
            )
        self.assertEqual(caught.exception.code, "EFS_INPUT_REQUIRED")

    def test_expired_basis_is_rejected(self):
        review, table = support.build_review(
            self.context,
            results=[self.a.result],
            as_of="2026-12-31T10:00:00Z",
            valid_until="2026-12-31T10:00:01Z",
            current=A_ID,
        )
        attempt = support.run_attempt(
            self.context,
            review,
            table,
            [self.a.history_entry()],
            execution_id=C_ID,
            started_at="2026-12-31T10:05:00Z",
        )
        self.assertEqual(attempt.result.execution_record.decision, "rejected")

    def test_missing_basis_reference_is_an_entry_error(self):
        review, _ = support.build_review(self.context, results=())
        raw = copy.deepcopy(review.raw)
        raw.pop("basisRef")
        with self.assertRaises(EfsError):
            support.mer.parse_review(raw)

    def _entry_for(self, result):
        return {
            "result": result.to_dict(),
            "materials": self.a.history_entry()["materials"],
        }


class WorkspaceSwitchTest(DecisionBase):
    def test_two_workspaces_with_the_same_source_id_stay_separate(self):
        other = support.contexts_for("demo-02", "ledger-002")
        b = support.initial_attempt(
            other, execution_id=B_ID, started_at="2026-12-31T10:00:00Z"
        )
        self.assertEqual(b.result.execution_record.decision, "new")
        self.assertNotEqual(
            b.result.execution_record.business_id,
            self.a.result.execution_record.business_id,
        )
        self.assertNotEqual(
            b.result.execution_record.input_sha256,
            self.a.result.execution_record.input_sha256,
        )
        review, table = support.build_review(
            other,
            results=[self.a.result],
            as_of="2026-12-31T10:01:00Z",
            valid_until="2026-12-31T10:02:00Z",
            current=A_ID,
        )
        crossed = support.run_attempt(
            other,
            review,
            table,
            [self.a.history_entry()],
            execution_id=C_ID,
            started_at="2026-12-31T10:01:00Z",
        )
        self.assertEqual(crossed.result.execution_record.decision, "rejected")
        self.assertEqual(crossed.result.candidate_vouchers, ())

    def test_wrong_ledger_binding_is_an_entry_error(self):
        wrong = support.WorkspaceBinding(
            self.context.company.company_id, "ledger-002", "CNY"
        )
        review, table = support.build_review(self.context, results=())
        with self.assertRaises(EfsError):
            support.mer.evaluate(
                wrong,
                self.context.company,
                self.context.policy,
                self.context.chart,
                self.context.period,
                self.context.source,
                review,
                table,
                support.mer.parse_history([]),
                "fixture",
                "1.0.0",
                B_ID,
                "2026-12-31T10:00:00Z",
            )

    def test_review_evidence_ledger_change_is_detected_by_identity(self):
        review, table = support.build_review(
            self.context,
            results=[self.a.result],
            as_of="2026-12-31T10:01:00Z",
            valid_until="2026-12-31T10:02:00Z",
            current=A_ID,
        )
        basis = copy.deepcopy(table["basis-1"])
        basis["ledgerId"] = "ledger-002"
        table["basis-1"] = basis
        review_raw = copy.deepcopy(review.raw)
        review_raw["basisRef"]["sha256"] = support.sha256_hex(basis)
        changed_review = support.mer.parse_review(review_raw)
        changed_table = support.mer.parse_review_evidence(table)
        attempt = support.run_attempt(
            self.context,
            changed_review,
            changed_table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:01:00Z",
        )
        self.assertEqual(attempt.result.execution_record.decision, "rejected")

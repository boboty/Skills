"""R3 regressions: a valid history node must be consistent with its own
declared history completeness and chain references, without over-blocking
legitimate first attempts or recovery after blocked/rejected attempts."""

import copy
import unittest

from tests import support
from tests.test_rc_regressions import (
    A_ID,
    B_ID,
    C_ID,
    history_item,
    rehash_result,
)
from efs_core.canonical import sha256_hex


def rebuild(node, mutate):
    materials = copy.deepcopy(node.history_entry()["materials"])
    review = materials["review"]
    table = materials["reviewEvidence"]
    mutate(review, table)
    review["basisRef"]["sha256"] = sha256_hex(table[review["basisRef"]["id"]])
    materials["review"] = review
    result = rehash_result(node.result, materials)
    return result, materials


def make_legal_replacement(context, first, source):
    new_input = support.input_for(context, source=source)
    withdrawal = support.withdrawal_object(
        context, A_ID, "2026-12-31T10:01:00Z"
    )
    replacement = support.replacement_object(
        context,
        A_ID,
        new_input,
        "withdraw-a",
        withdrawal,
        "2026-12-31T10:02:00Z",
    )
    review, table = support.build_review(
        context,
        results=[first.result],
        as_of="2026-12-31T10:03:00Z",
        valid_until="2026-12-31T10:04:00Z",
        withdrawals=[(A_ID, withdrawal, "withdraw-a")],
        current=None,
        replacement=("replace-a", replacement),
    )
    attempt = support.run_attempt(
        context,
        review,
        table,
        [first.history_entry()],
        execution_id=B_ID,
        started_at="2026-12-31T10:03:00Z",
        source=source,
    )
    assert attempt.result.execution_record.decision == "replace"
    return attempt


class HistoricalNewIntegrityTest(unittest.TestCase):
    def setUp(self):
        self.context = support.base_context()
        self.first = support.initial_attempt(
            self.context, execution_id=A_ID, started_at="2026-12-31T10:00:00Z"
        )

    def duplicate_with_mutated_new(self, mutate):
        result, materials = rebuild(self.first, mutate)
        review, table = support.build_review(
            self.context,
            results=[result],
            as_of="2026-12-31T10:00:01Z",
            valid_until="2026-12-31T10:00:02Z",
            current=A_ID,
        )
        return support.run_attempt(
            self.context,
            review,
            table,
            [history_item(result, materials)],
            execution_id=B_ID,
            started_at="2026-12-31T10:00:01Z",
        )

    def test_new_node_marking_incomplete_history_is_rejected(self):
        def mutate(review, table):
            review["historyComplete"] = False
            table[review["basisRef"]["id"]]["historyComplete"] = False

        attempt = self.duplicate_with_mutated_new(mutate)
        self.assertEqual(attempt.result.execution_record.decision, "rejected")
        self.assertEqual(attempt.result.issues[0].code, "EFS_HISTORY_INCOMPLETE")
        self.assertIn("/materials/review/historyComplete", attempt.result.issues[0].path)

    def test_new_node_declaring_a_nonexistent_predecessor_is_rejected(self):
        def mutate(review, table):
            declared = [
                {
                    "executionId": "00000000-0000-4000-8000-0000000000ee",
                    "sha256": "0" * 64,
                }
            ]
            review["historyExecutions"] = declared
            table[review["basisRef"]["id"]]["historyExecutions"] = copy.deepcopy(
                declared
            )

        attempt = self.duplicate_with_mutated_new(mutate)
        self.assertEqual(attempt.result.execution_record.decision, "rejected")
        self.assertEqual(attempt.result.issues[0].code, "EFS_HISTORY_MISMATCH")
        self.assertIn("/materials/review/historyExecutions", attempt.result.issues[0].path)


class HistoricalReplacementIntegrityTest(unittest.TestCase):
    def setUp(self):
        self.context = support.base_context()
        self.first = support.initial_attempt(
            self.context, execution_id=A_ID, started_at="2026-12-31T10:00:00Z"
        )
        self.source = support.replace_source(self.context, amount="12.00")
        self.second = make_legal_replacement(
            self.context, self.first, self.source
        )

    def duplicate_with_mutated_replacement(self, mutate):
        result, materials = rebuild(self.second, mutate)
        review, table = support.build_review(
            self.context,
            results=[self.first.result, result],
            as_of="2026-12-31T10:05:00Z",
            valid_until="2026-12-31T10:06:00Z",
            withdrawals=[
                (
                    A_ID,
                    support.withdrawal_object(
                        self.context, A_ID, "2026-12-31T10:01:00Z"
                    ),
                    "withdraw-a",
                )
            ],
            current=B_ID,
        )
        return support.run_attempt(
            self.context,
            review,
            table,
            [self.first.history_entry(), history_item(result, materials)],
            execution_id=C_ID,
            started_at="2026-12-31T10:05:00Z",
            source=self.source,
        )

    def test_legal_chain_still_duplicates(self):
        review, table = support.build_review(
            self.context,
            results=[self.first.result, self.second.result],
            as_of="2026-12-31T10:05:00Z",
            valid_until="2026-12-31T10:06:00Z",
            withdrawals=[
                (
                    A_ID,
                    support.withdrawal_object(
                        self.context, A_ID, "2026-12-31T10:01:00Z"
                    ),
                    "withdraw-a",
                )
            ],
            current=B_ID,
        )
        attempt = support.run_attempt(
            self.context,
            review,
            table,
            [self.first.history_entry(), self.second.history_entry()],
            execution_id=C_ID,
            started_at="2026-12-31T10:05:00Z",
            source=self.source,
        )
        self.assertEqual(attempt.result.execution_record.decision, "duplicate")
        self.assertEqual(attempt.result.execution_record.previous_execution_id, B_ID)

    def test_replacement_marking_incomplete_history_is_rejected(self):
        def mutate(review, table):
            review["historyComplete"] = False
            table[review["basisRef"]["id"]]["historyComplete"] = False

        attempt = self.duplicate_with_mutated_replacement(mutate)
        self.assertEqual(attempt.result.execution_record.decision, "rejected")
        self.assertEqual(attempt.result.issues[0].code, "EFS_HISTORY_INCOMPLETE")
        self.assertIn("/materials/review/historyComplete", attempt.result.issues[0].path)

    def test_replacement_omitting_its_predecessor_is_rejected(self):
        def mutate(review, table):
            review["historyExecutions"] = []
            table[review["basisRef"]["id"]]["historyExecutions"] = []

        attempt = self.duplicate_with_mutated_replacement(mutate)
        self.assertEqual(attempt.result.execution_record.decision, "rejected")
        self.assertEqual(attempt.result.issues[0].code, "EFS_HISTORY_MISMATCH")
        self.assertIn("/materials/review/historyExecutions", attempt.result.issues[0].path)

    def test_replacement_with_wrong_predecessor_digest_is_rejected(self):
        def mutate(review, table):
            declared = [{"executionId": A_ID, "sha256": "0" * 64}]
            review["historyExecutions"] = declared
            table[review["basisRef"]["id"]]["historyExecutions"] = copy.deepcopy(
                declared
            )

        attempt = self.duplicate_with_mutated_replacement(mutate)
        self.assertEqual(attempt.result.execution_record.decision, "rejected")
        self.assertEqual(attempt.result.issues[0].code, "EFS_HISTORY_MISMATCH")
        self.assertIn("/materials/review/historyExecutions", attempt.result.issues[0].path)


class RecoveryAfterBlockedTest(unittest.TestCase):
    """A blocked or rejected attempt may carry an incomplete review; it is not
    a version, so a later corrected first attempt may still be new."""

    def setUp(self):
        self.context = support.base_context()
        self.first = support.initial_attempt(
            self.context, execution_id=A_ID, started_at="2026-12-31T10:00:00Z"
        )

    def _blocked_materials(self, decision):
        node = support.with_blocked(self.first.result)
        materials = copy.deepcopy(self.first.history_entry()["materials"])
        materials["review"]["historyComplete"] = False
        materials["review"]["historyExecutions"] = []
        basis = materials["reviewEvidence"][materials["review"]["basisRef"]["id"]]
        basis["historyComplete"] = False
        basis["historyExecutions"] = []
        materials["review"]["basisRef"]["sha256"] = sha256_hex(basis)
        data = copy.deepcopy(node.to_dict())
        data["executionRecord"]["decision"] = decision
        data["executionRecord"].pop("previousExecutionId", None)
        result = rehash_result(
            support.mer.parse_month_end_result(data), materials
        )
        return result, materials

    def _retry_after(self, result, materials):
        review, table = support.build_review(
            self.context,
            results=[result],
            as_of="2026-12-31T10:01:00Z",
            valid_until="2026-12-31T10:01:01Z",
        )
        return support.run_attempt(
            self.context,
            review,
            table,
            [history_item(result, materials)],
            execution_id=B_ID,
            started_at="2026-12-31T10:01:00Z",
        )

    def test_blocked_attempt_with_incomplete_review_then_new_is_allowed(self):
        result, materials = self._blocked_materials("new")
        self.assertEqual(result.execution_record.status, "blocked")
        attempt = self._retry_after(result, materials)
        self.assertEqual(attempt.result.execution_record.decision, "new")
        self.assertEqual(attempt.result.execution_record.status, "success")

    def test_rejected_attempt_with_incomplete_review_then_new_is_allowed(self):
        result, materials = self._blocked_materials("rejected")
        attempt = self._retry_after(result, materials)
        self.assertEqual(attempt.result.execution_record.decision, "new")
        self.assertEqual(attempt.result.execution_record.status, "success")

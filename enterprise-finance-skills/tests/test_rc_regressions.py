"""R1 RC regressions: current review identity, history review identity, and
historical replacement evidence (contract 5.1/5.2)."""

import copy
import unittest

from tests import support
from efs_core.canonical import sha256_hex
from efs_core.identity import input_sha256, output_sha256


A_ID = "00000000-0000-4000-8000-0000000000a1"
B_ID = "00000000-0000-4000-8000-0000000000a2"
C_ID = "00000000-0000-4000-8000-0000000000a3"
ROLES = ("chart", "company", "period", "policy", "review", "source")


def rehash_result(result, materials, currency="CNY"):
    data = copy.deepcopy(result.to_dict())
    record = data["executionRecord"]
    evidence = [{"role": role, "sha256": sha256_hex(materials[role])} for role in ROLES]
    record["evidence"] = evidence
    record["inputSha256"] = input_sha256(
        record["businessId"], currency, record["moduleVersion"], evidence
    )
    record["outputSha256"] = output_sha256(
        data["details"], data["candidateVouchers"], data["issues"]
    )
    return support.mer.parse_month_end_result(data)


def history_item(result, materials):
    return {"result": result.to_dict(), "materials": materials}


class CurrentReviewIdentityTest(unittest.TestCase):
    """RC-1: the current review identity must be cross-checked in evaluate()."""

    def setUp(self):
        self.context = support.base_context()

    def attempt_with_review(self, field, value):
        review, table = support.build_review(self.context, results=())
        raw = copy.deepcopy(review.raw)
        raw[field] = value
        changed = support.mer.parse_review(raw)
        return support.run_attempt(
            self.context,
            changed,
            table,
            [],
            execution_id=C_ID,
            started_at="2026-12-31T10:00:00Z",
        )

    def test_foreign_review_business_id_is_blocked(self):
        attempt = self.attempt_with_review("businessId", "0" * 64)
        record = attempt.result.execution_record
        self.assertEqual(record.decision, "rejected")
        self.assertEqual(record.status, "blocked")
        self.assertEqual(attempt.result.candidate_vouchers, ())
        self.assertEqual(attempt.result.issues[0].code, "EFS_EVIDENCE_IDENTITY")
        self.assertEqual(attempt.result.issues[0].path, "/review/businessId")

    def test_adjacent_company_and_ledger_mismatches_are_blocked(self):
        for field, value in (("companyId", "demo-99"), ("ledgerId", "ledger-999")):
            attempt = self.attempt_with_review(field, value)
            self.assertEqual(attempt.result.execution_record.decision, "rejected")
            self.assertEqual(attempt.result.execution_record.status, "blocked")
            self.assertEqual(attempt.result.candidate_vouchers, ())
            self.assertEqual(attempt.result.issues[0].code, "EFS_EVIDENCE_IDENTITY")


class HistoryReviewIdentityTest(unittest.TestCase):
    """RC-2: a history review must match its own execution record identity."""

    def setUp(self):
        self.context = support.base_context()
        self.first = support.initial_attempt(
            self.context, execution_id=A_ID, started_at="2026-12-31T10:00:00Z"
        )

    def duplicate_with_mutated_history_review(self, field, value):
        materials = copy.deepcopy(self.first.history_entry()["materials"])
        materials["review"][field] = value
        history_result = rehash_result(self.first.result, materials)
        review, table = support.build_review(
            self.context,
            results=[history_result],
            as_of="2026-12-31T10:00:01Z",
            valid_until="2026-12-31T10:00:02Z",
            current=A_ID,
        )
        return support.run_attempt(
            self.context,
            review,
            table,
            [history_item(history_result, materials)],
            execution_id=B_ID,
            started_at="2026-12-31T10:00:01Z",
        )

    def test_history_review_from_another_company_is_rejected(self):
        attempt = self.duplicate_with_mutated_history_review("companyId", "demo-99")
        self.assertEqual(attempt.result.execution_record.decision, "rejected")
        self.assertEqual(attempt.result.execution_record.status, "blocked")
        self.assertEqual(attempt.result.issues[0].code, "EFS_HISTORY_MISMATCH")
        self.assertIn("/materials/review", attempt.result.issues[0].path)

    def test_history_review_from_another_ledger_is_rejected(self):
        attempt = self.duplicate_with_mutated_history_review("ledgerId", "ledger-999")
        self.assertEqual(attempt.result.execution_record.decision, "rejected")
        self.assertEqual(attempt.result.execution_record.status, "blocked")
        self.assertEqual(attempt.result.issues[0].code, "EFS_HISTORY_MISMATCH")


class HistoricalReplacementEvidenceTest(unittest.TestCase):
    """RC-3: a history replace node must retain its own withdrawal/authorization."""

    def setUp(self):
        self.context = support.base_context()
        self.a = support.initial_attempt(
            self.context, execution_id=A_ID, started_at="2026-12-31T10:00:00Z"
        )
        self.source = support.replace_source(self.context, amount="12.00")
        self.b = self._make_replacement()

    def _make_replacement(self):
        new_input = support.input_for(self.context, source=self.source)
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
        attempt = support.run_attempt(
            self.context,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:03:00Z",
            source=self.source,
        )
        self.assertEqual(attempt.result.execution_record.decision, "replace")
        self.assertEqual(attempt.result.execution_record.status, "success")
        return attempt

    def _rebuild_node(self, review_raw, table):
        materials = copy.deepcopy(self.b.history_entry()["materials"])
        materials["review"] = review_raw
        materials["reviewEvidence"] = table
        result = rehash_result(self.b.result, materials)
        return result, materials

    def _duplicate_of_node(self, node_result, materials):
        review, table = support.build_review(
            self.context,
            results=[self.a.result, node_result],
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
            current=node_result.execution_record.execution_id,
        )
        return support.run_attempt(
            self.context,
            review,
            table,
            [self.a.history_entry(), history_item(node_result, materials)],
            execution_id=C_ID,
            started_at="2026-12-31T10:05:00Z",
            source=self.source,
        )

    def test_legal_replacement_chain_still_duplicates_the_new_tail(self):
        attempt = self._duplicate_of_node(
            self.b.result, self.b.history_entry()["materials"]
        )
        self.assertEqual(attempt.result.execution_record.decision, "duplicate")
        self.assertEqual(attempt.result.execution_record.previous_execution_id, B_ID)

    def test_missing_withdrawal_and_authorization_are_rejected(self):
        raw = copy.deepcopy(self.b.review.raw)
        raw["withdrawals"] = []
        raw.pop("replacementRef", None)
        result, materials = self._rebuild_node(raw, copy.deepcopy(self.b.table))
        attempt = self._duplicate_of_node(result, materials)
        self.assertEqual(attempt.result.execution_record.decision, "rejected")
        self.assertEqual(attempt.result.candidate_vouchers, ())
        self.assertIn("/materials/review/withdrawals", attempt.result.issues[0].path)

    def test_missing_withdrawal_alone_is_rejected(self):
        raw = copy.deepcopy(self.b.review.raw)
        raw["withdrawals"] = []
        result, materials = self._rebuild_node(raw, copy.deepcopy(self.b.table))
        attempt = self._duplicate_of_node(result, materials)
        self.assertEqual(attempt.result.execution_record.decision, "rejected")
        self.assertIn("/materials/review/withdrawals", attempt.result.issues[0].path)

    def test_missing_authorization_alone_is_rejected(self):
        raw = copy.deepcopy(self.b.review.raw)
        raw.pop("replacementRef", None)
        result, materials = self._rebuild_node(raw, copy.deepcopy(self.b.table))
        attempt = self._duplicate_of_node(result, materials)
        self.assertEqual(attempt.result.execution_record.decision, "rejected")
        self.assertIn("/materials/review/replacementRef", attempt.result.issues[0].path)

    def test_authorization_naming_another_fingerprint_is_rejected(self):
        raw = copy.deepcopy(self.b.review.raw)
        table = copy.deepcopy(self.b.table)
        table["replace-a"]["newInputSha256"] = "0" * 64
        raw["replacementRef"]["sha256"] = sha256_hex(table["replace-a"])
        result, materials = self._rebuild_node(raw, table)
        attempt = self._duplicate_of_node(result, materials)
        self.assertEqual(attempt.result.execution_record.decision, "rejected")
        self.assertIn("/materials/review/replacementRef", attempt.result.issues[0].path)

    def test_authorization_before_withdrawal_is_rejected(self):
        raw = copy.deepcopy(self.b.review.raw)
        table = copy.deepcopy(self.b.table)
        table["replace-a"]["authorizedAt"] = "2026-12-31T10:00:30Z"
        raw["replacementRef"]["sha256"] = sha256_hex(table["replace-a"])
        result, materials = self._rebuild_node(raw, table)
        attempt = self._duplicate_of_node(result, materials)
        self.assertEqual(attempt.result.execution_record.decision, "rejected")
        self.assertIn("/materials/review/replacementRef", attempt.result.issues[0].path)

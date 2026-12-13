"""EFS-06 profit-close: duplicate, conflict, replacement and CLI boundaries."""

import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests import test_profit_close_support as support

pc = support.pc
mer = support.mer

A_ID = "00000000-0000-4000-8000-0000000000a1"
B_ID = "00000000-0000-4000-8000-0000000000a2"
C_ID = "00000000-0000-4000-8000-0000000000a3"

EXAMPLE_BUNDLE = os.path.join(
    support.ROOT,
    "skills",
    "enterprise-month-end",
    "references",
    "profit_close_example_bundle.json",
)

DIRECTORY_FILES = {
    "binding": "workspace-binding.json",
    "company": "company.json",
    "policy": "accounting-policy.json",
    "chart": "chart-of-accounts.json",
    "period": "accounting-period.json",
    "source": "profit-close-source.json",
    "classification": "profit-close-classification.json",
    "review": "review.json",
    "reviewEvidence": "review-evidence.json",
    "history": "history.json",
}


class DecisionTest(unittest.TestCase):
    def setUp(self):
        self.context = support.make_context()
        self.a = support.initial_attempt(
            self.context, execution_id=A_ID, started_at="2026-12-31T10:00:00Z"
        )

    def _changed_context(self, amount="1100.00"):
        balances = copy.deepcopy(support.default_balances())
        for item in balances:
            if item["accountCode"] == "6001":
                item["amount"] = amount
            elif item["accountCode"] == "1001":
                item["amount"] = amount
        return support.make_context(balances=balances)

    def _replace_attempt(self):
        context = self._changed_context()
        new_input = pc.input_fingerprint(
            context.binding,
            context.company,
            context.policy,
            context.chart,
            context.period,
            context.source,
        )
        withdrawal = support.withdrawal_object(
            context, A_ID, "2026-12-31T10:00:30Z"
        )
        replacement = support.replacement_object(
            context,
            A_ID,
            new_input,
            "withdraw-a",
            withdrawal,
            "2026-12-31T10:00:40Z",
        )
        review, table = support.build_review(
            context,
            results=[self.a.result],
            as_of="2026-12-31T10:01:00Z",
            valid_until="2026-12-31T10:01:01Z",
            current=None,
            withdrawals=[(A_ID, withdrawal, "withdraw-a")],
            replacement=("replacement-a", replacement),
        )
        b = support.run_attempt(
            context,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:01:00Z",
        )
        return context, withdrawal, b

    def test_first_attempt_is_new_with_a_complete_result(self):
        record = self.a.result.execution_record
        self.assertEqual(record.decision, "new")
        self.assertIsNone(record.previous_execution_id)
        self.assertEqual(record.status, "success")
        self.assertEqual(record.module, pc.MODULE)
        self.assertEqual(record.module_version, pc.MODULE_VERSION)
        self.assertEqual(
            [entry["role"] for entry in record.evidence],
            ["chart", "company", "period", "policy", "review", "source"],
        )
        self.assertEqual(record.business_id, support.business_of(self.context))
        self.assertEqual(len(record.input_sha256), 64)
        self.assertEqual(len(record.output_sha256), 64)

    def test_same_input_is_duplicate_without_new_candidates(self):
        review, table = support.build_review(
            self.context,
            results=[self.a.result],
            as_of="2026-12-31T10:00:01Z",
            valid_until="2026-12-31T10:00:02Z",
            current=A_ID,
        )
        b = support.run_attempt(
            self.context,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:00:01Z",
        )
        record = b.result.execution_record
        self.assertEqual(record.decision, "duplicate")
        self.assertEqual(record.previous_execution_id, A_ID)
        self.assertEqual(record.status, "success")
        self.assertEqual(b.result.details, ())
        self.assertEqual(b.result.candidate_vouchers, ())
        self.assertIsNone(b.verification)
        self.assertEqual(
            record.input_sha256, self.a.result.execution_record.input_sha256
        )

    def test_changed_input_without_authorization_is_conflict(self):
        context = self._changed_context()
        review, table = support.build_review(
            context,
            results=[self.a.result],
            as_of="2026-12-31T10:00:01Z",
            valid_until="2026-12-31T10:00:02Z",
            current=A_ID,
        )
        b = support.run_attempt(
            context,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:00:01Z",
        )
        record = b.result.execution_record
        self.assertEqual(record.decision, "conflict")
        self.assertEqual(record.status, "blocked")
        self.assertEqual(record.previous_execution_id, A_ID)
        self.assertEqual(b.result.candidate_vouchers, ())
        self.assertIsNone(b.verification)

    def test_authorized_replacement_uses_the_new_source(self):
        context, _withdrawal, b = self._replace_attempt()
        record = b.result.execution_record
        self.assertEqual(record.decision, "replace")
        self.assertEqual(record.previous_execution_id, A_ID)
        self.assertEqual(record.status, "success")
        self.assertEqual(len(b.result.candidate_vouchers), 5)
        amounts = {
            entry.amount
            for voucher in b.result.candidate_vouchers
            if voucher.slot == "6001"
            for entry in voucher.entries
        }
        self.assertEqual(amounts, {"1100.00"})
        self.assertEqual(b.verification.profit_net_change, "800.00")
        self.assertNotEqual(
            record.input_sha256, self.a.result.execution_record.input_sha256
        )

    def test_duplicate_of_replacement_retains_withdrawal(self):
        context, withdrawal, b = self._replace_attempt()
        review, table = support.build_review(
            context,
            results=[self.a.result, b.result],
            as_of="2026-12-31T10:02:00Z",
            valid_until="2026-12-31T10:02:01Z",
            current=B_ID,
            withdrawals=[(A_ID, withdrawal, "withdraw-a")],
        )
        c = support.run_attempt(
            context,
            review,
            table,
            [self.a.history_entry(), b.history_entry()],
            execution_id=C_ID,
            started_at="2026-12-31T10:02:00Z",
        )
        record = c.result.execution_record
        self.assertEqual(record.decision, "duplicate")
        self.assertEqual(record.previous_execution_id, B_ID)
        self.assertEqual(c.result.candidate_vouchers, ())
        self.assertIsNone(c.verification)

    def test_business_id_is_stable_across_export_batches(self):
        other = support.make_context(
            export_system="other-erp", export_id="trial-balance-2026-12-b"
        )
        self.assertEqual(
            support.business_of(self.context), support.business_of(other)
        )
        self.assertEqual(
            self.context.source.source_id,
            pc.canonical_source_id(self.context.period.period_id),
        )
        self.assertNotEqual(
            pc.input_fingerprint(
                self.context.binding,
                self.context.company,
                self.context.policy,
                self.context.chart,
                self.context.period,
                self.context.source,
            ),
            pc.input_fingerprint(
                other.binding,
                other.company,
                other.policy,
                other.chart,
                other.period,
                other.source,
            ),
        )

    def test_changing_business_source_id_is_rejected(self):
        with self.assertRaises(pc.EfsError) as caught:
            support.make_context(business_source_id="trial-balance-2026-12-b")
        self.assertEqual(caught.exception.code, pc.ISSUE_SOURCE_IDENTITY)

    def test_changing_business_source_namespace_is_rejected(self):
        with self.assertRaises(pc.EfsError) as caught:
            support.make_context(source_system="other-erp")
        self.assertEqual(caught.exception.code, pc.ISSUE_SOURCE_IDENTITY)

    def test_reexported_batch_with_history_does_not_issue_a_second_batch(self):
        other = support.make_context(export_id="trial-balance-2026-12-b")
        review, table = support.build_review(
            other,
            results=[self.a.result],
            as_of="2026-12-31T10:00:01Z",
            valid_until="2026-12-31T10:00:02Z",
            current=A_ID,
        )
        b = support.run_attempt(
            other,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:00:01Z",
        )
        record = b.result.execution_record
        self.assertEqual(record.business_id, support.business_of(self.context))
        self.assertEqual(record.decision, "conflict")
        self.assertEqual(record.status, "blocked")
        self.assertEqual(b.result.candidate_vouchers, ())
        self.assertIsNone(b.verification)

    def test_reexported_batch_and_namespace_with_history_blocks(self):
        other = support.make_context(
            export_system="other-erp", export_id="trial-balance-2026-12-b"
        )
        review, table = support.build_review(
            other,
            results=[self.a.result],
            as_of="2026-12-31T10:00:01Z",
            valid_until="2026-12-31T10:00:02Z",
            current=A_ID,
        )
        b = support.run_attempt(
            other,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:00:01Z",
        )
        record = b.result.execution_record
        self.assertEqual(record.business_id, support.business_of(self.context))
        self.assertEqual(record.decision, "conflict")
        self.assertEqual(record.status, "blocked")
        self.assertEqual(b.result.candidate_vouchers, ())

    def test_posted_same_input_is_duplicate(self):
        posting = support.posting_object(
            self.context,
            A_ID,
            "2026-12-31T10:00:00Z",
            self.a.result.candidate_vouchers,
        )
        review, table = support.build_review(
            self.context,
            results=[self.a.result],
            as_of="2026-12-31T10:00:02Z",
            valid_until="2026-12-31T10:00:03Z",
            current=A_ID,
            financial_status="posted",
            posting=posting,
        )
        b = support.run_attempt(
            self.context,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:00:02Z",
        )
        self.assertEqual(b.result.execution_record.decision, "duplicate")
        self.assertEqual(b.result.execution_record.status, "success")
        self.assertEqual(b.result.candidate_vouchers, ())

    def test_posted_change_is_conflict(self):
        posting = support.posting_object(
            self.context,
            A_ID,
            "2026-12-31T10:00:00Z",
            self.a.result.candidate_vouchers,
        )
        context = self._changed_context()
        review, table = support.build_review(
            context,
            results=[self.a.result],
            as_of="2026-12-31T10:00:02Z",
            valid_until="2026-12-31T10:00:03Z",
            current=A_ID,
            financial_status="posted",
            posting=posting,
        )
        b = support.run_attempt(
            context,
            review,
            table,
            [self.a.history_entry()],
            execution_id=B_ID,
            started_at="2026-12-31T10:00:02Z",
        )
        record = b.result.execution_record
        self.assertEqual(record.business_id, support.business_of(self.context))
        self.assertEqual(record.decision, "conflict")
        self.assertEqual(record.status, "blocked")
        self.assertEqual(b.result.candidate_vouchers, ())

    def test_history_incomplete_is_rejected_blocked(self):
        review, table = support.build_review(
            self.context,
            results=[],
            as_of="2026-12-31T10:00:02Z",
            valid_until="2026-12-31T10:00:03Z",
            history_complete=False,
        )
        b = support.run_attempt(
            self.context,
            review,
            table,
            [],
            execution_id=B_ID,
            started_at="2026-12-31T10:00:02Z",
        )
        self.assertEqual(b.result.execution_record.decision, "rejected")
        self.assertEqual(b.result.execution_record.status, "blocked")
        self.assertEqual(b.result.candidate_vouchers, ())
        self.assertEqual(
            [issue.code for issue in b.result.issues], ["EFS_HISTORY_INCOMPLETE"]
        )

    def test_closed_period_blocks(self):
        context = support.make_context(period_status="closed")
        b = support.initial_attempt(context, execution_id=B_ID)
        self.assertEqual(b.result.execution_record.decision, "new")
        self.assertEqual(b.result.execution_record.status, "blocked")
        self.assertEqual(b.result.candidate_vouchers, ())
        self.assertEqual(
            [issue.code for issue in b.result.issues], ["EFS_PERIOD_CLOSED"]
        )

    def test_missing_review_is_entry_rejected(self):
        with self.assertRaises(pc.EfsError) as caught:
            pc.evaluate(
                self.context.binding,
                self.context.company,
                self.context.policy,
                self.context.chart,
                self.context.period,
                self.context.source,
                self.context.classification,
                None,
                self.a.table,
                [],
                B_ID,
                "2026-12-31T10:00:01Z",
            )
        self.assertEqual(caught.exception.code, "EFS_INPUT_REQUIRED")

    def test_missing_history_is_entry_rejected(self):
        with self.assertRaises(pc.EfsError) as caught:
            pc.evaluate(
                self.context.binding,
                self.context.company,
                self.context.policy,
                self.context.chart,
                self.context.period,
                self.context.source,
                self.context.classification,
                self.a.review,
                self.a.table,
                None,
                B_ID,
                "2026-12-31T10:00:01Z",
            )
        self.assertEqual(caught.exception.code, "EFS_INPUT_REQUIRED")

    def test_history_source_is_parsed_with_the_module_source(self):
        entry = self.a.history_entry()
        del entry["materials"]["source"]["confirmation"]
        with self.assertRaises(pc.EfsError) as caught:
            support.run_attempt(
                self.context,
                self.a.review,
                self.a.table,
                [entry],
                execution_id=B_ID,
                started_at="2026-12-31T10:00:01Z",
            )
        self.assertEqual(caught.exception.code, "EFS_STRUCT_MISSING_FIELD")

    def test_result_round_trips_through_the_strict_parser(self):
        parsed = mer.parse_month_end_result(self.a.result.to_dict())
        self.assertEqual(parsed.to_dict(), self.a.result.to_dict())

    def test_candidate_is_candidate_only(self):
        for voucher in self.a.result.candidate_vouchers:
            data = voucher.to_dict()
            self.assertEqual(data["status"], "candidate")
            for forbidden in ("voucherNumber", "postedAt", "ledgerEntryId"):
                self.assertNotIn(forbidden, data)
        self.assertEqual(self.a.result.execution_record.status, "success")


class CliTest(unittest.TestCase):
    def _run(self, *args):
        return subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-S",
                os.path.join(support.SCRIPTS, "profit_close.py"),
                *args,
            ],
            cwd=support.ROOT,
            capture_output=True,
            text=True,
        )

    def test_example_bundle_cli_succeeds(self):
        completed = self._run("--example")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(
            payload["monthEndResult"]["executionRecord"]["status"], "success"
        )
        self.assertTrue(payload["balanceVerification"]["balanced"])
        self.assertEqual(
            payload["balanceVerification"]["profitNetChange"], "700.00"
        )

    def test_evaluate_directory_cli_succeeds(self):
        with open(EXAMPLE_BUNDLE, "r", encoding="utf-8") as handle:
            bundle = json.load(handle)
        temporary = tempfile.mkdtemp(prefix="efs06-profit-close-dir-")
        self.addCleanup(shutil.rmtree, temporary)
        for key, name in DIRECTORY_FILES.items():
            with open(os.path.join(temporary, name), "w", encoding="utf-8") as handle:
                json.dump(bundle[key], handle, ensure_ascii=False)
        completed = self._run("--evaluate", temporary)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(
            payload["monthEndResult"]["executionRecord"]["decision"], "new"
        )
        self.assertEqual(len(payload["monthEndResult"]["candidateVouchers"]), 5)

    def test_bundle_cli_succeeds(self):
        completed = self._run("--bundle", EXAMPLE_BUNDLE)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(
            payload["balanceVerification"]["profitNetChange"], "700.00"
        )

    def test_blocked_bundle_cli_returns_four(self):
        with open(EXAMPLE_BUNDLE, "r", encoding="utf-8") as handle:
            bundle = json.load(handle)
        bundle["source"]["confirmation"]["confirmed"] = False
        temporary = tempfile.mkdtemp(prefix="efs06-profit-close-blocked-")
        self.addCleanup(shutil.rmtree, temporary)
        path = os.path.join(temporary, "bundle.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(bundle, handle, ensure_ascii=False)
        completed = self._run("--bundle", path)
        self.assertEqual(completed.returncode, 4, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(
            payload["monthEndResult"]["executionRecord"]["status"], "blocked"
        )
        self.assertEqual(
            [issue["code"] for issue in payload["monthEndResult"]["issues"]],
            [pc.ISSUE_UNCONFIRMED],
        )
        self.assertNotIn("balanceVerification", payload)

    def test_missing_directory_cli_returns_two(self):
        missing = os.path.join(
            tempfile.gettempdir(), "efs06-profit-close-missing-directory"
        )
        self.assertFalse(os.path.exists(missing))
        completed = self._run("--evaluate", missing)
        self.assertEqual(completed.returncode, 2)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["decision"], "rejected")
        self.assertEqual(payload["error"]["code"], "EFS_FILE_MISSING")


if __name__ == "__main__":
    unittest.main()

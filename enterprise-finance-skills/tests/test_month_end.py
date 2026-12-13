"""B11, B12 and B06: bundle consistency, result states and blocked contexts."""

import copy
import dataclasses
import json
import os
import shutil
import tempfile
import unittest

from tests import support
from efs_core.contexts import AccountingPeriod
from efs_core.errors import EfsError
from efs_core.execution import ExecutionRecord


def copy_examples():
    temporary = tempfile.mkdtemp(prefix="efs01-bundle-")
    destination = os.path.join(temporary, "examples")
    shutil.copytree(support.EXAMPLES, destination)
    return temporary, destination


def rewrite(directory, name, mutate):
    path = os.path.join(directory, name)
    with open(path, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    mutate(data)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)


def write_materials(directory, context, result, review, table, history_raw, source=None):
    os.makedirs(directory, exist_ok=True)
    source = source or context.source
    files = {
        "workspace-binding.json": context.binding.to_dict(),
        "company.json": context.company.to_dict(),
        "accounting-policy.json": context.policy.to_dict(),
        "chart-of-accounts.json": context.chart.to_dict(),
        "accounting-period.json": context.period.to_dict(),
        "source.json": source.to_dict(),
        "review.json": review.raw,
        "review-evidence.json": table,
        "history.json": history_raw,
        "execution-record.json": result.execution_record.to_dict(),
        "month-end-result.json": result.to_dict(),
    }
    if result.candidate_vouchers:
        files["voucher.json"] = result.candidate_vouchers[0].to_dict()
    for name, data in files.items():
        with open(os.path.join(directory, name), "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)


class VerifyBundleTest(unittest.TestCase):
    def setUp(self):
        self.context = support.base_context()

    def test_frozen_example_bundle_verifies(self):
        summary = support.mer.verify_bundle_dir(support.EXAMPLES)
        self.assertEqual(summary["status"], "success")
        self.assertEqual(summary["decision"], "new")
        self.assertEqual(summary["businessId"], support.business_of(self.context))
        self.assertEqual(summary["evidence"], 6)
        self.assertEqual(summary["history"], 0)

    def test_swapped_evidence_digests_are_rejected(self):
        temporary, directory = copy_examples()
        self.addCleanup(shutil.rmtree, temporary)

        def mutate(data):
            entries = data["evidence"]
            entries[0]["sha256"], entries[2]["sha256"] = (
                entries[2]["sha256"],
                entries[0]["sha256"],
            )

        rewrite(directory, "execution-record.json", mutate)
        rewrite(directory, "month-end-result.json", lambda data: mutate(data["executionRecord"]))
        with self.assertRaises(EfsError) as caught:
            support.mer.verify_bundle_dir(directory)
        self.assertEqual(caught.exception.code, "EFS_EVIDENCE_MISMATCH")

    def test_changed_amount_breaks_the_output_digest(self):
        temporary, directory = copy_examples()
        self.addCleanup(shutil.rmtree, temporary)

        def mutate(data):
            for entry in data["entries"]:
                entry["amount"] = "10.02"

        rewrite(directory, "voucher.json", mutate)
        rewrite(
            directory,
            "month-end-result.json",
            lambda data: mutate(data["candidateVouchers"][0]),
        )
        with self.assertRaises(EfsError) as caught:
            support.mer.verify_bundle_dir(directory)
        self.assertEqual(caught.exception.code, "EFS_DIGEST_MISMATCH")

    def test_reversed_timestamps_are_rejected(self):
        temporary, directory = copy_examples()
        self.addCleanup(shutil.rmtree, temporary)

        def mutate(data):
            data["startedAt"] = "2026-12-31T10:00:01Z"
            data["finishedAt"] = "2026-12-31T10:00:00Z"

        rewrite(directory, "execution-record.json", mutate)
        rewrite(directory, "month-end-result.json", lambda data: mutate(data["executionRecord"]))
        with self.assertRaises(EfsError) as caught:
            support.mer.verify_bundle_dir(directory)
        self.assertEqual(caught.exception.code, "EFS_VALUE_TIMESTAMP")

    def test_standalone_and_embedded_mismatch_is_rejected(self):
        temporary, directory = copy_examples()
        self.addCleanup(shutil.rmtree, temporary)
        rewrite(directory, "voucher.json", lambda data: data.update({"summary": "另一个摘要"}))
        with self.assertRaises(EfsError) as caught:
            support.mer.verify_bundle_dir(directory)
        self.assertEqual(caught.exception.code, "EFS_RESULT_INCONSISTENT")

    def test_missing_material_is_rejected(self):
        temporary, directory = copy_examples()
        self.addCleanup(shutil.rmtree, temporary)
        os.remove(os.path.join(directory, "history.json"))
        with self.assertRaises(EfsError) as caught:
            support.mer.verify_bundle_dir(directory)
        self.assertEqual(caught.exception.code, "EFS_FILE_MISSING")

    def test_recorded_decision_that_does_not_follow_is_rejected(self):
        temporary, directory = copy_examples()
        self.addCleanup(shutil.rmtree, temporary)

        result_path = os.path.join(directory, "month-end-result.json")
        record_path = os.path.join(directory, "execution-record.json")
        with open(result_path, "r", encoding="utf-8") as handle:
            result = json.load(handle)
        record = result["executionRecord"]
        record["decision"] = "duplicate"
        record["previousExecutionId"] = "00000000-0000-4000-8000-0000000000ff"
        with open(result_path, "w", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2)
        with open(record_path, "w", encoding="utf-8") as handle:
            json.dump(record, handle, ensure_ascii=False, indent=2)
        with self.assertRaises(EfsError) as caught:
            support.mer.verify_bundle_dir(directory)
        self.assertEqual(caught.exception.code, "EFS_DECISION_INVALID")


class HistoricalBundleTest(unittest.TestCase):
    def test_duplicate_bundle_verifies_without_candidates(self):
        context = support.base_context()
        first = support.initial_attempt(
            context, execution_id="00000000-0000-4000-8000-0000000000a1"
        )
        review, table = support.build_review(
            context,
            results=[first.result],
            as_of="2026-12-31T10:00:01Z",
            valid_until="2026-12-31T10:00:02Z",
            current="00000000-0000-4000-8000-0000000000a1",
        )
        duplicate = support.run_attempt(
            context,
            review,
            table,
            [first.history_entry()],
            execution_id="00000000-0000-4000-8000-0000000000a2",
            started_at="2026-12-31T10:00:01Z",
        )
        self.assertEqual(duplicate.result.execution_record.decision, "duplicate")
        temporary = tempfile.mkdtemp(prefix="efs01-duplicate-")
        self.addCleanup(shutil.rmtree, temporary)
        write_materials(
            temporary,
            context,
            duplicate.result,
            review,
            table,
            [first.history_entry()],
        )
        summary = support.mer.verify_bundle_dir(temporary)
        self.assertEqual(summary["decision"], "duplicate")
        self.assertEqual(summary["history"], 1)

        # The same materials keep working after moving to another absolute path.
        moved_parent = tempfile.mkdtemp(prefix="efs01-moved-")
        self.addCleanup(shutil.rmtree, moved_parent)
        moved = os.path.join(moved_parent, "materials")
        shutil.copytree(temporary, moved)
        moved_summary = support.mer.verify_bundle_dir(moved)
        self.assertEqual(moved_summary["decision"], "duplicate")

        result_path = os.path.join(temporary, "month-end-result.json")
        record_path = os.path.join(temporary, "execution-record.json")
        with open(result_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        data["executionRecord"]["decision"] = "new"
        data["executionRecord"].pop("previousExecutionId", None)
        with open(result_path, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        with open(record_path, "w", encoding="utf-8") as handle:
            json.dump(data["executionRecord"], handle, ensure_ascii=False, indent=2)
        with self.assertRaises(EfsError) as caught:
            support.mer.verify_bundle_dir(temporary)
        self.assertEqual(caught.exception.code, "EFS_DECISION_INVALID")


class ResultStateTest(unittest.TestCase):
    def setUp(self):
        self.data = support.load_raw("month-end-result.json")

    def parse(self, data):
        return support.mer.parse_month_end_result(data)

    def test_blocked_result_must_not_carry_candidates(self):
        data = copy.deepcopy(self.data)
        data["executionRecord"]["status"] = "blocked"
        data["issues"] = [
            {"code": "BLOCKED", "severity": "blocking", "path": "/source", "message": "阻断"}
        ]
        with self.assertRaises(EfsError) as caught:
            self.parse(data)
        self.assertEqual(caught.exception.code, "EFS_STATUS_INCONSISTENT")

    def test_dangling_detail_slot_is_rejected(self):
        data = copy.deepcopy(self.data)
        data["details"][0]["slot"] = "other"
        with self.assertRaises(EfsError) as caught:
            self.parse(data)
        self.assertEqual(caught.exception.code, "EFS_RESULT_INCONSISTENT")

    def test_status_and_issue_severity_must_agree(self):
        data = copy.deepcopy(self.data)
        data["executionRecord"]["status"] = "warning"
        with self.assertRaises(EfsError) as caught:
            self.parse(data)
        self.assertEqual(caught.exception.code, "EFS_STATUS_INCONSISTENT")

    def test_candidate_without_detail_is_rejected(self):
        data = copy.deepcopy(self.data)
        data["details"][0].pop("slot")
        with self.assertRaises(EfsError) as caught:
            self.parse(data)
        self.assertEqual(caught.exception.code, "EFS_RESULT_INCONSISTENT")

    def test_issue_detail_reference_must_resolve(self):
        data = copy.deepcopy(self.data)
        data["issues"] = [
            {
                "code": "REVIEW_REQUIRED",
                "severity": "warning",
                "path": "/details/0",
                "message": "复核",
                "detailId": "missing",
            }
        ]
        with self.assertRaises(EfsError) as caught:
            self.parse(data)
        self.assertEqual(caught.exception.code, "EFS_RESULT_INCONSISTENT")

    def test_warning_result_is_valid(self):
        parsed = support.with_warning(support.mer.parse_month_end_result(self.data))
        self.assertEqual(parsed.execution_record.status, "warning")
        self.assertEqual(len(parsed.issues), 1)


class BlockedContextTest(unittest.TestCase):
    def setUp(self):
        self.context = support.base_context()

    def run_with(self, source=None, chart=None, period=None):
        review, table = support.build_review(self.context, results=())
        context = support.Context(
            self.context.binding,
            self.context.company,
            self.context.policy,
            chart or self.context.chart,
            period or self.context.period,
            source or self.context.source,
        )
        return support.run_attempt(context, review, table, [])

    def assert_blocked(self, attempt, code):
        record = attempt.result.execution_record
        self.assertEqual(record.decision, "new")
        self.assertEqual(record.status, "blocked")
        self.assertEqual(attempt.result.candidate_vouchers, ())
        self.assertEqual(attempt.result.issues[0].code, code)

    def test_unknown_account_blocks_the_attempt(self):
        source = support.replace_source(self.context, debitCode="999")
        self.assert_blocked(self.run_with(source=source), "EFS_ACCOUNT_UNKNOWN")

    def test_disabled_and_not_postable_accounts_block(self):
        for flag, code in (("enabled", "EFS_ACCOUNT_DISABLED"), ("postable", "EFS_ACCOUNT_NOT_POSTABLE")):
            data = self.context.chart.to_dict()
            data["accounts"][0][flag] = False
            chart = type(self.context.chart).from_mapping(data)
            self.assert_blocked(self.run_with(chart=chart), code)

    def test_closed_period_cannot_generate_candidates(self):
        data = self.context.period.to_dict()
        data["status"] = "closed"
        period = AccountingPeriod.from_mapping(data)
        self.assert_blocked(self.run_with(period=period), "EFS_PERIOD_CLOSED")

    def test_context_company_changes_are_rejected_at_entry(self):
        data = self.context.chart.to_dict()
        data["companyId"] = "demo-02"
        chart = type(self.context.chart).from_mapping(data)
        review, table = support.build_review(self.context, results=())
        with self.assertRaises(EfsError):
            support.run_attempt(
                support.Context(
                    self.context.binding,
                    self.context.company,
                    self.context.policy,
                    chart,
                    self.context.period,
                    self.context.source,
                ),
                review,
                table,
                [],
            )


class RecordIdentityTest(unittest.TestCase):
    def test_execution_record_ledger_change_is_detected(self):
        context = support.base_context()
        result = support.mer.parse_month_end_result(support.load_raw("month-end-result.json"))
        record = copy.deepcopy(result.execution_record.to_dict())
        record["ledgerId"] = "ledger-002"
        changed = dataclasses.replace(
            result, execution_record=ExecutionRecord.from_mapping(record)
        )
        with self.assertRaises(EfsError):
            support.mer.validate_result_against_context(
                changed,
                context.binding,
                context.company,
                context.policy,
                context.chart,
                context.period,
                context.source,
                support.business_of(context),
            )

"""EFS-06 profit-close: closing computation and balance-change verification."""

import copy
import unittest

from tests import test_profit_close_support as support

pc = support.pc

A_ID = "00000000-0000-4000-8000-0000000000a1"
B_ID = "00000000-0000-4000-8000-0000000000a2"


def _fraction_digits(text):
    return 0 if "." not in text else len(text.split(".", 1)[1])


class ComputationTest(unittest.TestCase):
    def setUp(self):
        self.context = support.make_context()
        self.attempt = support.initial_attempt(self.context, execution_id=A_ID)
        self.result = self.attempt.result
        self.verification = self.attempt.verification
        self.assertEqual(self.result.execution_record.status, "success")

    def test_new_attempt_is_success_with_one_candidate_per_non_zero_loss_account(self):
        record = self.result.execution_record
        self.assertEqual(record.decision, "new")
        self.assertIsNone(record.previous_execution_id)
        self.assertEqual(len(self.result.candidate_vouchers), 5)
        self.assertEqual(
            {voucher.slot for voucher in self.result.candidate_vouchers},
            {"6001", "6051", "6401", "6601", "6602"},
        )
        self.assertEqual(len(self.result.details), 5)
        self.assertIsNotNone(self.verification)

    def test_balance_verification_zeroes_every_loss_account_and_strictly_balances(self):
        lines = {line.account_code: line for line in self.verification.lines}
        self.assertEqual(set(lines), {"6001", "6051", "6401", "6601", "6602"})
        balances = {
            balance.account_code: balance for balance in self.context.source.balances
        }
        for code, line in lines.items():
            self.assertEqual(line.resulting_balance, "0.00")
            self.assertEqual(line.closing_amount, line.balance_amount)
            self.assertEqual(line.closing_amount, balances[code].amount_text)
            expected_closing = (
                "credit" if balances[code].side == "debit" else "debit"
            )
            self.assertEqual(line.closing_entry_side, expected_closing)
            self.assertEqual(line.profit_entry_side, balances[code].side)
            self.assertFalse(line.abnormal)
        self.assertTrue(self.verification.balanced)
        self.assertEqual(
            self.verification.total_debit, self.verification.total_credit
        )
        self.assertEqual(self.verification.total_debit, "1800.00")
        self.assertEqual(self.verification.profit_debit, "550.00")
        self.assertEqual(self.verification.profit_credit, "1250.00")
        self.assertEqual(self.verification.profit_net_change, "700.00")

    def test_each_candidate_is_exactly_balanced_and_closes_its_account(self):
        balances = {
            balance.account_code: balance for balance in self.context.source.balances
        }
        for voucher in self.result.candidate_vouchers:
            self.assertEqual(len(voucher.entries), 2)
            account_entries = [
                entry
                for entry in voucher.entries
                if entry.account_code == voucher.slot
            ]
            profit_entries = [
                entry
                for entry in voucher.entries
                if entry.account_code == self.context.classification.profit_account_code
            ]
            self.assertEqual(len(account_entries), 1)
            self.assertEqual(len(profit_entries), 1)
            account_entry = account_entries[0]
            profit_entry = profit_entries[0]
            balance = balances[voucher.slot]
            self.assertEqual(account_entry.amount, balance.amount_text)
            self.assertEqual(
                account_entry.side,
                "credit" if balance.side == "debit" else "debit",
            )
            self.assertEqual(profit_entry.side, balance.side)
            debit = sum(
                (
                    pc.parse_amount_text(entry.amount, "/")
                    for entry in voucher.entries
                    if entry.side == "debit"
                ),
                0,
            )
            credit = sum(
                (
                    pc.parse_amount_text(entry.amount, "/")
                    for entry in voucher.entries
                    if entry.side == "credit"
                ),
                0,
            )
            self.assertEqual(debit, credit)

    def test_details_match_candidates_and_use_the_policy_scale(self):
        detail_slots = {detail.slot for detail in self.result.details}
        candidate_slots = {voucher.slot for voucher in self.result.candidate_vouchers}
        self.assertEqual(detail_slots, candidate_slots)
        for detail in self.result.details:
            self.assertEqual(detail.rounding_delta, "0")
            self.assertEqual(_fraction_digits(detail.amount), 2)

    def test_source_material_is_not_modified_by_the_attempt(self):
        source_before = copy.deepcopy(self.context.source.to_dict())
        classification_before = copy.deepcopy(self.context.classification.to_dict())
        support.initial_attempt(self.context, execution_id=B_ID)
        self.assertEqual(source_before, self.context.source.to_dict())
        self.assertEqual(classification_before, self.context.classification.to_dict())

    def test_zero_balance_produces_no_entry(self):
        balances = copy.deepcopy(support.default_balances())
        for item in balances:
            if item["accountCode"] == "6602":
                item["amount"] = "0.00"
            elif item["accountCode"] == "1001":
                item["amount"] = "1050.00"
        attempt = support.initial_attempt(
            support.make_context(balances=balances), execution_id=A_ID
        )
        self.assertEqual(attempt.result.execution_record.status, "success")
        slots = {voucher.slot for voucher in attempt.result.candidate_vouchers}
        self.assertEqual(slots, {"6001", "6051", "6401", "6601"})
        self.assertEqual(
            {detail.slot for detail in attempt.result.details}, slots
        )
        self.assertEqual(
            {line.account_code for line in attempt.verification.lines}, slots
        )

    def test_all_zero_loss_balances_produce_no_candidates(self):
        balances = copy.deepcopy(support.default_balances())
        for item in balances:
            if item["accountCode"].startswith("6"):
                item["amount"] = "0.00"
            elif item["accountCode"] == "1001":
                item["amount"] = "300.00"
        attempt = support.initial_attempt(
            support.make_context(balances=balances), execution_id=A_ID
        )
        self.assertEqual(attempt.result.execution_record.status, "success")
        self.assertEqual(attempt.result.candidate_vouchers, ())
        self.assertEqual(attempt.result.details, ())
        self.assertEqual(attempt.verification.lines, ())
        self.assertEqual(attempt.verification.total_debit, "0.00")
        self.assertEqual(attempt.verification.profit_net_change, "0.00")
        self.assertTrue(attempt.verification.balanced)

    def test_integer_balance_is_normalized_without_rounding(self):
        balances = copy.deepcopy(support.default_balances())
        for item in balances:
            if item["accountCode"] == "6001":
                item["amount"] = "1000"
        attempt = support.initial_attempt(
            support.make_context(balances=balances), execution_id=A_ID
        )
        detail = next(
            detail
            for detail in attempt.result.details
            if detail.detail_id == "d-6001"
        )
        self.assertEqual(detail.raw_amount, "1000")
        self.assertEqual(detail.amount, "1000.00")
        self.assertEqual(detail.rounding_delta, "0")
        self.assertEqual(attempt.verification.profit_net_change, "700.00")

    def test_policy_scale_three_is_respected(self):
        attempt = support.initial_attempt(
            support.make_context(policy_scale=3), execution_id=A_ID
        )
        for voucher in attempt.result.candidate_vouchers:
            for entry in voucher.entries:
                self.assertEqual(_fraction_digits(entry.amount), 3)
        self.assertEqual(attempt.verification.total_debit, "1800.000")
        self.assertEqual(attempt.verification.profit_net_change, "700.000")

    def test_zero_net_profit_still_closes_each_account(self):
        balances = [
            {"accountCode": "6001", "side": "credit", "amount": "500.00"},
            {"accountCode": "6051", "side": "credit", "amount": "50.00"},
            {"accountCode": "6401", "side": "debit", "amount": "400.00"},
            {"accountCode": "6601", "side": "debit", "amount": "100.00"},
            {"accountCode": "6602", "side": "debit", "amount": "50.00"},
        ]
        attempt = support.initial_attempt(
            support.make_context(balances=balances), execution_id=A_ID
        )
        self.assertEqual(attempt.result.execution_record.status, "success")
        self.assertEqual(len(attempt.result.candidate_vouchers), 5)
        self.assertEqual(attempt.verification.profit_net_change, "0.00")
        self.assertEqual(
            attempt.verification.profit_debit, attempt.verification.profit_credit
        )
        self.assertTrue(attempt.verification.balanced)

    def test_loss_scenario_reports_negative_net_change(self):
        balances = [
            {"accountCode": "4103", "side": "credit", "amount": "300.00"},
            {"accountCode": "6001", "side": "credit", "amount": "100.00"},
            {"accountCode": "6401", "side": "debit", "amount": "400.00"},
        ]
        attempt = support.initial_attempt(
            support.make_context(balances=balances), execution_id=A_ID
        )
        self.assertEqual(attempt.result.execution_record.status, "success")
        self.assertEqual(len(attempt.result.candidate_vouchers), 2)
        self.assertEqual(attempt.verification.profit_net_change, "-300.00")
        self.assertEqual(attempt.verification.profit_debit, "400.00")
        self.assertEqual(attempt.verification.profit_credit, "100.00")
        self.assertTrue(attempt.verification.balanced)

    def test_balance_sheet_balance_is_not_closed(self):
        self.assertIn(
            "4103",
            {balance.account_code for balance in self.context.source.balances},
        )
        self.assertNotIn(
            "4103", {voucher.slot for voucher in self.result.candidate_vouchers}
        )
        self.assertNotIn(
            "4103", {line.account_code for line in self.verification.lines}
        )

    def test_verification_separates_input_and_candidate_balance(self):
        verification = self.verification
        self.assertTrue(verification.trial_balance_balanced)
        self.assertEqual(verification.trial_balance_debit, "1550.00")
        self.assertEqual(verification.trial_balance_credit, "1550.00")
        self.assertTrue(verification.balanced)
        self.assertEqual(verification.total_debit, "1800.00")
        self.assertEqual(verification.total_credit, "1800.00")
        self.assertNotEqual(
            verification.trial_balance_debit, verification.total_debit
        )


class AbnormalDirectionTest(unittest.TestCase):
    def test_abnormal_revenue_mirror_closes_and_reduces_profit(self):
        balances = copy.deepcopy(support.default_balances())
        for item in balances:
            if item["accountCode"] == "6051":
                item["side"] = "debit"
            elif item["accountCode"] == "4103":
                item["amount"] = "800.00"
        attempt = support.initial_attempt(
            support.make_context(balances=balances), execution_id=A_ID
        )
        self.assertEqual(attempt.result.execution_record.status, "success")
        line = next(
            line
            for line in attempt.verification.lines
            if line.account_code == "6051"
        )
        self.assertTrue(line.abnormal)
        self.assertEqual(line.balance_side, "debit")
        self.assertEqual(line.closing_entry_side, "credit")
        self.assertEqual(line.profit_entry_side, "debit")
        self.assertEqual(line.resulting_balance, "0.00")
        self.assertEqual(attempt.verification.profit_net_change, "200.00")
        self.assertEqual(attempt.verification.profit_debit, "800.00")
        self.assertEqual(attempt.verification.profit_credit, "1000.00")
        self.assertTrue(attempt.verification.balanced)

    def test_abnormal_expense_mirror_closes_and_increases_profit(self):
        balances = copy.deepcopy(support.default_balances())
        for item in balances:
            if item["accountCode"] == "6601":
                item["side"] = "credit"
            elif item["accountCode"] == "1001":
                item["amount"] = "1200.00"
        attempt = support.initial_attempt(
            support.make_context(balances=balances), execution_id=A_ID
        )
        self.assertEqual(attempt.result.execution_record.status, "success")
        line = next(
            line
            for line in attempt.verification.lines
            if line.account_code == "6601"
        )
        self.assertTrue(line.abnormal)
        self.assertEqual(line.balance_side, "credit")
        self.assertEqual(line.closing_entry_side, "debit")
        self.assertEqual(line.profit_entry_side, "credit")
        self.assertEqual(attempt.verification.profit_net_change, "900.00")
        self.assertEqual(attempt.verification.profit_debit, "450.00")
        self.assertEqual(attempt.verification.profit_credit, "1350.00")
        self.assertTrue(attempt.verification.balanced)

    def test_abnormal_direction_without_definition_blocks(self):
        balances = copy.deepcopy(support.default_balances())
        for item in balances:
            if item["accountCode"] == "6051":
                item["side"] = "debit"
            elif item["accountCode"] == "4103":
                item["amount"] = "800.00"
        classification = support.default_classification_accounts()
        for item in classification:
            if item["code"] == "6051":
                item.pop("abnormalDirection", None)
        attempt = support.initial_attempt(
            support.make_context(
                balances=balances, classification_accounts=classification
            ),
            execution_id=A_ID,
        )
        self.assertEqual(attempt.result.execution_record.status, "blocked")
        self.assertEqual(attempt.result.candidate_vouchers, ())
        self.assertIsNone(attempt.verification)
        self.assertEqual(
            [issue.code for issue in attempt.result.issues],
            [pc.ISSUE_ABNORMAL_UNDEFINED],
        )

    def test_abnormal_direction_explicitly_blocked_blocks(self):
        balances = copy.deepcopy(support.default_balances())
        for item in balances:
            if item["accountCode"] == "6401":
                item["side"] = "credit"
            elif item["accountCode"] == "1001":
                item["amount"] = "1800.00"
        attempt = support.initial_attempt(
            support.make_context(balances=balances), execution_id=A_ID
        )
        self.assertEqual(attempt.result.execution_record.status, "blocked")
        self.assertEqual(attempt.result.candidate_vouchers, ())
        self.assertIsNone(attempt.verification)
        self.assertEqual(
            [issue.code for issue in attempt.result.issues],
            [pc.ISSUE_ABNORMAL_BLOCKED],
        )


class MaterialBoundaryTest(unittest.TestCase):
    def _attempt(self, **overrides):
        context = support.make_context(**overrides)
        return support.initial_attempt(context, execution_id=A_ID)

    def assert_blocked(self, attempt, code):
        self.assertEqual(attempt.result.execution_record.status, "blocked")
        self.assertEqual(attempt.result.candidate_vouchers, ())
        self.assertEqual(attempt.result.details, ())
        self.assertIsNone(attempt.verification)
        self.assertEqual(
            [issue.code for issue in attempt.result.issues], [code]
        )

    def test_unconfirmed_trial_balance_blocks(self):
        self.assert_blocked(self._attempt(confirmed=False), pc.ISSUE_UNCONFIRMED)

    def test_non_external_trial_balance_blocks(self):
        self.assert_blocked(
            self._attempt(external=False), pc.ISSUE_SOURCE_NOT_EXTERNAL
        )

    def test_wrong_material_kind_blocks(self):
        self.assert_blocked(
            self._attempt(material_kind="ledger-export"), pc.ISSUE_SOURCE_KIND
        )

    def test_wrong_origin_blocks(self):
        self.assert_blocked(
            self._attempt(origin="internal"), pc.ISSUE_SOURCE_NOT_EXTERNAL
        )

    def test_confirmation_after_review_as_of_blocks(self):
        self.assert_blocked(
            self._attempt(confirmed_at="2026-12-31T11:00:00Z"),
            pc.ISSUE_CONFIRMATION_TIME,
        )

    def test_tampered_trial_balance_digest_blocks(self):
        self.assert_blocked(
            self._attempt(trial_balance_sha="0" * 64),
            pc.ISSUE_TRIAL_BALANCE_DIGEST,
        )

    def test_classification_digest_mismatch_blocks(self):
        self.assert_blocked(
            self._attempt(classification_ref_sha="0" * 64),
            pc.ISSUE_CLASSIFICATION_MISMATCH,
        )

    def test_source_chart_revision_mismatch_blocks(self):
        self.assert_blocked(
            self._attempt(source_chart_revision=2),
            pc.ISSUE_CHART_VERSION_MISMATCH,
        )

    def test_classification_chart_revision_mismatch_blocks(self):
        self.assert_blocked(
            self._attempt(classification_chart_revision=2),
            pc.ISSUE_CHART_VERSION_MISMATCH,
        )

    def test_missing_classification_blocks(self):
        accounts = [
            item
            for item in support.default_classification_accounts()
            if item["code"] != "6602"
        ]
        self.assert_blocked(
            self._attempt(classification_accounts=accounts),
            pc.ISSUE_CLASSIFICATION_MISSING,
        )

    def test_conflicting_normal_direction_blocks(self):
        accounts = copy.deepcopy(support.default_classification_accounts())
        for item in accounts:
            if item["code"] == "6001":
                item["normalDirection"] = "debit"
        self.assert_blocked(
            self._attempt(classification_accounts=accounts),
            pc.ISSUE_MAPPING_CONFLICT,
        )

    def test_profit_account_classified_as_loss_blocks(self):
        self.assert_blocked(
            self._attempt(profit_account="6001"), pc.ISSUE_MAPPING_CONFLICT
        )

    def test_profit_account_missing_from_chart_blocks(self):
        self.assert_blocked(
            self._attempt(profit_account="9999"),
            pc.ISSUE_PROFIT_ACCOUNT_INVALID,
        )

    def test_classification_of_unknown_chart_account_blocks(self):
        accounts = copy.deepcopy(support.default_classification_accounts())
        accounts.append(
            {
                "code": "9999",
                "classification": "expense",
                "normalDirection": "debit",
                "abnormalDirection": "block",
            }
        )
        self.assert_blocked(
            self._attempt(classification_accounts=accounts),
            pc.ISSUE_CLASSIFICATION_UNKNOWN_ACCOUNT,
        )

    def test_disabled_account_blocks(self):
        chart = support.chart_accounts()
        for item in chart:
            if item["code"] == "6001":
                item["enabled"] = False
        self.assert_blocked(
            self._attempt(chart_account_list=chart), pc.ISSUE_ACCOUNT_DISABLED
        )

    def test_non_postable_account_blocks(self):
        chart = support.chart_accounts()
        for item in chart:
            if item["code"] == "6601":
                item["postable"] = False
        self.assert_blocked(
            self._attempt(chart_account_list=chart),
            pc.ISSUE_ACCOUNT_NOT_POSTABLE,
        )

    def test_rounding_required_blocks_instead_of_silently_adjusting(self):
        balances = copy.deepcopy(support.default_balances())
        for item in balances:
            if item["accountCode"] == "6001":
                item["amount"] = "1000.005"
            elif item["accountCode"] == "1001":
                item["amount"] = "1000.005"
        self.assert_blocked(
            self._attempt(balances=balances), pc.ISSUE_ROUNDING_REQUIRED
        )

    def test_unbalanced_trial_balance_blocks(self):
        balances = copy.deepcopy(support.default_balances())
        for item in balances:
            if item["accountCode"] == "1001":
                item["amount"] = "900.00"
        self.assert_blocked(
            self._attempt(balances=balances),
            pc.ISSUE_TRIAL_BALANCE_UNBALANCED,
        )


class SourceIndependenceTest(unittest.TestCase):
    def test_trial_balance_digest_covers_only_the_source_balances(self):
        context = support.make_context()
        expected = support.sha256_hex(support.default_balances())
        self.assertEqual(context.source.trial_balance_digest(), expected)
        self.assertEqual(context.source.trial_balance_sha256, expected)
        source_dict = context.source.to_dict()
        self.assertNotIn("executionId", source_dict)
        self.assertNotIn("candidateVouchers", source_dict)
        self.assertEqual(source_dict["balances"], support.default_balances())

    def test_verification_is_derived_from_the_source_not_from_a_result(self):
        context = support.make_context()
        first = support.initial_attempt(context, execution_id=A_ID)
        second = support.initial_attempt(context, execution_id=B_ID)
        self.assertNotEqual(
            first.result.execution_record.execution_id,
            second.result.execution_record.execution_id,
        )
        self.assertEqual(
            first.verification.to_dict(), second.verification.to_dict()
        )

    def test_classification_resource_participates_in_the_input_fingerprint(self):
        base = support.make_context()
        accounts = copy.deepcopy(support.default_classification_accounts())
        for item in accounts:
            if item["code"] == "6601":
                item["abnormalDirection"] = "block"
        changed = support.make_context(classification_accounts=accounts)
        base_fingerprint = pc.input_fingerprint(
            base.binding, base.company, base.policy, base.chart, base.period,
            base.source,
        )
        changed_fingerprint = pc.input_fingerprint(
            changed.binding, changed.company, changed.policy, changed.chart,
            changed.period, changed.source,
        )
        self.assertNotEqual(base_fingerprint, changed_fingerprint)
        self.assertEqual(
            base.source.trial_balance_digest(),
            changed.source.trial_balance_digest(),
        )
        self.assertNotEqual(
            base.source.classification_ref.sha256,
            changed.source.classification_ref.sha256,
        )

    def test_changed_source_balance_changes_the_input_fingerprint(self):
        base = support.make_context()
        balances = copy.deepcopy(support.default_balances())
        for item in balances:
            if item["accountCode"] == "6001":
                item["amount"] = "1100.00"
        changed = support.make_context(balances=balances)
        base_fingerprint = pc.input_fingerprint(
            base.binding, base.company, base.policy, base.chart, base.period,
            base.source,
        )
        changed_fingerprint = pc.input_fingerprint(
            changed.binding, changed.company, changed.policy, changed.chart,
            changed.period, changed.source,
        )
        self.assertNotEqual(base_fingerprint, changed_fingerprint)
        self.assertNotEqual(
            base.source.trial_balance_digest(),
            changed.source.trial_balance_digest(),
        )


if __name__ == "__main__":
    unittest.main()

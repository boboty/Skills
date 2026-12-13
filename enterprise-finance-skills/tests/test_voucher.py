"""B05, B07 and B21: exact entry balance, round-trip and first-version bounds."""

import copy
import unittest

from tests import support
from efs_core.canonical import canonical_bytes
from efs_core.contexts import ChartOfAccounts
from efs_core.errors import EfsError
from efs_core.voucher import (
    build_candidate_voucher,
    parse_voucher,
    validate_voucher_against_context,
)


EXECUTION = "00000000-0000-4000-8000-0000000000a1"


def voucher_dict(context, entries, slot="main", execution_id=EXECUTION):
    business = support.business_of(context)
    return {
        "schemaVersion": "efs/voucher/v1",
        "status": "candidate",
        "companyId": context.company.company_id,
        "ledgerId": context.company.ledger_id,
        "periodId": context.period.period_id,
        "date": context.period.end_date.isoformat(),
        "currency": context.company.currency,
        "module": "fixture",
        "sourceSystem": context.source.source_system,
        "sourceId": context.source.source_id,
        "businessId": business,
        "executionId": execution_id,
        "slot": slot,
        "voucherId": execution_id + "/" + slot,
        "summary": "虚构校验样例",
        "entries": entries,
    }


class EntryBalanceTest(unittest.TestCase):
    def setUp(self):
        self.context = support.base_context()

    def test_one_debit_two_credits_are_exactly_balanced(self):
        voucher = build_candidate_voucher(
            self.context.company.company_id,
            self.context.company.ledger_id,
            self.context.period.period_id,
            self.context.period.end_date.isoformat(),
            self.context.company.currency,
            "fixture",
            self.context.source.source_system,
            self.context.source.source_id,
            support.business_of(self.context),
            EXECUTION,
            "main",
            "虚构校验样例",
            (
                support.mer.Entry("001", "debit", "0.30"),
                support.mer.Entry("002", "credit", "0.10"),
                support.mer.Entry("002", "credit", "0.20"),
            ),
        )
        self.assertEqual(len(voucher.entries), 3)

    def test_one_cent_short_is_rejected(self):
        data = voucher_dict(
            self.context,
            [
                {"accountCode": "001", "side": "debit", "amount": "0.30"},
                {"accountCode": "002", "side": "credit", "amount": "0.10"},
                {"accountCode": "002", "side": "credit", "amount": "0.19"},
            ],
        )
        with self.assertRaises(EfsError):
            parse_voucher(data)

    def test_empty_and_single_sided_entries_are_rejected(self):
        for entries in (
            [],
            [{"accountCode": "001", "side": "debit", "amount": "1.00"}],
            [
                {"accountCode": "001", "side": "debit", "amount": "1.00"},
                {"accountCode": "001", "side": "debit", "amount": "1.00"},
            ],
        ):
            with self.assertRaises(EfsError):
                parse_voucher(voucher_dict(self.context, entries))

    def test_zero_negative_and_directional_fields_are_rejected(self):
        cases = [
            [
                {"accountCode": "001", "side": "debit", "amount": "0.00"},
                {"accountCode": "002", "side": "credit", "amount": "0.00"},
            ],
            [
                {"accountCode": "001", "side": "debit", "amount": "-1.00"},
                {"accountCode": "002", "side": "credit", "amount": "-1.00"},
            ],
            [
                {"accountCode": "001", "side": "debit", "amount": "1.00", "debit": True},
                {"accountCode": "002", "side": "credit", "amount": "1.00"},
            ],
        ]
        for entries in cases:
            with self.assertRaises(EfsError):
                parse_voucher(voucher_dict(self.context, entries))

    def test_posted_voucher_is_rejected(self):
        data = voucher_dict(
            self.context,
            [
                {"accountCode": "001", "side": "debit", "amount": "1.00"},
                {"accountCode": "002", "side": "credit", "amount": "1.00"},
            ],
        )
        data["status"] = "posted"
        with self.assertRaises(EfsError):
            parse_voucher(data)


class RoundTripTest(unittest.TestCase):
    def setUp(self):
        self.context = support.base_context()
        self.voucher = parse_voucher(
            support.load_raw("voucher.json")
        )

    def test_two_round_trips_are_byte_identical(self):
        first = self.voucher.to_dict()
        second = parse_voucher(first).to_dict()
        third = parse_voucher(second).to_dict()
        self.assertEqual(canonical_bytes(first), canonical_bytes(second))
        self.assertEqual(canonical_bytes(second), canonical_bytes(third))
        self.assertEqual(self.voucher.entries, parse_voucher(third).entries)

    def test_changing_slot_or_ids_is_rejected(self):
        for field, value in (
            ("slot", "other"),
            ("voucherId", EXECUTION + "/other"),
            ("executionId", "00000000-0000-4000-8000-0000000000a2"),
        ):
            data = copy.deepcopy(self.voucher.to_dict())
            data[field] = value
            with self.assertRaises(EfsError):
                parse_voucher(data)

    def test_changing_source_reference_is_rejected_by_context(self):
        data = copy.deepcopy(self.voucher.to_dict())
        data["sourceId"] = "batch-99"
        changed = parse_voucher(data)
        with self.assertRaises(EfsError):
            validate_voucher_against_context(
                changed,
                self.context.binding,
                self.context.company,
                self.context.policy,
                self.context.chart,
                self.context.period,
                support.business_of(self.context),
                expected_execution_id=self.voucher.execution_id,
                expected_module=self.context.source.source_system,
                expected_source_system=self.context.source.source_system,
                expected_source_id=self.context.source.source_id,
            )

    def test_changing_ledger_is_rejected_by_context(self):
        data = copy.deepcopy(self.voucher.to_dict())
        data["ledgerId"] = "ledger-002"
        changed = parse_voucher(data)
        with self.assertRaises(EfsError):
            validate_voucher_against_context(
                changed,
                self.context.binding,
                self.context.company,
                self.context.policy,
                self.context.chart,
                self.context.period,
                support.business_of(self.context),
                expected_execution_id=EXECUTION,
                expected_module="fixture",
                expected_source_system=self.context.source.source_system,
                expected_source_id=self.context.source.source_id,
            )

    def test_date_outside_the_period_is_rejected_by_context(self):
        data = copy.deepcopy(self.voucher.to_dict())
        data["date"] = "2027-01-01"
        changed = parse_voucher(data)
        with self.assertRaises(EfsError):
            validate_voucher_against_context(
                changed,
                self.context.binding,
                self.context.company,
                self.context.policy,
                self.context.chart,
                self.context.period,
                support.business_of(self.context),
                expected_execution_id=EXECUTION,
                expected_module="fixture",
                expected_source_system=self.context.source.source_system,
                expected_source_id=self.context.source.source_id,
            )


class UnsupportedDimensionTest(unittest.TestCase):
    def setUp(self):
        self.context = support.base_context()

    def test_chart_account_professional_attribute_is_rejected(self):
        data = support.load_raw("chart-of-accounts.json")
        data["accounts"][0]["category"] = "asset"
        with self.assertRaises(EfsError):
            ChartOfAccounts.from_mapping(data)

    def test_voucher_auxiliary_and_red_marker_are_rejected(self):
        for extra in ({"auxiliary": {"customer": "c1"}}, {"isRed": True}):
            data = voucher_dict(
                self.context,
                [
                    {"accountCode": "001", "side": "debit", "amount": "1.00"},
                    {"accountCode": "002", "side": "credit", "amount": "1.00"},
                ],
            )
            data.update(extra)
            with self.assertRaises(EfsError):
                parse_voucher(data)

    def test_entry_auxiliary_dimension_is_rejected(self):
        data = voucher_dict(
            self.context,
            [
                {
                    "accountCode": "001",
                    "side": "debit",
                    "amount": "1.00",
                    "customer": "c1",
                },
                {"accountCode": "002", "side": "credit", "amount": "1.00"},
            ],
        )
        with self.assertRaises(EfsError):
            parse_voucher(data)

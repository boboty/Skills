"""B01/B20 parity: what Schema cannot see, the runtime must reject."""

import copy
import json
import unittest

from schema_tests import support

from efs_core.contexts import (
    AccountingPeriod,
    AccountingPolicy,
    ChartOfAccounts,
    Company,
)
from efs_core.errors import EfsError
from efs_core.execution import ExecutionRecord
from efs_core.jsonstrict import loads
from efs_core.voucher import parse_voucher, validate_voucher_against_context

import month_end_result as mer


RUNTIME = {
    "company": lambda data: Company.from_mapping(data),
    "accounting-policy": lambda data: AccountingPolicy.from_mapping(data),
    "chart-of-accounts": lambda data: ChartOfAccounts.from_mapping(data),
    "accounting-period": lambda data: AccountingPeriod.from_mapping(data),
    "voucher": lambda data: parse_voucher(data),
    "execution-record": lambda data: ExecutionRecord.from_mapping(data),
    "month-end-result": lambda data: mer.parse_month_end_result(data),
}


class StructuralParityTest(unittest.TestCase):
    def assert_both_reject(self, name, instance):
        self.assertTrue(support.validate(name, instance))
        with self.assertRaises(EfsError):
            RUNTIME[name](instance)

    def test_missing_required_field(self):
        data = support.load_example("company")
        data.pop("ledgerId")
        self.assert_both_reject("company", data)

    def test_unknown_version(self):
        data = support.load_example("accounting-policy")
        data["schemaVersion"] = "efs/accounting-policy/v2"
        self.assert_both_reject("accounting-policy", data)

    def test_misspelled_field(self):
        data = support.load_example("voucher")
        data["entryList"] = data.pop("entries")
        self.assert_both_reject("voucher", data)

    def test_wrong_enum_and_type(self):
        data = support.load_example("accounting-period")
        data["status"] = "locked"
        self.assert_both_reject("accounting-period", data)
        data = support.load_example("chart-of-accounts")
        data["revision"] = "1"
        self.assert_both_reject("chart-of-accounts", data)

    def test_auxiliary_and_red_fields(self):
        data = support.load_example("voucher")
        data["isRed"] = True
        self.assert_both_reject("voucher", data)
        data = support.load_example("chart-of-accounts")
        data["accounts"][0]["professionalAttribute"] = "x"
        self.assert_both_reject("chart-of-accounts", data)


class LexicalParityTest(unittest.TestCase):
    def test_duplicate_keys_are_only_visible_to_the_raw_loader(self):
        text = (
            '{"schemaVersion":"efs/company/v1","companyId":"demo-01",'
            '"ledgerId":"ledger-001","name":"n","currency":"CNY","currency":"USD"}'
        )
        with self.assertRaises(EfsError) as caught:
            loads(text)
        self.assertEqual(caught.exception.code, "EFS_JSON_DUPLICATE_KEY")
        # A plain parser silently keeps the last key; Schema cannot recover it.
        parsed = json.loads(text)
        self.assertEqual(parsed["currency"], "USD")

    def test_non_integer_numeric_literal_is_loader_only(self):
        text = (
            '{"schemaVersion":"efs/accounting-policy/v1","companyId":"demo-01",'
            '"ledgerId":"ledger-001","policyId":"local","revision":1,'
            '"validFrom":"2026-01-01","validTo":"2026-12-31","scale":2.0,'
            '"rounding":"HALF_UP"}'
        )
        with self.assertRaises(EfsError) as caught:
            loads(text)
        self.assertEqual(caught.exception.code, "EFS_JSON_NON_INTEGER_NUMBER")
        parsed = json.loads(text)
        # JSON Schema treats 2.0 as a mathematical integer.
        self.assertEqual(support.validate("accounting-policy", parsed), [])
        with self.assertRaises(EfsError):
            AccountingPolicy.from_mapping(parsed)

    def test_scale_two_point_zero_in_raw_text_is_rejected(self):
        text = (
            '{"schemaVersion":"efs/accounting-policy/v1","companyId":"demo-01",'
            '"ledgerId":"ledger-001","policyId":"local","revision":1,'
            '"validFrom":"2026-01-01","validTo":"2026-12-31","scale":2e0,'
            '"rounding":"HALF_UP"}'
        )
        with self.assertRaises(EfsError):
            loads(text)


class CrossObjectParityTest(unittest.TestCase):
    def setUp(self):
        self.company = Company.from_mapping(support.load_example("company"))
        self.policy = AccountingPolicy.from_mapping(
            support.load_example("accounting-policy")
        )
        self.chart = ChartOfAccounts.from_mapping(
            support.load_example("chart-of-accounts")
        )
        self.period = AccountingPeriod.from_mapping(
            support.load_example("accounting-period")
        )
        self.voucher_data = support.load_example("voucher")
        self.binding = mer.WorkspaceBinding("demo-01", "ledger-001", "CNY")

    def test_schema_accepts_a_voucher_from_another_ledger(self):
        data = copy.deepcopy(self.voucher_data)
        data["ledgerId"] = "ledger-002"
        self.assertEqual(support.validate("voucher", data), [])
        voucher = parse_voucher(data)
        with self.assertRaises(EfsError):
            validate_voucher_against_context(
                voucher,
                self.binding,
                self.company,
                self.policy,
                self.chart,
                self.period,
                "9580e30ca40dc2dc817bd8247889ffc8c723acebe008b5158afea980c739f2bb",
                expected_execution_id="00000000-0000-4000-8000-000000000001",
            )

    def test_schema_cannot_check_account_sorting_or_uniqueness(self):
        data = support.load_example("chart-of-accounts")
        data["accounts"] = [data["accounts"][1], data["accounts"][0]]
        self.assertEqual(support.validate("chart-of-accounts", data), [])
        with self.assertRaises(EfsError):
            ChartOfAccounts.from_mapping(data)
        data = support.load_example("chart-of-accounts")
        duplicate = dict(data["accounts"][0], name="另一个名字")
        data["accounts"] = [data["accounts"][0], duplicate]
        self.assertEqual(support.validate("chart-of-accounts", data), [])
        with self.assertRaises(EfsError):
            ChartOfAccounts.from_mapping(data)

    def test_schema_cannot_check_policy_scale_on_entry_amounts(self):
        data = copy.deepcopy(self.voucher_data)
        data["entries"][0]["amount"] = "10.0"
        data["entries"][1]["amount"] = "10.0"
        self.assertEqual(support.validate("voucher", data), [])
        voucher = parse_voucher(data)
        with self.assertRaises(EfsError):
            validate_voucher_against_context(
                voucher,
                self.binding,
                self.company,
                self.policy,
                self.chart,
                self.period,
                "9580e30ca40dc2dc817bd8247889ffc8c723acebe008b5158afea980c739f2bb",
                expected_execution_id="00000000-0000-4000-8000-000000000001",
            )

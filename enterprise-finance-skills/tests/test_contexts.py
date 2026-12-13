"""B02 and B06: identifiers, calendar periods, accounts and context binding."""

import unittest

from tests import support
from efs_core.contexts import (
    AccountingPeriod,
    ChartOfAccounts,
    Company,
    check_contexts,
)
from efs_core.errors import EfsError


class IdentifierAndCalendarTest(unittest.TestCase):
    def test_leading_zero_text_id_is_preserved(self):
        data = support.load_raw("company.json")
        data["companyId"] = "000000000000000000123"
        company = Company.from_mapping(data)
        self.assertEqual(company.company_id, "000000000000000000123")

    def test_numeric_identifier_is_rejected(self):
        data = support.load_raw("company.json")
        data["companyId"] = 123
        with self.assertRaises(EfsError):
            Company.from_mapping(data)

    def test_duplicate_and_unsorted_accounts_are_rejected(self):
        data = support.load_raw("chart-of-accounts.json")
        data["accounts"] = [data["accounts"][0], dict(data["accounts"][0])]
        with self.assertRaises(EfsError):
            ChartOfAccounts.from_mapping(data)
        data = support.load_raw("chart-of-accounts.json")
        data["accounts"] = [data["accounts"][1], data["accounts"][0]]
        with self.assertRaises(EfsError):
            ChartOfAccounts.from_mapping(data)

    def test_real_calendar_and_month_boundaries(self):
        data = support.load_raw("accounting-period.json")
        data["startDate"] = "2026-02-30"
        with self.assertRaises(EfsError):
            AccountingPeriod.from_mapping(data)
        data = support.load_raw("accounting-period.json")
        data["endDate"] = "2026-12-30"
        with self.assertRaises(EfsError):
            AccountingPeriod.from_mapping(data)
        data = support.load_raw("accounting-period.json")
        data["periodId"] = "2026-13"
        with self.assertRaises(EfsError):
            AccountingPeriod.from_mapping(data)

    def test_leap_year_boundary(self):
        data = support.load_raw("accounting-period.json")
        data.update(
            {
                "periodId": "2028-02",
                "startDate": "2028-02-01",
                "endDate": "2028-02-29",
            }
        )
        self.assertEqual(AccountingPeriod.from_mapping(data).end_date.day, 29)
        data["endDate"] = "2028-02-30"
        with self.assertRaises(EfsError):
            AccountingPeriod.from_mapping(data)

    def test_cross_year_month_bounds(self):
        first, last = support.mer.ids.month_bounds("2027-01")
        self.assertEqual((first.isoformat(), last.isoformat()), ("2027-01-01", "2027-01-31"))


class ContextBindingTest(unittest.TestCase):
    def test_binding_mismatch_is_rejected(self):
        context = support.base_context()
        wrong = support.WorkspaceBinding("demo-02", "ledger-001", "CNY")
        with self.assertRaises(EfsError) as caught:
            check_contexts(wrong, context.company, context.policy, context.chart, context.period, context.source)
        self.assertEqual(caught.exception.code, "EFS_CONTEXT_BINDING_MISMATCH")

    def test_each_single_object_ledger_change_is_rejected(self):
        context = support.base_context()
        for name in ("policy", "chart", "period", "source"):
            item = getattr(context, name)
            data = item.to_dict()
            data["ledgerId"] = "ledger-002"
            changed = type(item).from_mapping(data)
            kwargs = {
                "policy": context.policy,
                "chart": context.chart,
                "period": context.period,
                "source": context.source,
            }
            kwargs[name] = changed
            with self.assertRaises(EfsError):
                check_contexts(
                    context.binding,
                    context.company,
                    kwargs["policy"],
                    kwargs["chart"],
                    kwargs["period"],
                    kwargs["source"],
                )

    def test_policy_must_cover_the_whole_month(self):
        context = support.base_context()
        data = context.policy.to_dict()
        data["validTo"] = "2026-12-30"
        policy = type(context.policy).from_mapping(data)
        with self.assertRaises(EfsError):
            check_contexts(context.binding, context.company, policy, context.chart, context.period, context.source)

    def test_currency_change_is_rejected(self):
        context = support.base_context()
        data = context.company.to_dict()
        data["currency"] = "USD"
        company = Company.from_mapping(data)
        with self.assertRaises(EfsError):
            check_contexts(context.binding, company, context.policy, context.chart, context.period, context.source)


class ReadOnlyHistoryTest(unittest.TestCase):
    def test_context_objects_are_immutable(self):
        context = support.base_context()
        with self.assertRaises(Exception):
            context.company.company_id = "other"

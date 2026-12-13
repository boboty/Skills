"""B01 (raw loader), B03 and B04: strict JSON and exact Decimal money."""

import decimal
import unittest

from tests import support  # noqa: F401
from efs_core import errors as E
from efs_core.amounts import (
    format_amount,
    parse_amount_text,
    parse_delta_text,
    quantize_text,
    rounding_delta,
    sum_decimals,
)
from efs_core.errors import EfsError
from efs_core.jsonstrict import loads


class StrictLoaderTest(unittest.TestCase):
    def assert_rejected(self, text, code):
        with self.assertRaises(EfsError) as caught:
            loads(text)
        self.assertEqual(caught.exception.code, code)

    def test_duplicate_keys_are_rejected_before_any_object_exists(self):
        self.assert_rejected('{"a": 1, "a": 2}', E.E_JSON_DUPLICATE_KEY)
        self.assert_rejected('{"a": {"b": 1, "b": 2}}', E.E_JSON_DUPLICATE_KEY)

    def test_non_integer_json_numbers_are_rejected(self):
        for text in ('{"scale": 2.0}', '{"scale": 2e0}', '{"scale": 1e1}', '{"scale": -0.0}'):
            self.assert_rejected(text, E.E_JSON_NON_INTEGER_NUMBER)

    def test_non_finite_numbers_are_rejected(self):
        for text in ('{"x": NaN}', '{"x": Infinity}', '{"x": -Infinity}'):
            self.assert_rejected(text, E.E_JSON_NON_FINITE)

    def test_plain_integer_literals_are_accepted(self):
        self.assertEqual(loads('{"scale": 2}'), {"scale": 2})


class AmountLexicalTest(unittest.TestCase):
    def test_legal_forms(self):
        for text in ("0", "10.01", "0.005", "123456789012345678901234567890"):
            self.assertIsInstance(parse_amount_text(text), decimal.Decimal)

    def test_illegal_forms(self):
        for text in (
            "1e1",
            " 1.00",
            "01.00",
            "+1.00",
            "1,000.00",
            "NaN",
            "Infinity",
            "-1.00",
            "1.",
            ".5",
        ):
            with self.assertRaises(EfsError):
                parse_amount_text(text)

    def test_negative_zero_is_rejected_for_delta(self):
        for text in ("-0", "-0.0", "-0.00"):
            with self.assertRaises(EfsError) as caught:
                parse_delta_text(text)
            self.assertEqual(caught.exception.code, E.E_AMOUNT_NEGATIVE_ZERO)
        self.assertEqual(parse_delta_text("-0.005"), decimal.Decimal("-0.005"))

    def test_large_amounts_are_exact_or_explicitly_limited(self):
        big = "9" * 60 + "." + "1" * 30
        value = parse_amount_text(big)
        self.assertEqual(format(value, "f"), big)
        with self.assertRaises(EfsError) as caught:
            parse_amount_text("9" * 2100)
        self.assertEqual(caught.exception.code, E.E_AMOUNT_RANGE)


class RoundingTest(unittest.TestCase):
    def test_half_up_and_half_even(self):
        self.assertEqual(quantize_text("10.005", 2, "HALF_UP"), "10.01")
        self.assertEqual(quantize_text("10.005", 2, "HALF_EVEN"), "10.00")

    def test_other_scales_are_not_changed_to_two(self):
        self.assertEqual(quantize_text("10.5", 0, "HALF_UP"), "11")
        self.assertEqual(quantize_text("10.005", 3, "HALF_UP"), "10.005")
        self.assertEqual(quantize_text("0", 0, "HALF_UP"), "0")

    def test_two_half_cent_lines_and_aggregate_delta(self):
        first = quantize_text("0.005", 2, "HALF_UP")
        second = quantize_text("0.005", 2, "HALF_UP")
        self.assertEqual((first, second), ("0.01", "0.01"))
        allocated = sum_decimals(
            [parse_amount_text(first), parse_amount_text(second)]
        )
        total = parse_amount_text(quantize_text("0.010", 2, "HALF_UP"))
        self.assertEqual(str(total), "0.01")
        self.assertEqual(rounding_delta(total, allocated), "-0.01")

    def test_zero_delta_renders_single_zero(self):
        self.assertEqual(rounding_delta(decimal.Decimal("10.01"), decimal.Decimal("10.010")), "0")

    def test_no_tolerance_and_no_automatic_allocation(self):
        # The public layer reports the delta and never assigns it to a line.
        self.assertEqual(rounding_delta(decimal.Decimal("10.01"), decimal.Decimal("10.00")), "0.01")

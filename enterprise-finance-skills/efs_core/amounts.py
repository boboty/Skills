"""Exact Decimal money handling.

Money is always constructed from a decimal string. No code path builds a
``Decimal`` from a float, applies a tolerance, or relies on the process-wide
Decimal context: every operation sets an explicit local precision derived from
the operands.
"""

import decimal
import re

from .errors import (
    E_AMOUNT_FORMAT,
    E_AMOUNT_NEGATIVE,
    E_AMOUNT_NEGATIVE_ZERO,
    E_AMOUNT_RANGE,
    E_AMOUNT_SCALE,
    E_VALUE_ENUM,
    fail,
)

AMOUNT_RE = re.compile(r"^(0|[1-9][0-9]*)(\.[0-9]+)?$")
DELTA_RE = re.compile(r"^-?(0|[1-9][0-9]*)(\.[0-9]+)?$")

MAX_AMOUNT_TEXT = 4096
MAX_SIGNIFICANT_DIGITS = 2048

ROUNDING_MODES = {
    "HALF_UP": decimal.ROUND_HALF_UP,
    "HALF_EVEN": decimal.ROUND_HALF_EVEN,
}


def _digit_count(text):
    return sum(1 for char in text if "0" <= char <= "9")


def _check_size(text, path):
    if len(text) > MAX_AMOUNT_TEXT or _digit_count(text) > MAX_SIGNIFICANT_DIGITS:
        fail(E_AMOUNT_RANGE, path, "amount exceeds the supported precise range")


def _decimal_from_text(text, path):
    _check_size(text, path)
    try:
        return decimal.Decimal(text)
    except decimal.InvalidOperation:
        fail(E_AMOUNT_FORMAT, path, "amount is not a supported decimal string")


def parse_amount_text(value, path="/"):
    """Parse a non-negative lexical amount string into an exact Decimal."""
    if type(value) is not str:
        fail(E_AMOUNT_FORMAT, path, "amount must be a decimal string")
    if AMOUNT_RE.match(value) is None:
        fail(E_AMOUNT_FORMAT, path, "amount has an unsupported lexical form")
    return _decimal_from_text(value, path)


def parse_delta_text(value, path="/"):
    """Parse a signed rounding-delta string; negative zero is rejected."""
    if type(value) is not str:
        fail(E_AMOUNT_FORMAT, path, "rounding delta must be a decimal string")
    if DELTA_RE.match(value) is None:
        fail(E_AMOUNT_FORMAT, path, "rounding delta has an unsupported lexical form")
    if value.startswith("-"):
        digits = value[1:].replace(".", "")
        if digits.strip("0") == "":
            fail(E_AMOUNT_NEGATIVE_ZERO, path, "negative zero is not accepted")
    value_decimal = _decimal_from_text(value, path)
    if value_decimal < 0 and value_decimal == 0:
        fail(E_AMOUNT_NEGATIVE_ZERO, path, "negative zero is not accepted")
    return value_decimal


def fraction_digits(value):
    """Number of fractional digits in a lexical amount string."""
    if "." not in value:
        return 0
    return len(value.split(".", 1)[1])


def _context(precision, rounding=decimal.ROUND_HALF_UP):
    context = decimal.Context(prec=max(precision, 16), rounding=rounding)
    context.traps[decimal.InvalidOperation] = True
    context.traps[decimal.DivisionByZero] = True
    context.traps[decimal.Overflow] = True
    return context


def _integer_digits(value):
    if value == 0:
        return 1
    return max(value.adjusted() + 1, 1)


def quantize_amount(value, scale, rounding, path="/"):
    """Quantize an exact Decimal to ``scale`` places with an explicit mode."""
    if type(scale) is not int or scale < 0:
        fail(E_AMOUNT_SCALE, path, "scale must be a non-negative integer")
    mode = ROUNDING_MODES.get(rounding)
    if mode is None:
        fail(E_VALUE_ENUM, path, "unsupported rounding mode")
    precision = _integer_digits(value) + scale + 8
    with decimal.localcontext(_context(precision, mode)):
        try:
            return value.quantize(decimal.Decimal(1).scaleb(-scale))
        except decimal.InvalidOperation:
            fail(E_AMOUNT_RANGE, path, "quantization exceeds the supported range")


def format_amount(value, scale):
    """Format a quantized Decimal with exactly ``scale`` fractional digits."""
    if type(scale) is not int or scale < 0:
        fail(E_AMOUNT_SCALE, "/", "scale must be a non-negative integer")
    text = format(value, "f")
    if fraction_digits(text) != scale:
        fail(E_AMOUNT_SCALE, "/", "value is not quantized to the policy scale")
    return text


def quantize_text(raw_text, scale, rounding, path="/"):
    """Quantize a lexical raw amount and return the fixed-scale text."""
    raw = parse_amount_text(raw_text, path)
    return format_amount(quantize_amount(raw, scale, rounding, path), scale)


def rounding_delta(amount, raw):
    """Exact ``amount - raw`` with trailing zeros trimmed; zero renders ``0``."""
    precision = max(
        len(amount.as_tuple().digits), len(raw.as_tuple().digits)
    ) + 8
    with decimal.localcontext(_context(precision)):
        delta = amount - raw
    if delta == 0:
        return "0"
    text = format(delta, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in ("-0", ""):
        return "0"
    return text


def sum_decimals(values, path="/"):
    """Exact sum of Decimal values with a locally derived precision."""
    values = list(values)
    if not values:
        return decimal.Decimal(0)
    precision = 0
    for value in values:
        if not isinstance(value, decimal.Decimal):
            fail(E_AMOUNT_FORMAT, path, "sum requires Decimal operands")
        precision = max(precision, len(value.as_tuple().digits))
    precision += len(str(len(values))) + 8
    with decimal.localcontext(_context(precision)):
        total = decimal.Decimal(0)
        for value in values:
            total += value
        return total


def sum_amount_texts(values, path="/"):
    """Exact sum of lexical amount strings, returning plain fixed-point text."""
    total = sum_decimals([parse_amount_text(value, path) for value in values], path)
    return format(total, "f")

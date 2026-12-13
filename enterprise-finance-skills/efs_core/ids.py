"""Lexical formats and calendar checks for the EFS-01 contracts."""

import calendar
import datetime
import re

from .errors import (
    E_VALUE_DATE,
    E_VALUE_HASH,
    E_VALUE_ID,
    E_VALUE_PERIOD,
    E_VALUE_TIMESTAMP,
    fail,
)

ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
HASH_RE = re.compile(r"^[0-9a-f]{64}$")
DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
PERIOD_RE = re.compile(r"^[0-9]{4}-[0-9]{2}$")
TIMESTAMP_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
MODULE_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]{0,63}$")


def require_id(value, path):
    if type(value) is not str or ID_RE.match(value) is None:
        fail(E_VALUE_ID, path, "expected a single-segment identifier")
    return value


def require_hash(value, path):
    if type(value) is not str or HASH_RE.match(value) is None:
        fail(E_VALUE_HASH, path, "expected a lowercase 64-character SHA-256 hex digest")
    return value


def require_currency(value, path):
    if type(value) is not str or CURRENCY_RE.match(value) is None:
        fail(E_VALUE_ID, path, "expected a three-letter uppercase currency code")
    return value


def require_module_version(value, path):
    if type(value) is not str or MODULE_VERSION_RE.match(value) is None:
        fail(E_VALUE_ID, path, "expected a module version token")
    return value


def parse_date(value, path):
    if type(value) is not str or DATE_RE.match(value) is None:
        fail(E_VALUE_DATE, path, "expected a YYYY-MM-DD calendar date")
    year, month, day = int(value[0:4]), int(value[5:7]), int(value[8:10])
    try:
        return datetime.date(year, month, day)
    except ValueError:
        fail(E_VALUE_DATE, path, "date is not a real calendar day")


def parse_timestamp(value, path):
    if type(value) is not str or TIMESTAMP_RE.match(value) is None:
        fail(E_VALUE_TIMESTAMP, path, "expected a UTC timestamp YYYY-MM-DDTHH:MM:SSZ")
    date = parse_date(value[0:10], path)
    hour, minute, second = int(value[11:13]), int(value[14:16]), int(value[17:19])
    try:
        return datetime.datetime(
            date.year, date.month, date.day, hour, minute, second
        )
    except ValueError:
        fail(E_VALUE_TIMESTAMP, path, "timestamp is not a real UTC time")


def parse_period(value, path):
    if type(value) is not str or PERIOD_RE.match(value) is None:
        fail(E_VALUE_PERIOD, path, "expected a YYYY-MM accounting period")
    year, month = int(value[0:4]), int(value[5:7])
    if year < 1 or month < 1 or month > 12:
        fail(E_VALUE_PERIOD, path, "period is not a real calendar month")
    return year, month


def month_bounds(period):
    """Return the first and last calendar day of ``YYYY-MM`` as dates."""
    year, month = parse_period(period, "/periodId")
    last_day = calendar.monthrange(year, month)[1]
    return datetime.date(year, month, 1), datetime.date(year, month, last_day)


def period_of_date(value):
    return "%04d-%02d" % (value.year, value.month)

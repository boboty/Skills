"""EFS-R05 lightweight batch amortization entry and business memory.

The module is the only writer of the account-set amortization memory
(``basis.json`` and ``runs/<periodId>.json``) and the only batch calculation
orchestrator. It never re-implements the straight-line rule: every month amount
is produced by ``amortization.straight_line_month`` and every monthly amount by
``amortization.monthly_amount`` (the two pure helpers the monthly snapshot path
also uses). It does **not** import the fixed-asset depreciation module.

Design boundaries:

* The item basis is versioned per ``effectivePeriod``. A target period only uses
  the latest revision whose ``effectivePeriod`` is not later than the target, so
  a recorded change never silently rewrites an earlier month.
* Every computation starts from that revision's ``baselinePeriod`` +
  ``baselineCumulativeAmortization`` and walks forward month by month. Saved
  runs are query archives, never an accumulation base.
* Historical book cumulative is carried forward as-is. The gap to the standard
  schedule is disclosed as ``priorScheduleDelta`` and never pushed into the
  current month.
* Business data lives outside the installation directory and the state root is
  realpath-normalised, so upgrades and path aliases cannot split or overwrite
  the memory.
* Outputs are deterministic: no timestamps, no random ids. A repeated call for
  the same period and basis produces byte-identical documents.
"""

import contextlib
import csv
import decimal
import hashlib
import io
import os
import stat
import time
import uuid

import amortization
import month_end_snapshot as snap
from efs_core import errors as E
from efs_core import ids
from efs_core.amounts import (
    format_amount,
    fraction_digits,
    parse_amount_text,
    parse_delta_text,
    quantize_amount,
    sum_decimals,
)
from efs_core.canonical import canonical_bytes, sha256_hex
from efs_core.errors import EfsError, fail
from efs_core.fields import (
    check_fields,
    require_array,
    require_enum,
    require_int,
    require_object,
    require_text,
)
from efs_core.identity import business_id
from efs_core.jsonstrict import load_path
from efs_core.voucher import Entry, build_candidate_voucher

try:  # POSIX advisory locking; the runtime targets POSIX hosts.
    import fcntl
except ImportError:  # pragma: no cover - exercised only on exotic hosts
    fcntl = None

MODULE_VERSION = "1.1.0"
VERSION_BASIS = "efs/amortization-basis/v1"
VERSION_RESULT = "efs/amortization-batch-result/v1"
VERSION_SUMMARY = "efs/amortization-basis-summary/v1"

MODULE = amortization.MODULE
SOURCE_SYSTEM = "amortization-batch"
SOURCE_ID = "amortization-batch"
STATE_DIRNAME = "generic-amortization"
BASIS_NAME = "basis.json"
RUNS_DIRNAME = "runs"
BLOCK_HISTORY_NAME = "blocked-history.json"
TXN_MARKER_NAME = "blocked-history.txn.json"
VERSION_BLOCK_HISTORY = "efs/amortization-block-history/v1"
VERSION_BLOCK_TRANSACTION = "efs/amortization-block-transaction/v1"
LOCK_NAME = ".basis.lock"

ROUNDING_MODES = ("HALF_UP", "HALF_EVEN")
METHODS = amortization.METHODS
START_RULES = amortization.START_RULES
END_RULES = amortization.END_RULES
CATEGORIES = amortization.CATEGORIES
BASELINE_SOURCES = ("book_confirmed", "user_provided", "initial_zero")
STORED_BASELINE_SOURCES = BASELINE_SOURCES + ("projected",)
ACTIONS = ("init", "add", "update", "show")

E_BATCH_INPUT = "EFS_AMORTIZATION_BATCH_INPUT_INVALID"
E_BATCH_CONFLICT = "EFS_AMORTIZATION_BATCH_CONFLICT"
E_BATCH_DUPLICATE = "EFS_AMORTIZATION_BATCH_DUPLICATE_OBJECT"
E_BATCH_IDENTITY = "EFS_AMORTIZATION_BATCH_IDENTITY_MISMATCH"
E_BATCH_LAYOUT = "EFS_AMORTIZATION_BATCH_STATE_LAYOUT"
E_BATCH_STATE = "EFS_AMORTIZATION_BATCH_STATE_INVALID"
E_BATCH_LOCK = "EFS_AMORTIZATION_BATCH_LOCK_TIMEOUT"
E_BATCH_BASIS_MISSING = "EFS_AMORTIZATION_BATCH_BASIS_MISSING"

POLICY_FIELDS = (
    "scale",
    "rounding",
    "amortizationMethod",
    "startRule",
    "endRule",
    "usageAccounts",
)
USAGE_ACCOUNT_FIELDS = (
    "usage",
    "expenseAccountCode",
    "accumulatedAmortizationCode",
)
DOCUMENT_FIELDS = (
    "schemaVersion",
    "companyId",
    "ledgerId",
    "currency",
    "periodId",
    "effectivePeriod",
    "policy",
    "accounts",
    "items",
)
BASIS_FIELDS = (
    "schemaVersion",
    "moduleVersion",
    "companyId",
    "ledgerId",
    "currency",
    "policy",
    "accounts",
    "accountRevisions",
    "blockedRows",
    "items",
)
REQUIRED_BASIS_FIELDS = (
    "schemaVersion",
    "moduleVersion",
    "companyId",
    "ledgerId",
    "currency",
    "policy",
    "accounts",
    "items",
)
ACCOUNT_REVISION_FIELDS = ("effectivePeriod", "accounts")
BLOCKED_ROW_FIELDS = (
    "objectId",
    "objectName",
    "effectivePeriod",
    "baselinePeriod",
    "clearedFrom",
    "error",
)
BLOCKED_ROW_REQUIRED_FIELDS = tuple(
    field for field in BLOCKED_ROW_FIELDS if field != "clearedFrom"
)
BLOCKED_ERROR_FIELDS = ("code", "path", "message")
ITEM_FIELDS = (
    "objectId",
    "objectName",
    "category",
    "usage",
    "originalAmount",
    "residualValue",
    "termMonths",
    "inServicePeriod",
    "inServiceDate",
    "expenseAccountCode",
    "accumulatedAmortizationCode",
    "baselinePeriod",
    "baselineCumulativeAmortization",
    "baselineSource",
)
RECORD_FIELDS = ("objectId", "objectName", "revisions", "supersededRevisions")
REVISION_FIELDS = (
    "effectivePeriod",
    "objectName",
    "category",
    "usage",
    "originalAmount",
    "residualValue",
    "termMonths",
    "inServicePeriod",
    "expenseAccountCode",
    "accumulatedAmortizationCode",
    "baselinePeriod",
    "baselineMonthsAmortized",
    "baselineCumulativeAmortization",
    "baselineSource",
)
ACCOUNT_FIELDS = ("code", "name")
_ITEM_AMOUNT_FIELDS = (
    "originalAmount",
    "residualValue",
    "baselineCumulativeAmortization",
)

_MISSING = object()


# ---------------------------------------------------------------------------
# Small validation helpers
# ---------------------------------------------------------------------------


def _optional_text(value, path):
    if value is None:
        return None
    return require_text(value, path)


def _period(value, path):
    ids.parse_period(value, path)
    return value


def _month_of_date(value, path):
    return ids.period_of_date(ids.parse_date(value, path))


def _amount(value, path, scale):
    """Parse a non-negative amount string and normalise it to ``scale`` digits."""
    amount = parse_amount_text(value, path)
    if fraction_digits(value) > scale:
        fail(
            E_BATCH_INPUT,
            path,
            "amount has more fractional digits than the policy scale",
        )
    return format_amount(quantize_amount(amount, scale, "HALF_UP", path), scale)


def _plain(value):
    return format(value, "f")


def _signed_amount(value, scale):
    if value == 0:
        return format_amount(quantize_amount(decimal.Decimal(0), scale, "HALF_UP"), scale)
    return format_amount(value, scale)


def _exact_add(left, right):
    """Exact Decimal addition independent of the process-wide context."""
    precision = max(len(left.as_tuple().digits), len(right.as_tuple().digits)) + 8
    context = decimal.Context(prec=max(precision, 32), rounding=decimal.ROUND_HALF_UP)
    with decimal.localcontext(context):
        return left + right


def _exact_subtract(left, right):
    precision = max(len(left.as_tuple().digits), len(right.as_tuple().digits)) + 8
    context = decimal.Context(prec=max(precision, 32), rounding=decimal.ROUND_HALF_UP)
    with decimal.localcontext(context):
        return left - right


def _parse_policy(obj, path):
    require_object(obj, path)
    check_fields(
        obj,
        ("scale", "rounding", "amortizationMethod", "startRule", "endRule"),
        path,
        allowed=POLICY_FIELDS,
    )
    scale = require_int(obj["scale"], path + "/scale", minimum=0)
    rounding = require_enum(obj["rounding"], ROUNDING_MODES, path + "/rounding")
    method = require_enum(
        obj["amortizationMethod"], METHODS, path + "/amortizationMethod"
    )
    start_rule = require_enum(obj["startRule"], START_RULES, path + "/startRule")
    end_rule = require_enum(obj["endRule"], END_RULES, path + "/endRule")
    return {
        "scale": scale,
        "rounding": rounding,
        "amortizationMethod": method,
        "startRule": start_rule,
        "endRule": end_rule,
        "usageAccounts": _parse_usage_accounts(obj.get("usageAccounts"), path + "/usageAccounts"),
    }


def _parse_usage_accounts(value, path):
    if value is None:
        return []
    items = []
    seen = set()
    for index, raw in enumerate(require_array(value, path)):
        item_path = "%s/%d" % (path, index)
        require_object(raw, item_path)
        check_fields(raw, ("usage",), item_path, allowed=USAGE_ACCOUNT_FIELDS)
        usage = ids.require_id(raw["usage"], item_path + "/usage")
        if usage in seen:
            fail(E_BATCH_INPUT, item_path + "/usage", "duplicate usage mapping")
        seen.add(usage)
        expense = raw.get("expenseAccountCode")
        accumulated = raw.get("accumulatedAmortizationCode")
        items.append(
            {
                "usage": usage,
                "expenseAccountCode": (
                    None
                    if expense is None
                    else ids.require_id(expense, item_path + "/expenseAccountCode")
                ),
                "accumulatedAmortizationCode": (
                    None
                    if accumulated is None
                    else ids.require_id(
                        accumulated,
                        item_path + "/accumulatedAmortizationCode",
                    )
                ),
            }
        )
    items.sort(key=lambda item: item["usage"])
    return items


def _parse_accounts(value, path):
    if value is None:
        return []
    items = []
    seen = set()
    for index, raw in enumerate(require_array(value, path)):
        item_path = "%s/%d" % (path, index)
        require_object(raw, item_path)
        check_fields(raw, ("code",), item_path, allowed=ACCOUNT_FIELDS)
        code = ids.require_id(raw["code"], item_path + "/code")
        if code in seen:
            fail(E_BATCH_INPUT, item_path + "/code", "duplicate account code")
        seen.add(code)
        items.append(
            {
                "code": code,
                "name": _optional_text(raw.get("name"), item_path + "/name"),
            }
        )
    items.sort(key=lambda item: item["code"])
    return items


def _schedule_of(policy, in_service_period, term_months):
    """Derive the amortization schedule from the explicit start/end rules.

    The last amortization month is ``startMonth + termMonths - 1`` exactly as in
    the monthly path. ``MATURITY_MONTH`` makes the maturity month the last
    amortization month; ``MONTH_BEFORE_MATURITY`` makes it the following month.
    The batch path derives the maturity month from the term instead of asking the
    host for a redundant date.
    """
    if policy["startRule"] == "IN_SERVICE_MONTH":
        start = in_service_period
    else:
        start = snap.next_period(in_service_period)
    last = snap.add_months(start, term_months - 1)
    maturity = last if policy["endRule"] == "MATURITY_MONTH" else snap.next_period(last)
    return {
        "startMonth": start,
        "lastAmortizationMonth": last,
        "maturityMonth": maturity,
    }


def _closing_months(schedule, period):
    """Number of amortization months accrued through the end of ``period``."""
    start = snap.month_index(schedule["startMonth"])
    last = snap.month_index(schedule["lastAmortizationMonth"])
    index = snap.month_index(period)
    if index < start:
        return 0
    if index > last:
        return last - start + 1
    return index - start + 1


def _deterministic_uuid(*parts):
    digest = bytearray(hashlib.sha256(canonical_bytes(list(parts))).digest()[:16])
    digest[6] = (digest[6] & 0x0F) | 0x40
    digest[8] = (digest[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(digest)))


# ---------------------------------------------------------------------------
# Item row normalisation
# ---------------------------------------------------------------------------


def _validate_item_contract(obj, path, require_full, effective_period, policy):
    """Validate document-level field contracts for one raw item row.

    Runs for every row (including duplicate / business-conflict rows) before any
    row-level business downgrade, so a null/type/format/enum/mutual-exclusion
    violation always rejects the whole document instead of being masked by a
    duplicate id or a non-positive term.
    """
    require_object(obj, path)
    for key, value in obj.items():
        if value is None and key not in (
            "expenseAccountCode",
            "accumulatedAmortizationCode",
        ):
            fail(
                E_BATCH_INPUT,
                path + "/" + key,
                "explicit null is not accepted; omit the field instead",
            )
    if "objectName" in obj:
        require_text(obj["objectName"], path + "/objectName")
    if "category" in obj:
        require_enum(obj["category"], CATEGORIES, path + "/category")
    if "usage" in obj:
        ids.require_id(obj["usage"], path + "/usage")
    for key in _ITEM_AMOUNT_FIELDS:
        if key in obj:
            parse_amount_text(obj[key], path + "/" + key)
    if "termMonths" in obj:
        require_int(obj["termMonths"], path + "/termMonths")
    has_period = "inServicePeriod" in obj
    has_date = "inServiceDate" in obj
    if has_period and has_date:
        fail(
            E_BATCH_INPUT,
            path,
            "inServicePeriod and inServiceDate are mutually exclusive",
        )
    if require_full and not (has_period or has_date):
        fail(
            E_BATCH_INPUT,
            path,
            "inServicePeriod or inServiceDate is required",
        )
    if has_period:
        _period(obj["inServicePeriod"], path + "/inServicePeriod")
    if has_date:
        _month_of_date(obj["inServiceDate"], path + "/inServiceDate")
    if "baselinePeriod" in obj:
        _period(obj["baselinePeriod"], path + "/baselinePeriod")
    baseline_fields = any(
        key in obj
        for key in (
            "baselinePeriod",
            "baselineCumulativeAmortization",
            "baselineSource",
        )
    )
    if baseline_fields:
        if "baselineCumulativeAmortization" not in obj:
            fail(
                E_BATCH_INPUT,
                path,
                (
                    "baselineCumulativeAmortization is required when baseline "
                    "fields are supplied"
                ),
            )
        cumulative = parse_amount_text(
            obj["baselineCumulativeAmortization"],
            path + "/baselineCumulativeAmortization",
        )
        baseline_period = obj.get("baselinePeriod")
        if baseline_period is None:
            baseline_period = snap.previous_period(effective_period)
        else:
            baseline_period = _period(
                baseline_period, path + "/baselinePeriod"
            )
        if snap.month_index(baseline_period) >= snap.month_index(
            effective_period
        ):
            fail(
                E_BATCH_INPUT,
                path + "/baselinePeriod",
                "the baseline period must precede the effective period",
            )
        source = obj.get("baselineSource")
        if source is not None:
            source = require_enum(
                source, BASELINE_SOURCES, path + "/baselineSource"
            )
        months = None
        if (
            policy is not None
            and "termMonths" in obj
            and ("inServicePeriod" in obj or "inServiceDate" in obj)
        ):
            in_service = (
                _period(obj["inServicePeriod"], path + "/inServicePeriod")
                if "inServicePeriod" in obj
                else _month_of_date(
                    obj["inServiceDate"], path + "/inServiceDate"
                )
            )
            start = (
                in_service
                if policy["startRule"] == "IN_SERVICE_MONTH"
                else snap.next_period(in_service)
            )
            term = obj["termMonths"]
            baseline_index = snap.month_index(baseline_period)
            start_index = snap.month_index(start)
            if baseline_index < start_index:
                months = 0
            else:
                elapsed = baseline_index - start_index + 1
                # A non-positive term is a row-level business error, but the
                # baseline still sits after the start month, so require the
                # opening source instead of letting the invalid term hide it.
                months = min(term, elapsed) if term >= 1 else elapsed
        if months is not None and months == 0 and cumulative != 0:
            fail(
                E_BATCH_INPUT,
                path + "/baselineCumulativeAmortization",
                (
                    "a non-zero opening cannot precede the first "
                    "amortization month"
                ),
            )
        if source is None:
            if cumulative != 0:
                fail(
                    E_BATCH_INPUT,
                    path + "/baselineSource",
                    "baselineSource is required for a non-zero opening cumulative",
                )
            if months is not None and months > 0:
                fail(
                    E_BATCH_INPUT,
                    path + "/baselineSource",
                    (
                        "baselineSource is required when the baseline period "
                        "already has amortization months"
                    ),
                )
        else:
            if source == "initial_zero" and cumulative != 0:
                fail(
                    E_BATCH_INPUT,
                    path + "/baselineSource",
                    "initial_zero requires a zero opening cumulative",
                )
            if source == "initial_zero" and months is not None and months > 0:
                fail(
                    E_BATCH_INPUT,
                    path + "/baselineSource",
                    (
                        "initial_zero requires a baseline period before the "
                        "first amortization month"
                    ),
                )
    for key in ("expenseAccountCode", "accumulatedAmortizationCode"):
        if key in obj and obj[key] is not None:
            ids.require_id(obj[key], path + "/" + key)


def _split_service(obj, path):
    """Read exactly one of ``inServicePeriod`` / ``inServiceDate``."""
    period = obj.get("inServicePeriod", _MISSING)
    date = obj.get("inServiceDate", _MISSING)
    if period is not _MISSING and date is not _MISSING:
        fail(
            E_BATCH_INPUT,
            path,
            "inServicePeriod and inServiceDate are mutually exclusive",
        )
    if period is not _MISSING:
        return _period(period, path + "/inServicePeriod")
    if date is not _MISSING:
        return _month_of_date(date, path + "/inServiceDate")
    return _MISSING


def _parse_item_row(obj, path, require_full):
    """Parse one input row into a partial fact set (``_MISSING`` when absent)."""
    require_object(obj, path)
    required = ("objectId",)
    if require_full:
        required = (
            "objectId",
            "category",
            "usage",
            "originalAmount",
            "residualValue",
            "termMonths",
            "baselineCumulativeAmortization",
        )
    check_fields(obj, required, path, allowed=ITEM_FIELDS)

    def _opt(key):
        value = obj.get(key, _MISSING)
        return _MISSING if value is None else value

    row = {
        "objectId": ids.require_id(obj["objectId"], path + "/objectId"),
        "objectName": _opt("objectName"),
        "category": _opt("category"),
        "usage": _opt("usage"),
        "originalAmount": _opt("originalAmount"),
        "residualValue": _opt("residualValue"),
        "termMonths": _opt("termMonths"),
        "inServicePeriod": _split_service(obj, path),
        "expenseAccountCode": obj.get("expenseAccountCode", _MISSING),
        "accumulatedAmortizationCode": obj.get(
            "accumulatedAmortizationCode", _MISSING
        ),
        "baselinePeriod": _opt("baselinePeriod"),
        "baselineCumulativeAmortization": _opt("baselineCumulativeAmortization"),
        "baselineSource": _opt("baselineSource"),
        "path": path,
    }
    return row


def _row_has_baseline(row):
    return (
        row["baselineCumulativeAmortization"] is not _MISSING
        or row["baselinePeriod"] is not _MISSING
        or row["baselineSource"] is not _MISSING
    )


def _resolve_revision(
    row,
    base,
    policy,
    effective_period,
    scale,
    allow_projected=False,
):
    """Build the stored revision for one item row.

    ``base`` is the revision being amended/extended (``None`` for a new item).
    Calendars and amounts are validated here; a carried baseline is kept exactly
    as supplied. The baseline month count is always derived from the schedule so
    it cannot disagree with the stored terms.
    """
    path = row["path"]
    category = row["category"]
    if category is _MISSING:
        category = base["category"] if base is not None else _MISSING
    if category is _MISSING:
        fail(E_BATCH_INPUT, path, "category is required")
    category = require_enum(category, CATEGORIES, path + "/category")

    usage = row["usage"]
    if usage is _MISSING:
        usage = base["usage"] if base is not None else _MISSING
    if usage is _MISSING:
        fail(E_BATCH_INPUT, path, "usage is required")
    usage = ids.require_id(usage, path + "/usage")

    name = row["objectName"]
    if name is _MISSING:
        name = base["objectName"] if base is not None else None
    elif name is not None:
        name = require_text(name, path + "/objectName")

    in_service = row["inServicePeriod"]
    if in_service is _MISSING:
        in_service = base["inServicePeriod"] if base is not None else _MISSING
    if in_service is _MISSING:
        fail(E_BATCH_INPUT, path, "inServicePeriod or inServiceDate is required")

    term = row["termMonths"]
    if term is _MISSING:
        term = base["termMonths"] if base is not None else _MISSING
    term = require_int(term, path + "/termMonths", minimum=1)

    if row["originalAmount"] is _MISSING and base is None:
        fail(
            E_BATCH_INPUT,
            path + "/originalAmount",
            "originalAmount is required",
        )
    original = (
        _amount(row["originalAmount"], path + "/originalAmount", scale)
        if row["originalAmount"] is not _MISSING
        else base["originalAmount"]
    )

    if row["residualValue"] is _MISSING and base is None:
        fail(E_BATCH_INPUT, path + "/residualValue", "residualValue is required")
    residual = (
        _amount(row["residualValue"], path + "/residualValue", scale)
        if row["residualValue"] is not _MISSING
        else base["residualValue"]
    )

    schedule = _schedule_of(policy, in_service, term)

    if _row_has_baseline(row):
        if row["baselineCumulativeAmortization"] is _MISSING:
            fail(
                E_BATCH_INPUT,
                path,
                "a new baseline needs baselineCumulativeAmortization",
            )
        baseline_period = row["baselinePeriod"]
        if baseline_period is _MISSING:
            baseline_period = snap.previous_period(effective_period)
        else:
            baseline_period = _period(baseline_period, path + "/baselinePeriod")
        if snap.month_index(baseline_period) >= snap.month_index(effective_period):
            fail(
                E_BATCH_INPUT,
                path + "/baselinePeriod",
                "the baseline period must precede the effective period",
            )
        cumulative = _amount(
            row["baselineCumulativeAmortization"],
            path + "/baselineCumulativeAmortization",
            scale,
        )
        source = row["baselineSource"]
        months = _closing_months(schedule, baseline_period)
        if source is _MISSING:
            if parse_amount_text(cumulative, path) == 0 and months == 0:
                source = "initial_zero"
            else:
                fail(
                    E_BATCH_INPUT,
                    path + "/baselineSource",
                    "baselineSource is required for a non-zero opening",
                )
        else:
            source = require_enum(
                source,
                STORED_BASELINE_SOURCES if allow_projected else BASELINE_SOURCES,
                path + "/baselineSource",
            )
        if source == "initial_zero" and (
            parse_amount_text(cumulative, path) != 0 or months != 0
        ):
            fail(
                E_BATCH_INPUT,
                path + "/baselineSource",
                "initial_zero requires a zero opening cumulative and zero months",
            )
        if months == 0 and parse_amount_text(cumulative, path) != 0:
            fail(
                E_BATCH_INPUT,
                path + "/baselineCumulativeAmortization",
                (
                    "a non-zero opening cannot precede the first amortization "
                    "month; check the in-service period, the term and the baseline"
                ),
            )
    else:
        if base is None:
            fail(
                E_BATCH_INPUT,
                path,
                "baselineCumulativeAmortization is required",
            )
        baseline_period = base["baselinePeriod"]
        cumulative = base["baselineCumulativeAmortization"]
        source = base["baselineSource"]
        months = _closing_months(schedule, baseline_period)

    def _account(value, fallback_key):
        if value is _MISSING:
            return base[fallback_key] if base is not None else None
        if value is None:
            return None
        return ids.require_id(value, path + "/" + fallback_key)

    return {
        "effectivePeriod": effective_period,
        "objectName": name,
        "category": category,
        "usage": usage,
        "originalAmount": original,
        "residualValue": residual,
        "termMonths": term,
        "inServicePeriod": in_service,
        "expenseAccountCode": _account(
            row["expenseAccountCode"], "expenseAccountCode"
        ),
        "accumulatedAmortizationCode": _account(
            row["accumulatedAmortizationCode"], "accumulatedAmortizationCode"
        ),
        "baselinePeriod": baseline_period,
        "baselineMonthsAmortized": months,
        "baselineCumulativeAmortization": cumulative,
        "baselineSource": source,
    }


# ---------------------------------------------------------------------------
# Document parsing
# ---------------------------------------------------------------------------


def parse_batch_document(obj, action, lenient=False):
    """Normalise one batch JSON document for ``init`` / ``add`` / ``update``."""
    path = "/"
    require_object(obj, path)
    require_full = action in ("init", "add")
    required = ["schemaVersion", "companyId", "ledgerId", "currency", "periodId", "items"]
    if action == "init":
        required.append("policy")
    if action in ("add", "update"):
        required.append("effectivePeriod")
    check_fields(obj, tuple(required), path, allowed=DOCUMENT_FIELDS)
    if obj["schemaVersion"] != VERSION_BASIS:
        fail(
            E.E_VERSION_UNSUPPORTED,
            "/schemaVersion",
            "unsupported batch document version",
        )
    company = ids.require_id(obj["companyId"], "/companyId")
    ledger = ids.require_id(obj["ledgerId"], "/ledgerId")
    currency = ids.require_currency(obj["currency"], "/currency")
    document_period = _period(obj["periodId"], "/periodId")
    if "effectivePeriod" in obj and obj["effectivePeriod"] is None:
        fail(
            E.E_STRUCT_MISSING_FIELD,
            "/effectivePeriod",
            "effectivePeriod must not be null",
        )
    effective_period = obj.get("effectivePeriod")
    if effective_period is None:
        effective_period = document_period
    else:
        effective_period = _period(effective_period, "/effectivePeriod")
    policy = _parse_policy(obj["policy"], "/policy") if "policy" in obj else None
    accounts = _parse_accounts(obj.get("accounts"), "/accounts")
    items = require_array(obj["items"], "/items")
    if not items:
        fail(E_BATCH_INPUT, "/items", "at least one amortizable item is required")
    rows = []
    seen = set()
    for index, raw in enumerate(items):
        _validate_item_contract(
            raw, "/items/%d" % index, require_full, effective_period, policy
        )
        row = _parse_item_row(raw, "/items/%d" % index, require_full)
        if row["objectId"] in seen and not lenient:
            fail(E_BATCH_DUPLICATE, "/items/%d/objectId" % index, "duplicate objectId")
        seen.add(row["objectId"])
        rows.append(row)
    return {
        "companyId": company,
        "ledgerId": ledger,
        "currency": currency,
        "periodId": document_period,
        "effectivePeriod": effective_period,
        "policy": policy,
        "accounts": accounts,
        "rows": rows,
    }


# ---------------------------------------------------------------------------
# Stored basis construction and merging
# ---------------------------------------------------------------------------


def _row_block(object_id, object_name, effective_period, baseline_period, error):
    return {
        "objectId": object_id,
        "objectName": object_name,
        "effectivePeriod": effective_period,
        "baselinePeriod": baseline_period,
        "clearedFrom": None,
        "error": {
            "code": error.code,
            "path": error.path,
            "message": error.message,
        },
    }


def _build_basis(doc, lenient=False):
    policy = doc["policy"]
    if policy is None:
        fail(E_BATCH_INPUT, "/policy", "policy is required")
    scale = policy["scale"]
    for row in doc["rows"]:
        # Validate amount scale/format for every row before business conflicts
        # (duplicate ids, non-positive terms) can downgrade anything.
        for key in _ITEM_AMOUNT_FIELDS:
            if row[key] is not _MISSING:
                _amount(row[key], row["path"] + "/" + key, scale)
    by_id = {}
    for row in doc["rows"]:
        by_id.setdefault(row["objectId"], []).append(row)
    duplicate_ids = {
        object_id for object_id, rows in by_id.items() if len(rows) > 1
    }
    blocked = []
    if duplicate_ids and not lenient:
        fail(E_BATCH_DUPLICATE, "/items", "duplicate objectId")
    for object_id in sorted(duplicate_ids):
        first = by_id[object_id][0]
        name = None if first["objectName"] is _MISSING else first["objectName"]
        blocked.append(
            _row_block(
                object_id,
                name,
                doc["effectivePeriod"],
                None,
                EfsError(
                    E_BATCH_DUPLICATE,
                    first["path"] + "/objectId",
                    "duplicate objectId with conflicting facts",
                ),
            )
        )
    records = []
    for row in doc["rows"]:
        if row["objectId"] in duplicate_ids:
            continue
        try:
            revision = _resolve_revision(
                row, None, policy, doc["effectivePeriod"], policy["scale"]
            )
        except EfsError as error:
            # Only a business row-level range conflict (e.g. non-positive
            # termMonths) is downgraded. Contract errors (missing/null/type/
            # scale/amount formats) must reject the whole document instead of
            # being accepted as a partial batch.
            if not lenient or error.code != E.E_VALUE_RANGE:
                raise
            name = None if row["objectName"] is _MISSING else row["objectName"]
            baseline = (
                None
                if row["baselinePeriod"] is _MISSING
                else row["baselinePeriod"]
            )
            blocked.append(
                _row_block(
                    row["objectId"],
                    name,
                    doc["effectivePeriod"],
                    baseline,
                    error,
                )
            )
            continue
        records.append(
            {
                "objectId": row["objectId"],
                "objectName": revision["objectName"],
                "revisions": [revision],
            }
        )
    records.sort(key=lambda item: item["objectId"])
    basis = {
        "schemaVersion": VERSION_BASIS,
        "moduleVersion": MODULE_VERSION,
        "companyId": doc["companyId"],
        "ledgerId": doc["ledgerId"],
        "currency": doc["currency"],
        "policy": policy,
        "accounts": doc["accounts"],
        "accountRevisions": (
            [
                {
                    "effectivePeriod": doc["effectivePeriod"],
                    "accounts": doc["accounts"],
                }
            ]
            if doc["accounts"]
            else []
        ),
        "blockedRows": blocked,
        "items": records,
    }
    return (basis, blocked) if lenient else basis


def _latest_revision(record):
    return record["revisions"][-1]


def _select_revision(record, period):
    selected = None
    target = snap.month_index(period)
    for revision in record["revisions"]:
        if snap.month_index(revision["effectivePeriod"]) <= target:
            selected = revision
    return selected


def _changed_fields(left, right):
    return sorted(key for key in REVISION_FIELDS if left.get(key) != right.get(key))


def _same_calculation(left, right):
    return {
        key: value for key, value in left.items() if key != "effectivePeriod"
    } == {key: value for key, value in right.items() if key != "effectivePeriod"}


def _mode_add(basis, doc, archived_blocked_before=None):
    if doc["policy"] is not None and doc["policy"] != basis["policy"]:
        fail(
            E_BATCH_CONFLICT,
            "/policy",
            "the account set policy is established by init and cannot change through add",
        )
    by_id = {record["objectId"]: record for record in basis["items"]}
    merged = list(basis["items"])
    changed = False
    added_ids = set()
    for row in doc["rows"]:
        if row["objectId"] in by_id:
            existing = by_id[row["objectId"]]
            candidate = _resolve_revision(
                row,
                None,
                basis["policy"],
                doc["effectivePeriod"],
                basis["policy"]["scale"],
            )
            # An add replay is idempotent when it matches any recorded revision,
            # including an original revision that a later same-period update
            # replaced (kept in ``supersededRevisions`` for replay recognition).
            known = list(existing["revisions"]) + list(
                existing.get("supersededRevisions", [])
            )
            if any(candidate == revision for revision in known):
                continue
            fail(
                E_BATCH_CONFLICT,
                row["path"] + "/objectId",
                (
                    "object %s already exists with different facts (%s); list it "
                    "under action=update to record a change"
                    % (
                        row["objectId"],
                        ", ".join(
                            _changed_fields(candidate, _latest_revision(existing))
                        ),
                    )
                ),
            )
        revision = _resolve_revision(
            row,
            None,
            basis["policy"],
            doc["effectivePeriod"],
            basis["policy"]["scale"],
        )
        record = {
            "objectId": row["objectId"],
            "objectName": revision["objectName"],
            "revisions": [revision],
        }
        merged.append(record)
        by_id[record["objectId"]] = record
        changed = True
        added_ids.add(record["objectId"])
    merged.sort(key=lambda item: item["objectId"])
    if not changed:
        # A pure replay of existing facts must not rewrite the account catalog
        # or any other current state; only a real addition adopts doc["accounts"].
        return basis
    blocked = []
    for block in basis.get("blockedRows", []):
        if block["objectId"] not in added_ids:
            blocked.append(block)
            continue
        block_effective = block.get("effectivePeriod")
        archived = bool(
            archived_blocked_before
            and archived_blocked_before(
                block["objectId"], doc["effectivePeriod"]
            )
        )
        if (
            block_effective is not None
            and snap.month_index(doc["effectivePeriod"])
            <= snap.month_index(block_effective)
            and not archived
        ):
            # Corrected no later than the blocked period itself and no earlier
            # saved run ever reported this block: drop it. If an older run did
            # report it, the block stays active for those historical periods.
            continue
        cleared = dict(block)
        previous = cleared.get("clearedFrom")
        if previous is None or snap.month_index(
            doc["effectivePeriod"]
        ) < snap.month_index(previous):
            cleared["clearedFrom"] = doc["effectivePeriod"]
        blocked.append(cleared)
    return _with_items(
        basis,
        merged,
        doc["accounts"],
        doc["effectivePeriod"],
        blocked_rows=blocked,
    )


def _carried_baseline(record, basis, effective_period):
    """Derive a baseline at ``effectivePeriod - 1`` from the in-force revision.

    This keeps the effective month's opening equal to the previously computed
    closing, so a recorded change never rewrites an earlier month. The result is
    tagged ``projected`` unless it is exactly a confirmed baseline month.
    """
    scale = basis["policy"]["scale"]
    previous = snap.previous_period(effective_period)
    latest = _latest_revision(record)
    prior = _select_revision(record, previous)
    if prior is None:
        if snap.month_index(latest["baselinePeriod"]) <= snap.month_index(previous):
            prior = latest
        else:
            fail(
                E_BATCH_CONFLICT,
                "/effectivePeriod",
                (
                    "cannot derive a carried baseline for object %s before %s; "
                    "supply baselinePeriod, baselineCumulativeAmortization and "
                    "baselineSource explicitly"
                    % (record["objectId"], effective_period)
                ),
            )
    cumulative = _state_at(prior, basis["policy"], previous)
    if (
        prior["baselinePeriod"] == previous
        and prior["baselineSource"] in BASELINE_SOURCES
    ):
        source = prior["baselineSource"]
    else:
        source = "projected"
    return previous, format_amount(cumulative, scale), source


def _mode_update(basis, doc):
    if doc["policy"] is not None and doc["policy"] != basis["policy"]:
        fail(
            E_BATCH_CONFLICT,
            "/policy",
            "the account set policy cannot change through update",
        )
    by_id = {record["objectId"]: record for record in basis["items"]}
    rows_by_id = {row["objectId"]: row for row in doc["rows"]}
    for row in doc["rows"]:
        if row["objectId"] not in by_id:
            fail(
                E_BATCH_CONFLICT,
                row["path"] + "/objectId",
                "object %s is not recorded; use action=add" % row["objectId"],
            )
    effective_period = doc["effectivePeriod"]
    merged = []
    for record in basis["items"]:
        row = rows_by_id.get(record["objectId"])
        if row is None:
            merged.append(record)
            continue
        latest = _latest_revision(record)
        if snap.month_index(effective_period) < snap.month_index(
            latest["effectivePeriod"]
        ):
            fail(
                E_BATCH_CONFLICT,
                row["path"] + "/effectivePeriod",
                (
                    "effectivePeriod %s precedes the latest recorded revision %s "
                    "for object %s"
                    % (
                        effective_period,
                        latest["effectivePeriod"],
                        record["objectId"],
                    )
                ),
            )
        same_month = snap.month_index(effective_period) == snap.month_index(
            latest["effectivePeriod"]
        )
        if _row_has_baseline(row) or same_month:
            # A same-period revision keeps the currently in-force confirmed
            # baseline; only a later effective period carries the state from
            # ``effectivePeriod - 1``. Otherwise a rename-only correction would
            # silently discard a confirmed opening recorded at this period.
            revision = _resolve_revision(
                row,
                latest,
                basis["policy"],
                effective_period,
                basis["policy"]["scale"],
            )
        else:
            baseline_period, cumulative, source = _carried_baseline(
                record, basis, effective_period
            )
            carried = dict(row)
            carried["baselinePeriod"] = baseline_period
            carried["baselineCumulativeAmortization"] = cumulative
            carried["baselineSource"] = source
            revision = _resolve_revision(
                carried,
                latest,
                basis["policy"],
                effective_period,
                basis["policy"]["scale"],
                allow_projected=True,
            )
        revisions = list(record["revisions"])
        archived = list(record.get("supersededRevisions", []))
        if revision == latest:
            # An identical revision is a replay; keep the memory minimal.
            revisions = list(record["revisions"])
        elif snap.month_index(effective_period) == snap.month_index(
            latest["effectivePeriod"]
        ):
            # Same effective period: amend that revision in place, but keep the
            # replaced revision so an original add replay stays recognisable.
            if not any(item == latest for item in archived):
                archived.append(latest)
            revisions[-1] = revision
        elif not _same_calculation(revision, latest):
            revisions.append(revision)
        merged.append(
            {
                "objectId": record["objectId"],
                "objectName": revisions[-1]["objectName"],
                "revisions": revisions,
                "supersededRevisions": archived,
            }
        )
    merged.sort(key=lambda item: item["objectId"])
    return _with_items(
        basis,
        merged,
        doc["accounts"],
        doc["effectivePeriod"],
        blocked_rows=basis.get("blockedRows", []),
    )


def _with_items(basis, items, accounts, effective_period, blocked_rows=_MISSING):
    if blocked_rows is _MISSING:
        blocked_rows = basis.get("blockedRows", [])
    revisions = [dict(entry) for entry in basis.get("accountRevisions", [])]
    if accounts:
        entry = {"effectivePeriod": effective_period, "accounts": accounts}
        revisions = [
            item
            for item in revisions
            if item["effectivePeriod"] != effective_period
        ]
        revisions.append(entry)
        revisions.sort(key=lambda item: snap.month_index(item["effectivePeriod"]))
    latest = revisions[-1]["accounts"] if revisions else basis["accounts"]
    return {
        "schemaVersion": VERSION_BASIS,
        "moduleVersion": MODULE_VERSION,
        "companyId": basis["companyId"],
        "ledgerId": basis["ledgerId"],
        "currency": basis["currency"],
        "policy": basis["policy"],
        "accounts": latest,
        "accountRevisions": revisions,
        "blockedRows": blocked_rows,
        "items": items,
    }


def _accounts_for(basis, period):
    """The optional account catalog in force at ``period`` (never future ones)."""
    selected = []
    target = snap.month_index(period)
    for entry in basis.get("accountRevisions", []):
        if snap.month_index(entry["effectivePeriod"]) <= target:
            selected = entry["accounts"]
    return selected


def _parse_blocked_rows(value, path):
    if value is None:
        return []
    rows = []
    for index, raw in enumerate(require_array(value, path)):
        item_path = "%s/%d" % (path, index)
        require_object(raw, item_path)
        check_fields(
            raw,
            BLOCKED_ROW_REQUIRED_FIELDS,
            item_path,
            allowed=BLOCKED_ROW_FIELDS,
        )
        error = require_object(raw["error"], item_path + "/error")
        check_fields(error, BLOCKED_ERROR_FIELDS, item_path + "/error")
        rows.append(
            {
                "objectId": ids.require_id(raw["objectId"], item_path + "/objectId"),
                "objectName": _optional_text(
                    raw.get("objectName"), item_path + "/objectName"
                ),
                "effectivePeriod": _period(
                    raw["effectivePeriod"], item_path + "/effectivePeriod"
                ),
                "baselinePeriod": (
                    None
                    if raw["baselinePeriod"] is None
                    else _period(
                        raw["baselinePeriod"], item_path + "/baselinePeriod"
                    )
                ),
                "clearedFrom": (
                    None
                    if raw.get("clearedFrom") is None
                    else _period(
                        raw["clearedFrom"], item_path + "/clearedFrom"
                    )
                ),
                "error": {
                    "code": require_text(
                        error["code"], item_path + "/error/code"
                    ),
                    "path": require_text(
                        error["path"], item_path + "/error/path"
                    ),
                    "message": require_text(
                        error["message"], item_path + "/error/message"
                    ),
                },
            }
        )
    return rows


def validate_basis(obj, path="/basis"):
    """Strictly validate a stored basis document before using it."""
    require_object(obj, path)
    check_fields(obj, REQUIRED_BASIS_FIELDS, path, allowed=BASIS_FIELDS)
    if obj["schemaVersion"] != VERSION_BASIS:
        fail(E_BATCH_STATE, path + "/schemaVersion", "unsupported stored basis version")
    ids.require_module_version(obj["moduleVersion"], path + "/moduleVersion")
    ids.require_id(obj["companyId"], path + "/companyId")
    ids.require_id(obj["ledgerId"], path + "/ledgerId")
    ids.require_currency(obj["currency"], path + "/currency")
    policy = _parse_policy(obj["policy"], path + "/policy")
    accounts = _parse_accounts(obj.get("accounts"), path + "/accounts")
    items = []
    seen = set()
    for index, raw in enumerate(require_array(obj["items"], path + "/items")):
        item_path = "%s/items/%d" % (path, index)
        require_object(raw, item_path)
        check_fields(raw, ("objectId", "revisions"), item_path, allowed=RECORD_FIELDS)
        object_id = ids.require_id(raw["objectId"], item_path + "/objectId")
        if object_id in seen:
            fail(E_BATCH_STATE, item_path + "/objectId", "duplicate stored objectId")
        seen.add(object_id)
        revisions = []
        last_index = None
        record_name = _optional_text(
            raw.get("objectName"), item_path + "/objectName"
        )
        for rindex, raw_revision in enumerate(
            require_array(raw["revisions"], item_path + "/revisions")
        ):
            rpath = "%s/revisions/%d" % (item_path, rindex)
            require_object(raw_revision, rpath)
            check_fields(
                raw_revision,
                tuple(field for field in REVISION_FIELDS if field != "objectName"),
                rpath,
                allowed=REVISION_FIELDS,
            )
            revision = _validate_stored_revision(
                raw_revision, rpath, policy, record_name
            )
            index_value = snap.month_index(revision["effectivePeriod"])
            if last_index is not None and index_value <= last_index:
                fail(
                    E_BATCH_STATE,
                    rpath + "/effectivePeriod",
                    "object revisions must be strictly increasing",
                )
            last_index = index_value
            revisions.append(revision)
        if not revisions:
            fail(E_BATCH_STATE, item_path + "/revisions", "an object needs a revision")
        superseded = []
        for sindex, raw_revision in enumerate(
            require_array(
                raw.get("supersededRevisions", []),
                item_path + "/supersededRevisions",
            )
        ):
            spath = "%s/supersededRevisions/%d" % (item_path, sindex)
            require_object(raw_revision, spath)
            check_fields(
                raw_revision,
                tuple(field for field in REVISION_FIELDS if field != "objectName"),
                spath,
                allowed=REVISION_FIELDS,
            )
            superseded.append(
                _validate_stored_revision(raw_revision, spath, policy, record_name)
            )
        items.append(
            {
                "objectId": object_id,
                "objectName": revisions[-1]["objectName"],
                "revisions": revisions,
                "supersededRevisions": superseded,
            }
        )
    earliest = None
    for record in items:
        for revision in record["revisions"]:
            index_value = snap.month_index(revision["effectivePeriod"])
            if earliest is None or index_value < earliest[0]:
                earliest = (index_value, revision["effectivePeriod"])
    raw_account_revisions = obj.get("accountRevisions", _MISSING)
    if raw_account_revisions is _MISSING:
        # A basis written before catalog versioning keeps its one catalog as the
        # catalog in force from the earliest stored item revision.
        account_revisions = (
            [{"effectivePeriod": earliest[1], "accounts": accounts}]
            if accounts and earliest is not None
            else []
        )
    else:
        account_revisions = []
        last_index = None
        for index, raw_entry in enumerate(
            require_array(raw_account_revisions, path + "/accountRevisions")
        ):
            entry_path = "%s/accountRevisions/%d" % (path, index)
            require_object(raw_entry, entry_path)
            check_fields(raw_entry, ACCOUNT_REVISION_FIELDS, entry_path)
            effective = _period(
                raw_entry["effectivePeriod"], entry_path + "/effectivePeriod"
            )
            entry_accounts = _parse_accounts(
                raw_entry.get("accounts"), entry_path + "/accounts"
            )
            value = snap.month_index(effective)
            if last_index is not None and value < last_index:
                fail(
                    E_BATCH_STATE,
                    entry_path + "/effectivePeriod",
                    "account revisions must be non-decreasing in effective period",
                )
            last_index = value
            account_revisions.append(
                {"effectivePeriod": effective, "accounts": entry_accounts}
            )
    latest_accounts = (
        account_revisions[-1]["accounts"] if account_revisions else accounts
    )
    blocked_rows = _parse_blocked_rows(
        obj.get("blockedRows"), path + "/blockedRows"
    )
    return {
        "schemaVersion": VERSION_BASIS,
        "moduleVersion": obj["moduleVersion"],
        "companyId": obj["companyId"],
        "ledgerId": obj["ledgerId"],
        "currency": obj["currency"],
        "policy": policy,
        "accounts": latest_accounts,
        "accountRevisions": account_revisions,
        "blockedRows": blocked_rows,
        "items": items,
    }


def _validate_stored_revision(raw, path, policy, record_name=None):
    revision = dict(raw)
    revision["effectivePeriod"] = _period(raw["effectivePeriod"], path + "/effectivePeriod")
    revision["objectName"] = _optional_text(
        raw.get("objectName", record_name), path + "/objectName"
    )
    revision["category"] = require_enum(
        raw["category"], CATEGORIES, path + "/category"
    )
    revision["usage"] = ids.require_id(raw["usage"], path + "/usage")
    revision["inServicePeriod"] = _period(
        raw["inServicePeriod"], path + "/inServicePeriod"
    )
    revision["termMonths"] = require_int(
        raw["termMonths"], path + "/termMonths", minimum=1
    )
    revision["originalAmount"] = _amount(
        raw["originalAmount"], path + "/originalAmount", policy["scale"]
    )
    revision["residualValue"] = _amount(
        raw["residualValue"], path + "/residualValue", policy["scale"]
    )
    revision["baselinePeriod"] = _period(
        raw["baselinePeriod"], path + "/baselinePeriod"
    )
    revision["baselineMonthsAmortized"] = require_int(
        raw["baselineMonthsAmortized"],
        path + "/baselineMonthsAmortized",
        minimum=0,
        maximum=revision["termMonths"],
    )
    revision["baselineCumulativeAmortization"] = _amount(
        raw["baselineCumulativeAmortization"],
        path + "/baselineCumulativeAmortization",
        policy["scale"],
    )
    revision["baselineSource"] = require_enum(
        raw["baselineSource"], STORED_BASELINE_SOURCES, path + "/baselineSource"
    )
    for key in ("expenseAccountCode", "accumulatedAmortizationCode"):
        value = raw[key]
        revision[key] = None if value is None else ids.require_id(value, path + "/" + key)
    if snap.month_index(revision["baselinePeriod"]) >= snap.month_index(
        revision["effectivePeriod"]
    ):
        fail(
            E_BATCH_STATE,
            path + "/baselinePeriod",
            "the baseline period must precede the effective period",
        )
    schedule = _schedule_of(
        policy, revision["inServicePeriod"], revision["termMonths"]
    )
    expected = _closing_months(schedule, revision["baselinePeriod"])
    if expected != revision["baselineMonthsAmortized"]:
        fail(
            E_BATCH_STATE,
            path + "/baselineMonthsAmortized",
            "the stored baseline months do not match the stored schedule",
        )
    if revision["baselineSource"] == "initial_zero" and (
        parse_amount_text(revision["baselineCumulativeAmortization"], path) != 0
        or revision["baselineMonthsAmortized"] != 0
    ):
        fail(
            E_BATCH_STATE,
            path + "/baselineSource",
            "initial_zero requires a zero stored opening",
        )
    return revision


# ---------------------------------------------------------------------------
# State store
# ---------------------------------------------------------------------------


def _installation_root():
    scripts = os.path.realpath(os.path.dirname(os.path.abspath(__file__)))
    candidate = scripts
    core = None
    for _ in range(6):
        if os.path.isdir(os.path.join(candidate, "efs_core")):
            core = os.path.realpath(candidate)
            break
        parent = os.path.dirname(candidate)
        if parent == candidate:
            break
        candidate = parent
    skill = os.path.dirname(scripts)
    if core is None:
        return skill
    # The installation is the common root of the entry directory and the
    # bundled public layer: ``<repo>`` in a source tree, the package directory
    # in an installed layout (``<package>/scripts`` holds both).
    try:
        return os.path.commonpath([skill, core])
    except ValueError:  # pragma: no cover - different drives on Windows
        return core


def _inside_installation(resolved, install):
    """True when ``resolved`` is the installation root or lives inside it.

    ``realpath`` alone is not enough on a case-insensitive filesystem: a path
    spelled with different letter case can still be the same directory. Walking
    the existing ancestors and comparing inodes with ``os.path.samefile``
    catches case and symlink aliases; the normcase prefix check is a fallback
    for a not-yet-created path.
    """
    current = resolved
    while True:
        if os.path.exists(current):
            try:
                if os.path.samefile(current, install):
                    return True
            except OSError:  # pragma: no cover - raced or unreadable ancestor
                pass
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    normal_resolved = os.path.normcase(resolved)
    normal_install = os.path.normcase(install)
    return normal_resolved == normal_install or normal_resolved.startswith(
        normal_install + os.sep
    )


def state_component(value):
    """Case-safe, reversible directory name for one business identifier.

    Identifiers are compared literally inside the stored files, but a
    case-insensitive filesystem would map ``ledger-005`` and ``LEDGER-005`` to
    the same directory, and the legal IDs ``.`` / ``..`` are path specials.
    Ordinary all-lowercase identifiers keep their readable name (backward
    compatible with earlier state roots); any identifier containing uppercase
    letters or equal to ``.`` / ``..`` is escaped as
    ``~<lowercase>--<case-mask-hex>``. ``~`` is not a legal identifier
    character, so an escaped name can never collide with a literal one, and the
    lowercase-plus-mask pair reconstructs the original identifier exactly.
    """
    if value == value.lower() and value not in (".", ".."):
        return value
    return escaped_component(value)


def escaped_component(value):
    """Always-escaped, collision-free path component for one identifier.

    For lowercase identifiers the mask is ``0``; uppercase letters set their
    position bits. Used as the alternate directory when a literal path is
    already occupied by a different identity on a case-insensitive filesystem.
    """
    mask = 0
    for index, character in enumerate(value):
        if "A" <= character <= "Z":
            mask |= 1 << index
    return "~%s--%x" % (value.lower(), mask)


def resolve_state_root(value):
    """Resolve a state root, refusing anything inside the installation tree."""
    if not value:
        fail(E.E_INPUT_REQUIRED, "/state", "an explicit state root is required")
    resolved = os.path.realpath(os.path.abspath(value))
    install = _installation_root()
    if _inside_installation(resolved, install):
        fail(
            E_BATCH_LAYOUT,
            "/state",
            (
                "the state root must live outside the skill installation directory; "
                "business memory inside the package would be lost on upgrade"
            ),
        )
    return resolved


def _atomic_write(path, data):
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    temp = os.path.join(
        directory, ".%s.tmp.%d.%s" % (os.path.basename(path), os.getpid(), uuid.uuid4().hex)
    )
    try:
        with open(temp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
    try:
        descriptor = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


class StateStore(object):
    """One account set's business memory under an explicit, isolated root."""

    def __init__(self, root, company_id, ledger_id, currency=None):
        self.root = resolve_state_root(root)
        self.company_id = ids.require_id(company_id, "/companyId")
        self.ledger_id = ids.require_id(ledger_id, "/ledgerId")
        self.currency = (
            None if currency is None else ids.require_currency(currency, "/currency")
        )
        self.encoded_directory = os.path.join(
            self.root,
            state_component(self.company_id),
            state_component(self.ledger_id),
            STATE_DIRNAME,
        )
        self.alt_directory = os.path.join(
            self.root,
            escaped_component(self.company_id),
            escaped_component(self.ledger_id),
            STATE_DIRNAME,
        )
        self.legacy_directory = self._legacy_directory()
        self.directory = self._active_directory()
        self.basis_path = os.path.join(self.directory, BASIS_NAME)
        self.lock_path = os.path.join(self.directory, LOCK_NAME)

    def _legacy_directory(self):
        """The old literal path used before collision-safe encoding, if safe."""
        for value in (self.company_id, self.ledger_id):
            if value in (".", "..") or os.sep in value or (
                os.altsep and os.altsep in value
            ):
                return None
        return os.path.join(
            self.root, self.company_id, self.ledger_id, STATE_DIRNAME
        )

    def _basis_belongs(self, directory):
        path = os.path.join(directory, BASIS_NAME)
        if not os.path.isfile(path):
            return False
        try:
            raw = load_path(path)
        except EfsError:
            return False
        return (
            isinstance(raw, dict)
            and raw.get("companyId") == self.company_id
            and raw.get("ledgerId") == self.ledger_id
        )

    def _active_directory(self):
        """Choose the directory that holds this exact literal identity.

        Preference: the encoded directory when it already belongs to this
        identity; otherwise an escaped alternate directory when the literal
        name is occupied by a different account (a case-insensitive physical
        alias of an old r2 upper-case ledger); otherwise a matching legacy
        literal directory (upgrade read); otherwise the encoded directory for
        a new account.
        """
        encoded_basis = os.path.join(self.encoded_directory, BASIS_NAME)
        alt_basis = os.path.join(self.alt_directory, BASIS_NAME)
        if os.path.isfile(encoded_basis):
            if self._basis_belongs(self.encoded_directory):
                return self.encoded_directory
            if os.path.isfile(alt_basis) and self._basis_belongs(
                self.alt_directory
            ):
                return self.alt_directory
            return self.alt_directory
        if self.legacy_directory and self._basis_belongs(
            self.legacy_directory
        ):
            return self.legacy_directory
        if os.path.isfile(alt_basis) and self._basis_belongs(
            self.alt_directory
        ):
            return self.alt_directory
        return self.encoded_directory

    @contextlib.contextmanager
    def lock(self, timeout=30.0):
        os.makedirs(self.directory, exist_ok=True)
        if fcntl is not None:
            handle = open(self.lock_path, "a+b")
            deadline = time.time() + timeout
            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.time() >= deadline:
                        handle.close()
                        fail(
                            E_BATCH_LOCK,
                            "/state",
                            "another writer holds the account set lock; retry later",
                        )
                    time.sleep(0.05)
            try:
                yield
            finally:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                finally:
                    handle.close()
            return
        # Portable fallback: an exclusive-create marker with a bounded wait.
        marker = self.lock_path + ".excl"
        deadline = time.time() + timeout
        while True:
            try:
                descriptor = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                break
            except FileExistsError:
                if time.time() >= deadline:
                    fail(
                        E_BATCH_LOCK,
                        "/state",
                        "another writer holds the account set lock; retry later",
                    )
                time.sleep(0.05)
        try:
            yield
        finally:
            os.close(descriptor)
            try:
                os.unlink(marker)
            except OSError:
                pass

    def read_basis(self):
        if not os.path.isfile(self.basis_path):
            return None
        basis = validate_basis(load_path(self.basis_path))
        if basis["companyId"] != self.company_id or basis["ledgerId"] != self.ledger_id:
            fail(
                E_BATCH_IDENTITY,
                "/basis",
                "the stored basis belongs to another company or ledger",
            )
        if self.currency is not None and basis["currency"] != self.currency:
            fail(E_BATCH_IDENTITY, "/basis/currency", "the stored currency differs")
        return basis

    def write_basis(self, basis):
        # An existing but invalid authoritative history must block any basis
        # mutation before files are written.
        self._read_block_history()
        data = canonical_bytes(basis) + b"\n"
        old = None
        if os.path.isfile(self.basis_path):
            with open(self.basis_path, "rb") as handle:
                old = handle.read()
            if old == data:
                return False
        try:
            temp = self._stage(self.basis_path, data)
            self._commit_staged(temp, self.basis_path, strict=True)
        except OSError as error:
            try:
                self._restore_file(self.basis_path, old)
            except OSError:
                pass
            fail(
                E_BATCH_STATE,
                self.basis_path,
                "could not durably write the basis: %s" % error,
            )
        return True

    def run_path(self, period_id):
        return os.path.join(self.directory, RUNS_DIRNAME, period_id + ".json")

    def write_run(self, result):
        data = canonical_bytes(result) + b"\n"
        path = self.run_path(result["periodId"])
        if os.path.isfile(path):
            with open(path, "rb") as handle:
                if handle.read() == data:
                    return False
        _atomic_write(path, data)
        return True

    def read_run(self, period_id):
        path = self.run_path(period_id)
        if not os.path.isfile(path):
            return None
        return load_path(path)

    def archived_blocked_before(self, object_id, before_period):
        """Legacy fallback: an already saved run earlier than ``before_period``
        reported ``object_id`` as blocked."""
        directory = os.path.join(self.directory, RUNS_DIRNAME)
        if not os.path.isdir(directory):
            return False
        target = snap.month_index(before_period)
        for name in sorted(os.listdir(directory)):
            if not name.endswith(".json"):
                continue
            try:
                if snap.month_index(name[:-5]) >= target:
                    continue
                data = load_path(os.path.join(directory, name))
            except EfsError:
                continue
            for item in data.get("blockedItems", []):
                if isinstance(item, dict) and item.get("objectId") == object_id:
                    return True
        return False

    def _block_history_path(self):
        return os.path.join(self.directory, BLOCK_HISTORY_NAME)

    def _txn_marker_path(self):
        return os.path.join(self.directory, TXN_MARKER_NAME)

    def _validate_history_applied(self, applied, path):
        if not isinstance(applied, dict):
            fail(E_BATCH_STATE, path, "blocked history applied must be an object")
        for object_id, periods in applied.items():
            ids.require_id(object_id, path + "/applied")
            if not isinstance(periods, list):
                fail(
                    E_BATCH_STATE,
                    path,
                    "blocked history entries must map an object id to a period list",
                )
            for value in periods:
                if type(value) is not str:
                    fail(
                        E_BATCH_STATE,
                        path,
                        "blocked history periods must be strings",
                    )
                _period(value, path)

    def _read_block_history(self):
        intent = self._read_txn_intent()
        if intent is not None:
            if intent["status"] != "pending":
                fail(
                    E_BATCH_STATE,
                    self._txn_marker_path(),
                    "a failed run/history transaction marker is present; "
                    "inspect the state and repair before continuing",
                )
            self._recover_pending_transaction(intent)
        return self._read_history_file()

    def _read_history_file(self):
        path = self._block_history_path()
        if not os.path.lexists(path):
            return None, False
        if os.path.islink(path) or not os.path.isfile(path):
            fail(
                E_BATCH_STATE,
                path,
                "blocked history must be a regular file",
            )
        try:
            raw = load_path(path)
        except EfsError:
            fail(
                E_BATCH_STATE,
                path,
                "blocked history is unreadable or corrupt; refusing to clear "
                "historical blocks",
            )
        if not isinstance(raw, dict) or raw.get(
            "schemaVersion"
        ) != VERSION_BLOCK_HISTORY:
            fail(
                E_BATCH_STATE,
                path,
                "blocked history has an unsupported or missing schemaVersion",
            )
        complete = raw.get("complete", False)
        if type(complete) is not bool:
            fail(
                E_BATCH_STATE,
                path,
                "blocked history complete flag must be a boolean",
            )
        applied = raw.get("applied")
        self._validate_history_applied(applied, path)
        return applied, complete

    def _validate_run_archive(self, data, path):
        status = data.get("status")
        if status not in ("computed", "partial_blocked", "blocked"):
            fail(
                E_BATCH_STATE,
                path,
                "run archive has a missing or invalid status",
            )
        blocked_items = data.get("blockedItems")
        if not isinstance(blocked_items, list):
            fail(
                E_BATCH_STATE,
                path,
                "run archive blockedItems must be an array",
            )
        totals = data.get("totals")
        if not isinstance(totals, dict) or type(totals.get("blockedCount")) is not int:
            fail(
                E_BATCH_STATE,
                path,
                "run archive has a missing or invalid blockedCount",
            )
        if totals["blockedCount"] != len(blocked_items):
            fail(
                E_BATCH_STATE,
                path,
                "run archive blockedCount does not match blockedItems",
            )
        details = data.get("details")
        if not isinstance(details, list):
            fail(
                E_BATCH_STATE,
                path,
                "run archive has a missing or invalid details list",
            )
        detail_ids = set()
        for detail in details:
            if not isinstance(detail, dict) or not isinstance(
                detail.get("objectId"), str
            ):
                fail(
                    E_BATCH_STATE,
                    path,
                    "run archive contains an invalid detail item",
                )
            ids.require_id(detail["objectId"], path + "/details")
            if detail["objectId"] in detail_ids:
                fail(
                    E_BATCH_STATE,
                    path,
                    "run archive contains duplicate detail object ids",
                )
            detail_ids.add(detail["objectId"])
        if status in ("partial_blocked", "blocked"):
            if not blocked_items:
                fail(
                    E_BATCH_STATE,
                    path,
                    "a blocked run archive must report at least one blocked item",
                )
            if status == "partial_blocked" and not details:
                fail(
                    E_BATCH_STATE,
                    path,
                    "a partial_blocked run must include computed details",
                )
            if status == "blocked" and details:
                fail(
                    E_BATCH_STATE,
                    path,
                    "a fully blocked run cannot include computed details",
                )
        elif blocked_items:
            fail(
                E_BATCH_STATE,
                path,
                "a non-blocked run archive cannot report blocked items",
            )
        seen = set()
        for item in blocked_items:
            if not isinstance(item, dict) or not isinstance(
                item.get("objectId"), str
            ) or not item["objectId"]:
                fail(
                    E_BATCH_STATE,
                    path,
                    "run archive contains an invalid blocked item",
                )
            ids.require_id(item["objectId"], path + "/blockedItems")
            if item["objectId"] in seen:
                fail(
                    E_BATCH_STATE,
                    path,
                    "run archive contains duplicate blocked object ids",
                )
            seen.add(item["objectId"])

    def _scan_runs_block_history(self):
        """All blocked object/period pairs found in the saved runs."""
        directory = os.path.join(self.directory, RUNS_DIRNAME)
        if not os.path.isdir(directory):
            return {}
        mapping = {}
        for name in sorted(os.listdir(directory)):
            if not name.endswith(".json"):
                continue
            period = name[:-5]
            try:
                snap.month_index(period)
            except EfsError:
                # A non-period file name is not an archive and is skipped.
                continue
            path = os.path.join(directory, name)
            try:
                info = os.lstat(path)
            except OSError:
                fail(
                    E_BATCH_STATE,
                    path,
                    "run archive is not accessible",
                )
            if not stat.S_ISREG(info.st_mode):
                fail(
                    E_BATCH_STATE,
                    path,
                    "run archive must be a regular file",
                )
            try:
                data = load_path(path)
            except EfsError:
                fail(
                    E_BATCH_STATE,
                    path,
                    "run archive is unreadable or corrupt; cannot migrate "
                    "blocked months safely",
                )
            if not isinstance(data, dict):
                fail(
                    E_BATCH_STATE,
                    path,
                    "run archive is not a JSON object",
                )
            self._validate_run_archive(data, path)
            for item in data["blockedItems"]:
                mapping.setdefault(item["objectId"], set()).add(period)
        return {
            object_id: sorted(periods, key=snap.month_index)
            for object_id, periods in mapping.items()
        }

    def _normalized_history(self, applied):
        normalized = {}
        for object_id, periods in applied.items():
            ids.require_id(object_id, "/blocked-history/applied")
            normalized[object_id] = sorted(
                set(periods), key=snap.month_index
            )
        return normalized

    def _write_block_history(self, applied, complete=True):
        normalized = self._normalized_history(applied)
        path = self._block_history_path()
        old = None
        if os.path.isfile(path):
            with open(path, "rb") as handle:
                old = handle.read()
        temp = None
        try:
            temp = self._stage(
                path,
                canonical_bytes(
                    {
                        "schemaVersion": VERSION_BLOCK_HISTORY,
                        "complete": bool(complete),
                        "applied": normalized,
                    }
                )
                + b"\n",
            )
            self._commit_staged(temp, path, strict=True)
        except OSError as error:
            if temp is not None:
                try:
                    os.unlink(temp)
                except OSError:
                    pass
            try:
                self._restore_file(path, old)
            except OSError:
                pass
            fail(
                E_BATCH_STATE,
                path,
                "could not durably write the blocked history: %s" % error,
            )
        return normalized

    def prepare_block_history(self):
        """Validate history/runs and migrate existing run blocks before any write.

        A complete durable history is authoritative: the query archives under
        ``runs/`` are neither read nor allowed to gate calculation. An
        incomplete/legacy history is migrated once from the existing runs and
        marked complete; an uninterpretable archive fails closed before any new
        run or basis is written.
        """
        applied, complete = self._read_block_history()
        if complete:
            return applied
        scanned = self._scan_runs_block_history()
        merged = {}
        for source in (applied or {}, scanned):
            for object_id, periods in source.items():
                merged.setdefault(object_id, set()).update(periods)
        normalized = self._normalized_history(merged)
        if normalized:
            previous = self._normalized_history(applied or {})
            if applied is None or normalized != previous or not complete:
                self._write_block_history(normalized, True)
        return normalized

    def _next_block_history(self, period, object_ids):
        """Compute the history after recording a period, or None if unchanged."""
        object_ids = sorted(set(object_ids))
        applied, complete = self._read_block_history()
        if complete:
            if not object_ids:
                return None
            merged = {
                object_id: set(periods)
                for object_id, periods in (applied or {}).items()
            }
        else:
            merged = {}
            for source in (applied or {}, self._scan_runs_block_history()):
                for object_id, periods in source.items():
                    merged.setdefault(object_id, set()).update(periods)
        for object_id in object_ids:
            merged.setdefault(object_id, set()).add(period)
        normalized = self._normalized_history(merged)
        previous = self._normalized_history(applied or {})
        if complete and normalized == previous:
            return None
        if not normalized:
            if applied is not None:
                return None
            return {}, True
        return normalized, True

    def record_blocked(self, period, object_ids):
        history = self._next_block_history(period, object_ids)
        if history is None:
            return False
        self._write_block_history(history[0], history[1])
        return True

    def _history_bytes(self, applied):
        return (
            canonical_bytes(
                {
                    "schemaVersion": VERSION_BLOCK_HISTORY,
                    "complete": True,
                    "applied": self._normalized_history(applied),
                }
            )
            + b"\n"
        )

    def _stage(self, path, data):
        directory = os.path.dirname(path)
        os.makedirs(directory, exist_ok=True)
        temp = os.path.join(
            directory,
            ".%s.txn.%d.%s" % (os.path.basename(path), os.getpid(), uuid.uuid4().hex),
        )
        try:
            with open(temp, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
        except BaseException:
            try:
                os.unlink(temp)
            except OSError:
                pass
            raise
        return temp

    def _fsync_directory(self, path, strict=False):
        descriptor = None
        try:
            descriptor = os.open(os.path.dirname(path), os.O_RDONLY)
            os.fsync(descriptor)
        except OSError:
            if strict:
                raise
        finally:
            if descriptor is not None:
                os.close(descriptor)

    def _commit_staged(self, temp, path, strict=False, on_replaced=None):
        try:
            os.replace(temp, path)
        except BaseException:
            try:
                os.unlink(temp)
            except OSError:
                pass
            raise
        if on_replaced is not None:
            on_replaced()
        self._fsync_directory(path, strict=strict)

    def _restore_file(self, path, old):
        if old is None:
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
            return
        _atomic_write(path, old)

    def _read_txn_intent(self):
        path = self._txn_marker_path()
        if not os.path.lexists(path):
            return None
        if os.path.islink(path) or not os.path.isfile(path):
            fail(E_BATCH_STATE, path, "transaction intent must be a regular file")
        try:
            intent = load_path(path)
        except EfsError:
            fail(E_BATCH_STATE, path, "transaction intent is unreadable or corrupt")
        if (
            not isinstance(intent, dict)
            or intent.get("schemaVersion") != VERSION_BLOCK_TRANSACTION
            or intent.get("status") not in ("pending", "rollback-failed")
        ):
            fail(E_BATCH_STATE, path, "transaction intent has an invalid shape")
        if intent["status"] == "pending":
            self._validate_pending_intent(intent, path)
        return intent

    def _validate_pending_intent(self, intent, path):
        period = intent.get("period")
        run = intent.get("run")
        history = intent.get("history")
        if (
            not isinstance(period, str)
            or not isinstance(run, dict)
            or not isinstance(history, dict)
            or not isinstance(history.get("applied"), dict)
        ):
            fail(E_BATCH_STATE, path, "pending transaction intent is incomplete")
        _period(period, path + "/period")
        self._validate_history_applied(history["applied"], path + "/history")
        applied = self._normalized_history(history["applied"])
        if run.get("periodId") != period:
            fail(
                E_BATCH_STATE,
                path,
                "transaction intent run period does not match its period",
            )
        self._validate_run_archive(run, path + "/run")
        blocked_ids = {
            item["objectId"] for item in run["blockedItems"]
        }
        basis = self.read_basis()
        if basis is None:
            fail(
                E_BATCH_STATE,
                path,
                "pending transaction has no saved basis for its blocked items",
            )
        configured = {item["objectId"] for item in basis["items"]}
        configured.update(
            block["objectId"] for block in basis.get("blockedRows", [])
        )
        computed_ids = {item["objectId"] for item in run["details"]}
        for object_id in blocked_ids:
            if object_id not in configured:
                fail(
                    E_BATCH_STATE,
                    path,
                    "pending transaction blocks an object that is not configured",
                )
            if object_id in computed_ids:
                fail(
                    E_BATCH_STATE,
                    path,
                    "pending transaction both blocks and computes the same object",
                )

    def _write_txn_intent(self, intent):
        path = self._txn_marker_path()
        try:
            temp = self._stage(path, canonical_bytes(intent) + b"\n")
        except OSError as error:
            fail(
                E_BATCH_STATE,
                path,
                "could not stage the transaction intent: %s" % error,
            )
        try:
            self._commit_staged(temp, path, strict=True)
        except OSError as error:
            try:
                os.unlink(temp)
            except OSError:
                pass
            fail(
                E_BATCH_STATE,
                path,
                "could not durably persist the transaction intent: %s" % error,
            )

    def _remove_txn_intent(self, intent=None, strict=False):
        path = self._txn_marker_path()
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        try:
            self._fsync_directory(path, strict=True)
        except OSError as error:
            if intent is not None:
                try:
                    self._write_txn_intent(intent)
                except BaseException:
                    pass
            if strict:
                raise error

    def _mark_txn_failed(self, details):
        try:
            self._write_txn_intent(
                {
                    "schemaVersion": VERSION_BLOCK_TRANSACTION,
                    "status": "rollback-failed",
                    "details": details,
                }
            )
        except BaseException:
            pass

    def _recover_pending_transaction(self, intent):
        period = intent["period"]
        applied = self._normalized_history(intent["history"]["applied"])
        run = intent["run"]
        # Legacy r13 intents may omit a computed block from history; repair it
        # by adding the run's blocked ids for this period.
        for item in run["blockedItems"]:
            applied.setdefault(item["objectId"], [])
            if period not in applied[item["objectId"]]:
                applied[item["objectId"]].append(period)
            applied[item["objectId"]] = sorted(
                set(applied[item["objectId"]]), key=snap.month_index
            )
        existing, _complete = self._read_history_file()
        if existing:
            for object_id, periods in existing.items():
                kept = set(applied.get(object_id, []))
                if not set(periods) <= kept:
                    fail(
                        E_BATCH_STATE,
                        self._txn_marker_path(),
                        "pending transaction would remove or rewrite an "
                        "authoritative blocked month",
                    )
        run_path = self.run_path(period)
        history_path = self._block_history_path()
        old_run = None
        if os.path.isfile(run_path):
            with open(run_path, "rb") as handle:
                old_run = handle.read()
        old_history = None
        if os.path.isfile(history_path):
            with open(history_path, "rb") as handle:
                old_history = handle.read()
        run_temp = hist_temp = None
        run_committed = [False]
        history_committed = [False]
        try:
            run_temp = self._stage(
                run_path, canonical_bytes(run) + b"\n"
            )
            hist_temp = self._stage(
                history_path,
                canonical_bytes(
                    {
                        "schemaVersion": VERSION_BLOCK_HISTORY,
                        "complete": True,
                        "applied": applied,
                    }
                )
                + b"\n",
            )
            self._commit_staged(
                run_temp,
                run_path,
                strict=True,
                on_replaced=lambda: run_committed.__setitem__(0, True),
            )
            run_temp = None
            self._commit_staged(
                hist_temp,
                history_path,
                strict=True,
                on_replaced=lambda: history_committed.__setitem__(0, True),
            )
            hist_temp = None
        except OSError as error:
            errors = []
            try:
                if run_committed[0]:
                    self._restore_file(run_path, old_run)
            except OSError as rollback:
                errors.append("run rollback failed: %s" % rollback)
            try:
                if history_committed[0]:
                    self._restore_file(history_path, old_history)
            except OSError as rollback:
                errors.append("history rollback failed: %s" % rollback)
            for temp in (run_temp, hist_temp):
                if temp is not None:
                    try:
                        os.unlink(temp)
                    except OSError:
                        pass
            if errors:
                self._mark_txn_failed(errors)
            fail(
                E_BATCH_STATE,
                self._txn_marker_path(),
                "could not recover the pending run/history transaction: %s" % error,
            )
        try:
            self._remove_txn_intent(intent, strict=True)
        except OSError as error:
            fail(
                E_BATCH_STATE,
                self._txn_marker_path(),
                "could not durably clear the recovered transaction intent: %s"
                % error,
            )

    def commit_period(self, result, period, object_ids):
        """Write the run archive and durable history as one recoverable unit.

        The intent (both new files) is atomically persisted and fsynced before
        any replace. Staging/open failures and failures before the intent
        replace leave no pending. If the intent replace succeeded but its
        directory fsync then failed, a status=pending marker remains (along
        with any basis the caller saved earlier); no run/history/out is
        written. Once the intent
        exists, a crash between replaces leaves it for the next operation to
        complete; a handled failure rolls committed files back and keeps the
        pending intent for a later retry. If rollback itself fails the intent
        is marked rollback-failed so later operations fail closed. A failure
        to fsync the directory after removing the intent leaves both files
        committed and rebuilds the pending marker; a retry clears it.
        """
        run_path = self.run_path(period)
        run_data = canonical_bytes(result) + b"\n"
        old_run = None
        if os.path.isfile(run_path):
            with open(run_path, "rb") as handle:
                old_run = handle.read()
        run_changed = old_run != run_data
        object_ids = sorted(
            set(object_ids)
            | {
                item["objectId"]
                for item in result.get("blockedItems", [])
            }
        )
        history = self._next_block_history(period, object_ids)
        history_path = self._block_history_path()
        old_history = None
        if os.path.isfile(history_path):
            with open(history_path, "rb") as handle:
                old_history = handle.read()
        if not run_changed and history is None:
            return False
        if history is not None:
            history_applied = history[0]
        else:
            current, _complete = self._read_block_history()
            history_applied = current or {}
        intent = {
            "schemaVersion": VERSION_BLOCK_TRANSACTION,
            "status": "pending",
            "period": period,
            "run": result,
            "history": {"applied": self._normalized_history(history_applied)},
        }
        self._write_txn_intent(intent)
        run_temp = hist_temp = None
        run_committed = [False]
        history_committed = [False]
        try:
            if run_changed:
                run_temp = self._stage(run_path, run_data)
            if history is not None:
                hist_temp = self._stage(
                    history_path, self._history_bytes(history[0])
                )
            if run_temp is not None:
                self._commit_staged(
                    run_temp,
                    run_path,
                    strict=True,
                    on_replaced=lambda: run_committed.__setitem__(0, True),
                )
                run_temp = None
            if hist_temp is not None:
                self._commit_staged(
                    hist_temp,
                    history_path,
                    strict=True,
                    on_replaced=lambda: history_committed.__setitem__(0, True),
                )
                hist_temp = None
        except BaseException as error:
            errors = []
            try:
                if run_committed[0]:
                    self._restore_file(run_path, old_run)
            except OSError as rollback:
                errors.append("run rollback failed: %s" % rollback)
            try:
                if history_committed[0]:
                    self._restore_file(history_path, old_history)
            except OSError as rollback:
                errors.append("history rollback failed: %s" % rollback)
            for temp in (run_temp, hist_temp):
                if temp is not None:
                    try:
                        os.unlink(temp)
                    except OSError:
                        pass
            if errors:
                self._mark_txn_failed(errors)
            if isinstance(error, OSError):
                fail(
                    E_BATCH_STATE,
                    self._txn_marker_path(),
                    "run/history transaction failed: %s" % error,
                )
            raise
        try:
            self._remove_txn_intent(intent, strict=True)
        except OSError as error:
            fail(
                E_BATCH_STATE,
                self._txn_marker_path(),
                "could not durably clear the transaction intent: %s" % error,
            )
        return True

    def recorded_blocked_before(self, object_id, before_period):
        """True when a durable block-application record is earlier than the period."""
        applied, complete = self._read_block_history()
        if complete:
            normalized = self._normalized_history(applied or {})
        else:
            scanned = self._scan_runs_block_history()
            merged = {}
            for source in (applied or {}, scanned):
                for key, periods in source.items():
                    merged.setdefault(key, set()).update(periods)
            normalized = self._normalized_history(merged)
            if normalized and (
                applied is None
                or normalized != self._normalized_history(applied or {})
                or not complete
            ):
                self._write_block_history(normalized, True)
        target = snap.month_index(before_period)
        for period in normalized.get(object_id, []):
            if snap.month_index(period) < target:
                return True
        return False

    def show(self):
        self._read_block_history()
        basis = self.read_basis()
        if basis is None:
            fail(
                E_BATCH_BASIS_MISSING,
                "/basis",
                "no saved basis exists for this company and ledger",
            )
        items = []
        for record in basis["items"]:
            revision = _latest_revision(record)
            resolved = _resolve_accounts(revision, basis["policy"])
            items.append(
                {
                    "objectId": record["objectId"],
                    "objectName": record["objectName"],
                    "effectivePeriod": revision["effectivePeriod"],
                    "category": revision["category"],
                    "usage": revision["usage"],
                    "inServicePeriod": revision["inServicePeriod"],
                    "termMonths": revision["termMonths"],
                    "originalAmount": revision["originalAmount"],
                    "residualValue": revision["residualValue"],
                    "baselinePeriod": revision["baselinePeriod"],
                    "baselineMonthsAmortized": revision["baselineMonthsAmortized"],
                    "baselineCumulativeAmortization": revision[
                        "baselineCumulativeAmortization"
                    ],
                    "baselineSource": revision["baselineSource"],
                    "expenseAccountCode": resolved["expenseAccountCode"],
                    "accumulatedAmortizationCode": resolved[
                        "accumulatedAmortizationCode"
                    ],
                    "accountsComplete": bool(
                        resolved["expenseAccountCode"]
                        and resolved["accumulatedAmortizationCode"]
                    ),
                }
            )
        return {
            "schemaVersion": VERSION_SUMMARY,
            "moduleVersion": basis["moduleVersion"],
            "companyId": basis["companyId"],
            "ledgerId": basis["ledgerId"],
            "currency": basis["currency"],
            "policy": basis["policy"],
            "accounts": basis["accounts"],
            "objectCount": len(items),
            "items": items,
        }


# ---------------------------------------------------------------------------
# Batch computation
# ---------------------------------------------------------------------------


def _base_amount(revision):
    return _exact_subtract(
        parse_amount_text(revision["originalAmount"], "/originalAmount"),
        parse_amount_text(revision["residualValue"], "/residualValue"),
    )


def _walk(revision, policy, through_period):
    """Carry the cumulative amount from the baseline through ``through_period``.

    Returns the closing cumulative at the end of ``through_period``. The amount
    rule is the shared one; a fully amortized item stops silently so a historical
    book cumulative that already equals the base is not treated as an error.
    """
    scale = policy["scale"]
    rounding = policy["rounding"]
    schedule = _schedule_of(
        policy, revision["inServicePeriod"], revision["termMonths"]
    )
    base = _base_amount(revision)
    term = revision["termMonths"]
    if base <= 0:
        fail(
            amortization.E_AMORT_TERM_INVALID,
            "/residualValue",
            "the residual leaves no amortizable amount",
        )
    cumulative = parse_amount_text(
        revision["baselineCumulativeAmortization"], "/basis"
    )
    if cumulative > base:
        fail(
            amortization.E_AMORT_STATE_INVALID,
            "/basis/baselineCumulativeAmortization",
            "the carried cumulative exceeds the amortizable base",
        )
    cursor = snap.next_period(revision["baselinePeriod"])
    last_index = snap.month_index(schedule["lastAmortizationMonth"])
    start_index = snap.month_index(schedule["startMonth"])
    end_index = snap.month_index(through_period)
    while snap.month_index(cursor) <= end_index:
        if cumulative == base:
            break
        index = snap.month_index(cursor)
        if start_index <= index <= last_index:
            months_done = _closing_months(schedule, snap.previous_period(cursor))
            _monthly, amount, _raw, _tail, _is_final = amortization.straight_line_month(
                base, term, months_done, cumulative, scale, rounding
            )
            if amount < 0:
                fail(
                    amortization.E_AMORT_STATE_INVALID,
                    "/basis/baselineCumulativeAmortization",
                    "the carried cumulative exceeds the amortizable base",
                )
            if amount == 0:
                fail(
                    amortization.E_AMORT_TERM_INVALID,
                    "/termMonths",
                    "the periodic amount quantizes to zero and cannot be represented",
                )
            closing = _exact_add(cumulative, amount)
            # Rounding or a confirmed historical opening can make the scheduled
            # amount overshoot the base. Cap that period at the remaining base
            # and stop amortizing; the tail is disclosed rather than blocked.
            cumulative = base if closing >= base else closing
        cursor = snap.next_period(cursor)
    return cumulative


def _state_at(revision, policy, period):
    """Closing cumulative at the end of ``period`` for a stored revision."""
    if snap.month_index(period) < snap.month_index(revision["baselinePeriod"]):
        fail(
            E_BATCH_INPUT,
            "/periodId",
            "the requested period precedes the revision baseline",
        )
    return _walk(revision, policy, period)


def _theoretical_cumulative(base, term, monthly, months):
    if months >= term:
        return base
    value = _multiply_decimal(monthly, months)
    # A rounded monthly amount multiplied over the term can exceed the base;
    # the standard schedule is still capped at the amortizable base.
    return base if value > base else value


def _multiply_decimal(value, count):
    precision = max(len(value.as_tuple().digits), 32) + 24
    context = decimal.Context(prec=precision, rounding=decimal.ROUND_HALF_UP)
    with decimal.localcontext(context):
        return value * decimal.Decimal(count)


def _compute_detail(record, revision, policy, period):
    """Walk from the revision baseline to ``period`` using the shared rule."""
    if snap.month_index(period) <= snap.month_index(revision["baselinePeriod"]):
        fail(
            E_BATCH_INPUT,
            "/periodId",
            (
                "period %s is not after the baseline period %s for object %s"
                % (period, revision["baselinePeriod"], record["objectId"])
            ),
        )
    scale = policy["scale"]
    rounding = policy["rounding"]
    schedule = _schedule_of(
        policy, revision["inServicePeriod"], revision["termMonths"]
    )
    base = _base_amount(revision)
    term = revision["termMonths"]
    if base <= 0:
        fail(
            amortization.E_AMORT_TERM_INVALID,
            "/residualValue",
            "the residual leaves no amortizable amount",
        )
    monthly = amortization.monthly_amount(base, term, scale, rounding)
    previous = snap.previous_period(period)
    opening_months = _closing_months(schedule, previous)
    closing_months = _closing_months(schedule, period)
    opening_cumulative = _walk(revision, policy, previous)
    if opening_cumulative > base:
        fail(
            amortization.E_AMORT_STATE_INVALID,
            "/basis/baselineCumulativeAmortization",
            "the carried cumulative exceeds the amortizable base",
        )
    theoretical_opening = _theoretical_cumulative(
        base, term, monthly, opening_months
    )
    index = snap.month_index(period)
    start_index = snap.month_index(schedule["startMonth"])
    last_index = snap.month_index(schedule["lastAmortizationMonth"])
    amount = decimal.Decimal(0)
    tail = "0"
    is_final = False
    capped = False
    status = "no-amortization"
    closing_cumulative = opening_cumulative
    if (
        opening_cumulative < base
        and start_index <= index <= last_index
    ):
        months_done = closing_months - 1
        _monthly, amount, _raw, tail, is_final = amortization.straight_line_month(
            base, term, months_done, opening_cumulative, scale, rounding
        )
        if amount < 0:
            fail(
                amortization.E_AMORT_STATE_INVALID,
                "/basis/baselineCumulativeAmortization",
                "the carried cumulative exceeds the amortizable base",
            )
        if amount == 0:
            fail(
                amortization.E_AMORT_TERM_INVALID,
                "/termMonths",
                "the periodic amount quantizes to zero and cannot be represented",
            )
        closing_cumulative = _exact_add(opening_cumulative, amount)
        if closing_cumulative > base:
            # Cap the last amortization at the remaining base so rounding or a
            # confirmed historical opening never overshoots the base.
            amount = _exact_subtract(base, opening_cumulative)
            closing_cumulative = base
            tail = _plain(_exact_subtract(amount, monthly))
            capped = True
        status = "amortized"

    opening_basis = (
        "book_confirmed"
        if revision["baselineSource"] == "book_confirmed"
        and snap.month_index(period) == snap.month_index(revision["baselinePeriod"]) + 1
        else "projected"
    )
    delta = _exact_subtract(opening_cumulative, theoretical_opening)
    tail = tail if status == "amortized" else "0"
    diagnostics = []
    if delta != 0:
        diagnostics.append(
            {
                "code": "EFS_AMORTIZATION_PRIOR_SCHEDULE_DIFF",
                "level": "warning",
                "message": (
                    "期初账面累计与标准日程理论累计相差 %s（历史披露，原样承接，"
                    "不并入本期摊销）" % _signed_amount(delta, scale)
                ),
            }
        )
    category = revision["category"]
    return {
        "objectId": record["objectId"],
        "objectName": revision["objectName"],
        "category": category,
        "usage": revision["usage"],
        "effectivePeriod": revision["effectivePeriod"],
        "inServicePeriod": revision["inServicePeriod"],
        "termMonths": term,
        "originalAmount": revision["originalAmount"],
        "residualValue": revision["residualValue"],
        "amortizableBase": format_amount(base, scale),
        "baselinePeriod": revision["baselinePeriod"],
        "baselineSource": revision["baselineSource"],
        "baselineMonthsAmortized": revision["baselineMonthsAmortized"],
        "openingBasis": opening_basis,
        "openingMonthsAmortized": opening_months,
        "openingCumulative": format_amount(opening_cumulative, scale),
        "theoreticalOpeningCumulative": format_amount(theoretical_opening, scale),
        "priorScheduleDelta": _signed_amount(delta, scale),
        "monthlyAmortization": format_amount(monthly, scale),
        "periodAmortization": _money(amount, scale),
        "tailTopUp": tail,
        "closingMonthsAmortized": closing_months,
        "closingCumulative": _money(closing_cumulative, scale),
        "remainingMonths": term - closing_months,
        "netCarryingAmount": format_amount(
            _exact_subtract(
                parse_amount_text(revision["originalAmount"], "/originalAmount"),
                closing_cumulative,
            ),
            scale,
        ),
        "isFinalMonth": bool((is_final or capped) and status == "amortized"),
        "cappedToBase": bool(capped),
        "status": status,
        "expenseAccountCode": revision["expenseAccountCode"],
        "accumulatedAmortizationCode": revision["accumulatedAmortizationCode"],
        "accountsComplete": bool(
            revision["expenseAccountCode"] and revision["accumulatedAmortizationCode"]
        ),
        "diagnostics": diagnostics,
    }


def _resolve_accounts(revision, policy):
    """Item-level override first, then the policy usage mapping."""

    def _mapping(usage):
        for item in policy["usageAccounts"]:
            if item["usage"] == usage:
                return item
        return None

    mapping = _mapping(revision["usage"])
    expense = revision["expenseAccountCode"]
    accumulated = revision["accumulatedAmortizationCode"]
    if expense is None and mapping is not None:
        expense = mapping["expenseAccountCode"]
    if accumulated is None and mapping is not None:
        accumulated = mapping["accumulatedAmortizationCode"]
    revision = dict(revision)
    revision["expenseAccountCode"] = expense
    revision["accumulatedAmortizationCode"] = accumulated
    return revision


def compute_batch(basis, period):
    """Compute one period for every in-effect item of a stored basis."""
    policy = basis["policy"]
    scale = policy["scale"]
    details = []
    blocked = []
    not_effective = []
    for record in basis["items"]:
        revision = _select_revision(record, period)
        if revision is None:
            not_effective.append(record["objectId"])
            continue
        revision = _resolve_accounts(revision, policy)
        try:
            detail = _compute_detail(record, revision, policy, period)
        except EfsError as error:
            blocked.append(
                {
                    "objectId": record["objectId"],
                    "objectName": revision["objectName"],
                    "effectivePeriod": revision["effectivePeriod"],
                    "baselinePeriod": revision["baselinePeriod"],
                    "error": {
                        "code": error.code,
                        "path": error.path,
                        "message": error.message,
                    },
                }
            )
            continue
        details.append(detail)

    details.sort(key=lambda item: item["objectId"])
    blocked.sort(key=lambda item: item["objectId"])
    totals = _totals(details, blocked, not_effective, scale)
    status, voucher_status, missing = _status(details, blocked, totals)
    candidates = []
    trace = []
    groups = []
    if voucher_status == "candidate":
        voucher = _voucher(
            basis["companyId"],
            basis["ledgerId"],
            basis["currency"],
            period,
            policy,
            details,
        )
        candidates.append(voucher.to_dict())
        groups = _voucher_groups(details, scale)
        for item in details:
            amount = parse_amount_text(item["periodAmortization"], "/detail")
            if amount == 0:
                continue
            trace.append(
                {
                    "objectId": item["objectId"],
                    "expenseAccountCode": item["expenseAccountCode"],
                    "accumulatedAmortizationCode": item[
                        "accumulatedAmortizationCode"
                    ],
                    "amount": item["periodAmortization"],
                }
            )
    result = {
        "schemaVersion": VERSION_RESULT,
        "moduleVersion": MODULE_VERSION,
        "companyId": basis["companyId"],
        "ledgerId": basis["ledgerId"],
        "currency": basis["currency"],
        "module": MODULE,
        "periodId": period,
        "status": status,
        "voucherStatus": voucher_status,
        "posted": False,
        "basisDigest": _applied_basis_digest(basis, period),
        "details": details,
        "blockedItems": blocked,
        "notEffectiveObjectIds": not_effective,
        "totals": totals,
        "candidateVouchers": candidates,
        "voucherTrace": trace,
        "voucherGroups": groups,
        "missingAccounts": missing,
        "priorScheduleDeltas": [
            {"objectId": item["objectId"], "delta": item["priorScheduleDelta"]}
            for item in details
            if parse_delta_text(item["priorScheduleDelta"], "/detail") != 0
        ],
        "warnings": _warnings(
            details, blocked, not_effective, _accounts_for(basis, period)
        ),
    }
    return result


def _voucher_groups(details, scale):
    """Aggregate the applied details by (expense, accumulated) account pair."""
    grouped = {}
    for item in details:
        amount = parse_amount_text(item["periodAmortization"], "/detail")
        if amount == 0:
            continue
        key = (item["expenseAccountCode"], item["accumulatedAmortizationCode"])
        entry = grouped.setdefault(
            key, {"amount": decimal.Decimal(0), "objectIds": []}
        )
        entry["amount"] = _exact_add(entry["amount"], amount)
        entry["objectIds"].append(item["objectId"])
    groups = []
    for (expense, accumulated) in sorted(grouped):
        entry = grouped[(expense, accumulated)]
        groups.append(
            {
                "expenseAccountCode": expense,
                "accumulatedAmortizationCode": accumulated,
                "amount": _money(entry["amount"], scale),
                "objectIds": sorted(entry["objectIds"]),
            }
        )
    return groups


def _applied_basis_digest(basis, period):
    """Digest the revisions actually applied to ``period``.

    A future revision recorded today must not change an earlier month's
    provenance digest, otherwise the historical run would look modified even
    though its calculation basis is untouched.
    """
    applied = []
    for record in basis["items"]:
        revision = _select_revision(record, period)
        if revision is None:
            continue
        applied.append({"objectId": record["objectId"], "revision": revision})
    return sha256_hex({"policy": basis["policy"], "items": applied})


def _money(value, scale):
    return format_amount(quantize_amount(value, scale, "HALF_UP"), scale)


def _totals(details, blocked, not_effective, scale):
    period_values = []
    closing_values = []
    net_values = []
    amortized = 0
    zero = 0
    for item in details:
        amount = parse_amount_text(item["periodAmortization"], "/detail")
        period_values.append(amount)
        closing_values.append(
            parse_amount_text(item["closingCumulative"], "/detail")
        )
        net_values.append(parse_amount_text(item["netCarryingAmount"], "/detail"))
        if amount == 0:
            zero += 1
        else:
            amortized += 1
    period_total = sum_decimals(period_values, "/totals")
    closing_total = sum_decimals(closing_values, "/totals")
    net_total = sum_decimals(net_values, "/totals")
    return {
        "objectCount": len(details),
        "amortizedCount": amortized,
        "noAmortizationCount": zero,
        "blockedCount": len(blocked),
        "notEffectiveCount": len(not_effective),
        "totalPeriodAmortization": _money(period_total, scale),
        "totalClosingCumulative": _money(closing_total, scale),
        "totalNetCarryingAmount": _money(net_total, scale),
        "coveredAmortization": _money(period_total, scale),
        "uncoveredObjectIds": [item["objectId"] for item in blocked],
    }


def _account_conflicts(details):
    """Non-zero items whose expense and accumulated accounts are identical.

    Booking the same account on both sides nets to zero, so such a batch cannot
    form a meaningful voucher.  Both the policy usage mapping and the
    object-level override are already resolved into the detail.  Only a
    non-zero amount with both codes present and literally equal is a conflict:
    different items sharing one side stay legal, an empty code follows the
    existing missing-account path, and a zero line never blocks.
    """
    conflicts = []
    for item in details:
        if parse_amount_text(item["periodAmortization"], "/detail") == 0:
            continue
        expense = item["expenseAccountCode"]
        accumulated = item["accumulatedAmortizationCode"]
        if not expense or not accumulated:
            continue
        if expense != accumulated:
            continue
        conflicts.append({"objectId": item["objectId"], "accountCode": expense})
    return conflicts


def _status(details, blocked, totals):
    if blocked and not details:
        return "blocked", "blocked", []
    if blocked:
        return "partial_blocked", "blocked", []
    if parse_amount_text(totals["totalPeriodAmortization"], "/totals") == 0:
        return "computed", "no_amortization", []
    missing = []
    for item in details:
        if parse_amount_text(item["periodAmortization"], "/detail") == 0:
            continue
        absent = [
            key
            for key in ("expenseAccountCode", "accumulatedAmortizationCode")
            if not item[key]
        ]
        if absent:
            missing.append({"objectId": item["objectId"], "missing": absent})
    if missing:
        return "computed", "accounts_incomplete", missing
    if _account_conflicts(details):
        return "computed", "accounts_incomplete", []
    return "computed", "candidate", []


def _voucher(company, ledger, currency, period, policy, details):
    """Aggregate a balanced candidate voucher from the computed details."""
    scale = policy["scale"]
    entries = []
    # One debit/credit pair per (expense, accumulated) account pair so a shared
    # expense account with different accumulated accounts keeps its pair
    # granularity; amounts are equal per pair, so the voucher stays balanced.
    for group in _voucher_groups(details, scale):
        entries.append(
            Entry(group["expenseAccountCode"], "debit", group["amount"])
        )
        entries.append(
            Entry(
                group["accumulatedAmortizationCode"],
                "credit",
                group["amount"],
            )
        )
    execution_id = _deterministic_uuid(
        company, ledger, period, MODULE, MODULE_VERSION, "batch-voucher"
    )
    business = business_id(company, ledger, period, MODULE, SOURCE_SYSTEM, SOURCE_ID)
    date = ids.month_bounds(period)[1].isoformat()
    return build_candidate_voucher(
        company,
        ledger,
        period,
        date,
        currency,
        MODULE,
        SOURCE_SYSTEM,
        SOURCE_ID,
        business,
        execution_id,
        "amort-batch",
        "%s 摊销计提" % period,
        entries,
    )


def _warnings(details, blocked, not_effective, accounts=None):
    warnings = []
    projected = [
        item["objectId"] for item in details if item["openingBasis"] == "projected"
    ]
    if projected:
        warnings.append(
            {
                "code": "EFS_AMORTIZATION_OPENING_PROJECTED",
                "message": (
                    "期初累计基于已确认基线按规则推算（或用户提供口径），不是外部财务系统"
                    "最新过账余额；涉及对象：%s" % "、".join(projected)
                ),
            }
        )
    if blocked:
        warnings.append(
            {
                "code": "EFS_AMORTIZATION_BATCH_BLOCKED",
                "message": (
                    "存在阻断对象，覆盖金额仅含未阻断对象，且不生成批次建议凭证：%s"
                    % "、".join(item["objectId"] for item in blocked)
                ),
            }
        )
    if not_effective:
        warnings.append(
            {
                "code": "EFS_AMORTIZATION_NOT_EFFECTIVE",
                "message": "以下对象在该期间尚无已生效依据，未纳入计算：%s"
                % "、".join(not_effective),
            }
        )
    for conflict in _account_conflicts(details):
        warnings.append(
            {
                "code": "EFS_AMORTIZATION_ACCOUNT_CONFLICT",
                "message": (
                    "对象 %s 的费用科目与累计摊销科目均为 %s，借方与贷方使用同一"
                    "科目形成借贷冲突，未生成建议凭证；请修正该对象的科目映射后重算。"
                    % (conflict["objectId"], conflict["accountCode"])
                ),
            }
        )
    if accounts:
        known = {item["code"] for item in accounts}
        unknown = set()
        for item in details:
            if parse_amount_text(item["periodAmortization"], "/detail") == 0:
                continue
            for key in ("expenseAccountCode", "accumulatedAmortizationCode"):
                code = item[key]
                if code and code not in known:
                    unknown.add(code)
        if unknown:
            warnings.append(
                {
                    "code": "EFS_AMORTIZATION_ACCOUNT_NOT_IN_CHART",
                    "message": (
                        "以下科目未出现在可选的 accounts 科目表中（该表仅作目录参考，"
                        "不是白名单）：%s" % "、".join(sorted(unknown))
                    ),
                }
            )
    return warnings


# ---------------------------------------------------------------------------
# Output rendering
# ---------------------------------------------------------------------------


def _summary_markdown(result):
    lines = []
    lines.append("# %s 无形资产及长期待摊费用摊销" % result["periodId"])
    lines.append("")
    lines.append(
        "- 企业/账套：`%s` / `%s`（%s）"
        % (result["companyId"], result["ledgerId"], result["currency"])
    )
    lines.append("- 模块版本：`%s`" % result["moduleVersion"])
    lines.append(
        "- 计算状态：`%s`；凭证状态：`%s`"
        % (result["status"], result["voucherStatus"])
    )
    lines.append("- 入账状态：未入账候选（`posted=false`），正式过账由外部财务系统完成")
    lines.append("")
    totals = result["totals"]
    lines.append("## 汇总")
    lines.append("")
    lines.append("| 项目 | 金额/数量 |")
    lines.append("|---|---|")
    lines.append("| 本期摊销合计 | %s |" % totals["totalPeriodAmortization"])
    lines.append("| 期末累计摊销合计 | %s |" % totals["totalClosingCumulative"])
    lines.append("| 期末账面价值合计 | %s |" % totals["totalNetCarryingAmount"])
    lines.append(
        "| 对象数（摊销/零摊销/阻断/未生效） | %d / %d / %d / %d |"
        % (
            totals["amortizedCount"],
            totals["noAmortizationCount"],
            totals["blockedCount"],
            totals["notEffectiveCount"],
        )
    )
    lines.append("")
    lines.append("## 明细")
    lines.append("")
    lines.append(
        "| 对象编码 | 名称 | 类别 | 期初口径 | 期初累计 | 本期摊销 | 期末累计 | 账面价值 | 状态 |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for item in result["details"]:
        lines.append(
            "| %s | %s | %s | %s | %s | %s | %s | %s | %s |"
            % (
                item["objectId"],
                item["objectName"] or "",
                item["category"],
                item["openingBasis"],
                item["openingCumulative"],
                item["periodAmortization"],
                item["closingCumulative"],
                item["netCarryingAmount"],
                item["status"],
            )
        )
    lines.append("")
    if result["blockedItems"]:
        lines.append("## 阻断对象")
        lines.append("")
        for item in result["blockedItems"]:
            lines.append(
                "- `%s`：%s（%s）"
                % (item["objectId"], item["error"]["message"], item["error"]["code"])
            )
        lines.append("")
    if result["notEffectiveObjectIds"]:
        lines.append("## 未生效对象")
        lines.append("")
        lines.append(
            "以下对象在该期间尚无已生效依据，未参与计提：%s"
            % "、".join(result["notEffectiveObjectIds"])
        )
        lines.append("")
    if result["missingAccounts"]:
        lines.append("## 待补科目")
        lines.append("")
        for item in result["missingAccounts"]:
            lines.append(
                "- `%s`：缺少 %s" % (item["objectId"], "、".join(item["missing"]))
            )
        lines.append("")
    if result["priorScheduleDeltas"]:
        lines.append("## 历史期初差")
        lines.append("")
        lines.append("| 对象编码 | 期初账面累计与理论累计差额 |")
        lines.append("|---|---|")
        for item in result["priorScheduleDeltas"]:
            lines.append("| %s | %s |" % (item["objectId"], item["delta"]))
        lines.append("")
    lines.append("## 建议凭证")
    lines.append("")
    if result["candidateVouchers"]:
        voucher = result["candidateVouchers"][0]
        lines.append("摘要：%s（状态：candidate，未入账）" % voucher["summary"])
        lines.append("")
        lines.append("| 科目 | 方向 | 金额 |")
        lines.append("|---|---|---|")
        for entry in voucher["entries"]:
            lines.append(
                "| %s | %s | %s |"
                % (entry["accountCode"], entry["side"], entry["amount"])
            )
        lines.append("")
    elif result["voucherStatus"] == "accounts_incomplete":
        if _account_conflicts(result["details"]):
            lines.append(
                "费用科目与累计摊销科目相同，形成借贷冲突，未生成建议凭证；"
                "修正科目映射后重算即可输出。"
            )
        else:
            lines.append(
                "科目不完整，未生成建议凭证；补齐费用科目与累计摊销科目后重算即可输出。"
            )
        lines.append("")
    elif result["voucherStatus"] == "no_amortization":
        lines.append("本期无应摊销金额，未生成建议凭证。")
        lines.append("")
    else:
        lines.append("存在阻断对象，按规则不生成批次建议凭证。")
        lines.append("")
    if result["warnings"]:
        lines.append("## 提示")
        lines.append("")
        for warning in result["warnings"]:
            lines.append("- %s" % warning["message"])
        lines.append("")
    return "\n".join(lines) + "\n"


def _details_csv(result):
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(
        (
            "objectId",
            "objectName",
            "category",
            "usage",
            "effectivePeriod",
            "inServicePeriod",
            "termMonths",
            "originalAmount",
            "residualValue",
            "amortizableBase",
            "baselinePeriod",
            "baselineSource",
            "baselineMonthsAmortized",
            "openingBasis",
            "openingMonthsAmortized",
            "openingCumulative",
            "theoreticalOpeningCumulative",
            "priorScheduleDelta",
            "monthlyAmortization",
            "periodAmortization",
            "tailTopUp",
            "closingMonthsAmortized",
            "closingCumulative",
            "remainingMonths",
            "netCarryingAmount",
            "isFinalMonth",
            "expenseAccountCode",
            "accumulatedAmortizationCode",
            "status",
        )
    )
    for item in result["details"]:
        writer.writerow(
            (
                item["objectId"],
                item["objectName"] or "",
                item["category"],
                item["usage"],
                item["effectivePeriod"],
                item["inServicePeriod"],
                item["termMonths"],
                item["originalAmount"],
                item["residualValue"],
                item["amortizableBase"],
                item["baselinePeriod"],
                item["baselineSource"],
                item["baselineMonthsAmortized"],
                item["openingBasis"],
                item["openingMonthsAmortized"],
                item["openingCumulative"],
                item["theoreticalOpeningCumulative"],
                item["priorScheduleDelta"],
                item["monthlyAmortization"],
                item["periodAmortization"],
                item["tailTopUp"],
                item["closingMonthsAmortized"],
                item["closingCumulative"],
                item["remainingMonths"],
                item["netCarryingAmount"],
                "true" if item["isFinalMonth"] else "false",
                item["expenseAccountCode"] or "",
                item["accumulatedAmortizationCode"] or "",
                item["status"],
            )
        )
    return buffer.getvalue()


def _write_json(path, obj):
    _atomic_write(path, canonical_bytes(obj) + b"\n")


def write_outputs(out_dir, result):
    os.makedirs(out_dir, exist_ok=True)
    _write_json(os.path.join(out_dir, "amortization-batch-result.json"), result)
    _atomic_write(
        os.path.join(out_dir, "summary.md"),
        _summary_markdown(result).encode("utf-8"),
    )
    _atomic_write(
        os.path.join(out_dir, "details.csv"),
        _details_csv(result).encode("utf-8"),
    )
    voucher_path = os.path.join(out_dir, "voucher.json")
    if result["candidateVouchers"]:
        _write_json(voucher_path, result["candidateVouchers"][0])
    elif os.path.isfile(voucher_path):
        os.unlink(voucher_path)


# ---------------------------------------------------------------------------
# Command entry points (called from amortization_cli.py)
# ---------------------------------------------------------------------------


def _load_batch_input(path):
    if not path:
        fail(E.E_INPUT_REQUIRED, "/input", "an input document is required")
    return load_path(path)


def _resolve_identity(args, document=None):
    company = getattr(args, "company", None)
    ledger = getattr(args, "ledger", None)
    currency = None
    if document is not None:
        if company is None:
            company = document["companyId"]
        elif company != document["companyId"]:
            fail(E_BATCH_IDENTITY, "/companyId", "the input company differs from --company")
        if ledger is None:
            ledger = document["ledgerId"]
        elif ledger != document["ledgerId"]:
            fail(E_BATCH_IDENTITY, "/ledgerId", "the input ledger differs from --ledger")
        currency = document["currency"]
    if company is None or ledger is None:
        fail(
            E.E_INPUT_REQUIRED,
            "/identity",
            "--company and --ledger are required without an input document",
        )
    ids.require_id(company, "/companyId")
    ids.require_id(ledger, "/ledgerId")
    return company, ledger, currency


def run_basis(args):
    action = getattr(args, "action", None)
    if action not in ACTIONS:
        fail(E.E_INPUT_REQUIRED, "/action", "unsupported basis action")
    if not getattr(args, "state", None):
        fail(E.E_INPUT_REQUIRED, "/state", "an explicit state root is required")
    if action == "show":
        company, ledger, currency = _resolve_identity(args)
        store = StateStore(args.state, company, ledger, currency)
        with store.lock():
            summary = store.show()
        print(
            "EFS-R05 basis show: company=%s ledger=%s objects=%d"
            % (summary["companyId"], summary["ledgerId"], summary["objectCount"])
        )
        for item in summary["items"]:
            print(
                "  %s %s effective=%s baseline=%s months=%d source=%s accounts=%s"
                % (
                    item["objectId"],
                    item["objectName"] or "",
                    item["effectivePeriod"],
                    item["baselinePeriod"],
                    item["baselineMonthsAmortized"],
                    item["baselineSource"],
                    "complete" if item["accountsComplete"] else "incomplete",
                )
            )
        if getattr(args, "out", None):
            _write_json(os.path.join(args.out, "basis-summary.json"), summary)
        return 0

    document = parse_batch_document(_load_batch_input(args.input), action)
    company, ledger, currency = _resolve_identity(args, document)
    if currency is None:
        currency = document["currency"]
    store = StateStore(args.state, company, ledger, currency)
    with store.lock():
        existing = store.read_basis()
        if action == "init":
            candidate = _build_basis(document)
        elif action == "add":
            if existing is None:
                fail(
                    E_BATCH_BASIS_MISSING,
                    "/basis",
                    "no saved basis exists; run action=init first",
                )
            candidate = _mode_add(
                existing, document, store.recorded_blocked_before
            )
        else:
            if existing is None:
                fail(
                    E_BATCH_BASIS_MISSING,
                    "/basis",
                    "no saved basis exists; run action=init first",
                )
            candidate = _mode_update(existing, document)
        basis = validate_basis(candidate)
        if action == "init" and existing is not None:
            if canonical_bytes(existing) != canonical_bytes(basis):
                old_ids = {item["objectId"] for item in existing["items"]}
                new_ids = {item["objectId"] for item in basis["items"]}
                changed = []
                for item in existing["items"]:
                    if item["objectId"] not in new_ids:
                        continue
                    match = next(
                        candidate
                        for candidate in basis["items"]
                        if candidate["objectId"] == item["objectId"]
                    )
                    if canonical_bytes(item) != canonical_bytes(match):
                        changed.append(item["objectId"])
                fail(
                    E_BATCH_CONFLICT,
                    "/basis",
                    (
                        "a basis already exists for this company and ledger with "
                        "different facts (added=%s changed=%s removed=%s); use "
                        "action=add or action=update"
                        % (
                            sorted(new_ids - old_ids),
                            sorted(changed),
                            sorted(old_ids - new_ids),
                        )
                    ),
                )
        changed = store.write_basis(basis)
    print(
        "EFS-R05 basis %s: company=%s ledger=%s objects=%d %s"
        % (
            action,
            basis["companyId"],
            basis["ledgerId"],
            len(basis["items"]),
            "written" if changed else "unchanged (idempotent)",
        )
    )
    if getattr(args, "out", None):
        _write_json(
            os.path.join(args.out, "basis-update-result.json"),
            {
                "schemaVersion": VERSION_SUMMARY,
                "action": action,
                "companyId": basis["companyId"],
                "ledgerId": basis["ledgerId"],
                "objectCount": len(basis["items"]),
                "changed": changed,
            },
        )
    return 0


def _merge_row_blocks(result, row_blocks, catalog, period):
    """Fold still-active row-level blocks into a computed result.

    A block cleared by a correction only stops applying from that correction's
    ``effectivePeriod``: for an earlier target period the historical block must
    still hold, so no partial voucher is emitted and the saved archive stays
    untouched. Valid items keep their computed details.
    """
    target = snap.month_index(period)
    active = [
        block
        for block in row_blocks
        if block.get("clearedFrom") is None
        or target < snap.month_index(block["clearedFrom"])
    ]
    if not active:
        return result
    blocked = [
        {
            key: value
            for key, value in item.items()
            if key != "clearedFrom"
        }
        for item in list(result["blockedItems"]) + list(active)
    ]
    blocked.sort(key=lambda item: item["objectId"])
    active_ids = {item["objectId"] for item in active}
    not_effective = [
        object_id
        for object_id in result["notEffectiveObjectIds"]
        if object_id not in active_ids
    ]
    result["blockedItems"] = blocked
    result["notEffectiveObjectIds"] = not_effective
    result["totals"]["notEffectiveCount"] = len(not_effective)
    result["totals"]["blockedCount"] = len(blocked)
    result["totals"]["uncoveredObjectIds"] = [
        item["objectId"] for item in blocked
    ]
    result["status"] = "partial_blocked" if result["details"] else "blocked"
    result["voucherStatus"] = "blocked"
    result["candidateVouchers"] = []
    result["voucherTrace"] = []
    result["voucherGroups"] = []
    result["missingAccounts"] = []
    result["warnings"] = _warnings(
        result["details"], blocked, not_effective, catalog
    )
    return result


def run_amortize(args):
    period = _period(args.period, "/periodId")
    document = (
        parse_batch_document(_load_batch_input(args.input), "init", lenient=True)
        if getattr(args, "input", None)
        else None
    )
    if document is not None:
        company, ledger, currency = _resolve_identity(args, document)
        if currency is None:
            currency = document["currency"]
    else:
        company, ledger, currency = _resolve_identity(args)

    if getattr(args, "save_basis", False) and not getattr(args, "state", None):
        fail(E.E_INPUT_REQUIRED, "/state", "--save-basis requires an explicit state root")

    candidate = None
    row_blocks = []
    if document is not None:
        # Build and validate the whole request before touching state, so a
        # rejected input leaves no basis, history, run or output behind.
        candidate, row_blocks = _build_basis(document, lenient=True)
        candidate = validate_basis(candidate)

    if getattr(args, "state", None):
        store = StateStore(args.state, company, ledger, currency)
        with store.lock():
            existing = store.read_basis()
            if document is None and existing is None:
                fail(
                    E_BATCH_BASIS_MISSING,
                    "/basis",
                    "no saved basis exists for this company and ledger",
                )
            if (
                document is not None
                and existing is None
                and not getattr(args, "save_basis", False)
            ):
                fail(
                    E_BATCH_BASIS_MISSING,
                    "/basis",
                    "no saved basis exists; add --save-basis to remember this input",
                )
            if (
                document is not None
                and existing is not None
                and canonical_bytes(existing) != canonical_bytes(candidate)
            ):
                # Reject a conflicting full input before any history migration,
                # basis write, run or output can happen.
                fail(
                    E_BATCH_CONFLICT,
                    "/basis",
                    (
                        "the input differs from the saved basis; record changes with "
                        "basis action=add or action=update"
                    ),
                )
            # Validate history and existing run archives, and migrate any old
            # blocked months, before a new run or basis can be written.
            store.prepare_block_history()
            if document is not None and existing is None:
                store.write_basis(candidate)
                existing = candidate
            result = compute_batch(existing, period)
            result = _merge_row_blocks(
                result,
                existing.get("blockedRows", []),
                _accounts_for(existing, period),
                period,
            )
            active_blocks = [
                block
                for block in existing.get("blockedRows", [])
                if block.get("clearedFrom") is None
                or snap.month_index(period)
                < snap.month_index(block["clearedFrom"])
            ]
            store.commit_period(
                result, period, [block["objectId"] for block in active_blocks]
            )
    else:
        if document is None:
            fail(
                E.E_INPUT_REQUIRED,
                "/input",
                "an input document is required without a state root",
            )
        basis = candidate
        result = compute_batch(basis, period)
        result = _merge_row_blocks(
            result, row_blocks, _accounts_for(basis, period), period
        )

    write_outputs(args.out, result)
    print(
        "EFS-R05 amortize: period=%s status=%s voucher=%s objects=%d total=%s"
        % (
            period,
            result["status"],
            result["voucherStatus"],
            result["totals"]["objectCount"],
            result["totals"]["totalPeriodAmortization"],
        )
    )
    if result["blockedItems"]:
        print(
            "blocked=%s"
            % ",".join(item["objectId"] for item in result["blockedItems"])
        )
    if result["notEffectiveObjectIds"]:
        print("not-effective=%s" % ",".join(result["notEffectiveObjectIds"]))
    print("outputs are candidate/not-posted; review %s/summary.md" % args.out)
    return 0

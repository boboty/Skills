"""EFS-02 lightweight batch depreciation entry and business memory.

This module is the only writer of the account-set business memory (``basis.json``
and ``runs/<periodId>.json``) and the only batch calculation orchestrator. It
never re-implements depreciation: every asset month is computed by
``depreciation.compute_asset_depreciation`` and every schedule by
``depreciation._schedule_of`` (the two pure helpers T1 exposes for the month-end
and batch paths).

Design boundaries:

* The asset basis is versioned per ``effectivePeriod``. A target period only
  uses the latest revision whose ``effectivePeriod`` is not later than the
  target, so a recorded change never silently rewrites an earlier month.
* Every computation starts from that revision's ``baselinePeriod`` +
  ``baselineCumulativeDepreciation`` and walks forward month by month. Saved
  runs are query archives, never an accumulation base.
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
import time
import uuid

import depreciation
import month_end_snapshot as snap
from efs_core import errors as E
from efs_core import ids
from efs_core.amounts import (
    format_amount,
    fraction_digits,
    parse_amount_text,
    quantize_amount,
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
VERSION_BASIS = "efs/asset-basis/v1"
VERSION_RESULT = "efs/depreciation-batch-result/v1"
VERSION_SUMMARY = "efs/asset-basis-summary/v1"

MODULE = depreciation.MODULE
SOURCE_SYSTEM = "asset-batch"
SOURCE_ID = "depreciation-batch"
STATE_DIRNAME = "fixed-asset-depreciation"
BASIS_NAME = "basis.json"
RUNS_DIRNAME = "runs"
LOCK_NAME = ".basis.lock"

ROUNDING_MODES = ("HALF_UP", "HALF_EVEN")
MONTHS_BASES = ("OPENING", "CLOSING")
BASELINE_SOURCES = ("book_confirmed", "user_provided", "initial_zero")
ACTIONS = ("init", "add", "update", "show")

E_BATCH_INPUT = "EFS_BATCH_INPUT_INVALID"
E_BATCH_CONFLICT = "EFS_BATCH_CONFLICT"
E_BATCH_DUPLICATE = "EFS_BATCH_DUPLICATE_ASSET"
E_BATCH_IDENTITY = "EFS_BATCH_IDENTITY_MISMATCH"
E_BATCH_LAYOUT = "EFS_BATCH_STATE_LAYOUT"
E_BATCH_STATE = "EFS_BATCH_STATE_INVALID"
E_BATCH_LOCK = "EFS_BATCH_LOCK_TIMEOUT"
E_BATCH_BASIS_MISSING = "EFS_BATCH_BASIS_MISSING"
E_BATCH_CONCURRENT = "EFS_BATCH_CONCURRENT_WRITE"

POLICY_FIELDS = ("scale", "rounding", "depreciationMethod", "startRule", "endRule")
DOCUMENT_FIELDS = (
    "schemaVersion",
    "companyId",
    "ledgerId",
    "currency",
    "periodId",
    "effectivePeriod",
    "policy",
    "accounts",
    "assets",
)
ASSET_FIELDS = (
    "assetId",
    "assetName",
    "originalCost",
    "residualValue",
    "residualRate",
    "usefulLifeMonths",
    "inServicePeriod",
    "inServiceDate",
    "disposalPeriod",
    "disposalDate",
    "monthsDepreciated",
    "monthsBasis",
    "monthsPeriod",
    "baselinePeriod",
    "baselineCumulativeDepreciation",
    "baselineSource",
    "expenseAccountCode",
    "accumulatedDepreciationCode",
    "externalCurrentDepreciation",
)
BASIS_FIELDS = (
    "schemaVersion",
    "moduleVersion",
    "companyId",
    "ledgerId",
    "currency",
    "policy",
    "accounts",
    "assets",
)
RECORD_FIELDS = ("assetId", "assetName", "revisions")
REVISION_FIELDS = (
    "effectivePeriod",
    "inServicePeriod",
    "originalCost",
    "residualValue",
    "usefulLifeMonths",
    "disposalPeriod",
    "expenseAccountCode",
    "accumulatedDepreciationCode",
    "baselinePeriod",
    "baselineMonthsDepreciated",
    "baselineCumulativeDepreciation",
    "baselineSource",
)
ACCOUNT_FIELDS = ("code", "name")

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


def _rate_text(value, path):
    """Accept an integer or decimal-string percent, returning its exact text."""
    if type(value) is int:
        if value < 0:
            fail(E_BATCH_INPUT, path, "residual rate must not be negative")
        return str(value)
    if type(value) is str:
        if parse_amount_text(value, path) is None:  # pragma: no cover - defensive
            fail(E_BATCH_INPUT, path, "residual rate is not a decimal string")
        return value
    fail(E_BATCH_INPUT, path, "residual rate must be an integer or a decimal string")


def _residual_from_rate(cost_text, rate_text, scale, rounding, path):
    cost = parse_amount_text(cost_text, path)
    rate = parse_amount_text(rate_text, path)
    if rate >= 100:
        fail(E_BATCH_INPUT, path, "residual rate must be below 100 percent")
    exact = decimal.Decimal(0)
    with decimal.localcontext(
        decimal.Context(
            prec=max(len(cost.as_tuple().digits), len(rate.as_tuple().digits)) + 32,
            rounding=decimal.ROUND_HALF_UP,
        )
    ):
        exact = cost * rate / decimal.Decimal(100)
    return format_amount(quantize_amount(exact, scale, rounding, path), scale)


def _parse_policy(obj, path):
    require_object(obj, path)
    check_fields(obj, POLICY_FIELDS, path)
    scale = require_int(obj["scale"], path + "/scale", minimum=0)
    rounding = require_enum(obj["rounding"], ROUNDING_MODES, path + "/rounding")
    method = require_enum(
        obj["depreciationMethod"],
        depreciation.METHODS,
        path + "/depreciationMethod",
    )
    start_rule = require_enum(
        obj["startRule"], depreciation.START_RULES, path + "/startRule"
    )
    end_rule = require_enum(obj["endRule"], depreciation.END_RULES, path + "/endRule")
    return {
        "scale": scale,
        "rounding": rounding,
        "depreciationMethod": method,
        "startRule": start_rule,
        "endRule": end_rule,
    }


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
        items.append({"code": code, "name": _optional_text(raw.get("name"), item_path + "/name")})
    items.sort(key=lambda item: item["code"])
    return items


def _schedule_of(policy, in_service_period, disposal_period, useful_life_months):
    return depreciation._schedule_of(
        policy["startRule"],
        policy["endRule"],
        in_service_period,
        disposal_period,
        useful_life_months,
    )


def _closing_months(schedule, period):
    """Number of depreciation months accrued through the end of ``period``."""
    start = snap.month_index(schedule["startMonth"])
    last = snap.month_index(schedule["lastDepreciationMonth"])
    index = snap.month_index(period)
    if index < start:
        return 0
    if index > last:
        return last - start + 1
    return index - start + 1


def _eligible_months(schedule, lower, upper):
    """Number of depreciation months inside the inclusive month range."""
    if snap.month_index(lower) > snap.month_index(upper):
        return 0
    start = snap.month_index(schedule["startMonth"])
    last = snap.month_index(schedule["lastDepreciationMonth"])
    low = max(snap.month_index(lower), start)
    high = min(snap.month_index(upper), last)
    return max(0, high - low + 1)


def _convert_months(stated, months_period, baseline_period, schedule, basis):
    """Translate a stated month count into the baseline period's closing count."""
    if basis == "CLOSING":
        closing = stated
    else:
        closing = stated + _eligible_months(schedule, months_period, months_period)
    if snap.month_index(months_period) >= snap.month_index(baseline_period):
        return closing - _eligible_months(
            schedule,
            snap.next_period(baseline_period),
            months_period,
        )
    return closing + _eligible_months(
        schedule,
        snap.next_period(months_period),
        baseline_period,
    )


def _deterministic_uuid(*parts):
    digest = bytearray(hashlib.sha256(canonical_bytes(list(parts))).digest()[:16])
    digest[6] = (digest[6] & 0x0F) | 0x40
    digest[8] = (digest[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(digest)))


# ---------------------------------------------------------------------------
# Asset row normalisation
# ---------------------------------------------------------------------------


def _split_service(obj, path):
    """Read exactly one of ``inServicePeriod`` / ``inServiceDate``."""
    period = obj.get("inServicePeriod", _MISSING)
    date = obj.get("inServiceDate", _MISSING)
    if period is not _MISSING and date is not _MISSING:
        fail(E_BATCH_INPUT, path, "inServicePeriod and inServiceDate are mutually exclusive")
    if period is not _MISSING:
        return _period(period, path + "/inServicePeriod")
    if date is not _MISSING:
        return _month_of_date(date, path + "/inServiceDate")
    fail(E_BATCH_INPUT, path, "inServicePeriod or inServiceDate is required")


def _split_disposal(obj, path):
    """Read the disposal month; an explicit null clears a disposal."""
    period = obj.get("disposalPeriod", _MISSING)
    date = obj.get("disposalDate", _MISSING)
    if period is not _MISSING and date is not _MISSING:
        fail(E_BATCH_INPUT, path, "disposalPeriod and disposalDate are mutually exclusive")
    if period is not _MISSING:
        return None if period is None else _period(period, path + "/disposalPeriod")
    if date is not _MISSING:
        return None if date is None else _month_of_date(date, path + "/disposalDate")
    return _MISSING


def _split_residual(obj, path):
    value = obj.get("residualValue", _MISSING)
    rate = obj.get("residualRate", _MISSING)
    if value is not _MISSING and rate is not _MISSING:
        fail(E_BATCH_INPUT, path, "residualValue and residualRate are mutually exclusive")
    return value, rate


def _parse_asset_row(obj, path, require_full):
    """Parse one input row into a partial fact set (``_MISSING`` when absent)."""
    require_object(obj, path)
    required = ("assetId",) if not require_full else (
        "assetId",
        "originalCost",
        "usefulLifeMonths",
        "monthsDepreciated",
        "baselineCumulativeDepreciation",
    )
    check_fields(obj, required, path, allowed=ASSET_FIELDS)

    def _opt(key):
        value = obj.get(key, _MISSING)
        return _MISSING if value is None else value

    row = {
        "assetId": ids.require_id(obj["assetId"], path + "/assetId"),
        "assetName": _opt("assetName"),
        "originalCost": _opt("originalCost"),
        "usefulLifeMonths": _opt("usefulLifeMonths"),
        "monthsDepreciated": _opt("monthsDepreciated"),
        "baselineCumulativeDepreciation": _opt("baselineCumulativeDepreciation"),
        "monthsBasis": _opt("monthsBasis"),
        "monthsPeriod": _opt("monthsPeriod"),
        "baselinePeriod": _opt("baselinePeriod"),
        "baselineSource": _opt("baselineSource"),
        "expenseAccountCode": obj.get("expenseAccountCode", _MISSING),
        "accumulatedDepreciationCode": obj.get(
            "accumulatedDepreciationCode", _MISSING
        ),
        "externalCurrentDepreciation": _opt("externalCurrentDepreciation"),
        "path": path,
    }
    value, rate = _split_residual(obj, path)
    row["residualValue"] = value
    row["residualRate"] = rate
    row["inServicePeriod"] = _split_service(obj, path) if (
        "inServicePeriod" in obj or "inServiceDate" in obj
    ) else _MISSING
    row["disposalPeriod"] = _split_disposal(obj, path)
    return row


def _row_has_baseline(row):
    return (
        row["monthsDepreciated"] is not _MISSING
        or row["baselineCumulativeDepreciation"] is not _MISSING
    )


def _resolve_revision(row, base, policy, document_period, effective_period, scale):
    """Build the stored revision for one asset row.

    ``base`` is the revision being amended/extended (``None`` for a new asset).
    Calendars and amounts are validated here; the resulting revision is
    guaranteed to be internally consistent with its own schedule so every later
    computation can trust it.
    """
    path = row["path"]
    in_service = row["inServicePeriod"]
    if in_service is _MISSING:
        in_service = base["inServicePeriod"] if base is not None else _MISSING
    if in_service is _MISSING:
        fail(E_BATCH_INPUT, path, "inServicePeriod or inServiceDate is required")

    life = row["usefulLifeMonths"]
    if life is _MISSING:
        life = base["usefulLifeMonths"] if base is not None else _MISSING
    life = require_int(life, path + "/usefulLifeMonths", minimum=1)

    if row["originalCost"] is _MISSING and base is None:
        fail(E_BATCH_INPUT, path + "/originalCost", "originalCost is required")
    cost_text = (
        _amount(row["originalCost"], path + "/originalCost", scale)
        if row["originalCost"] is not _MISSING
        else base["originalCost"]
    )

    residual_value, residual_rate = row["residualValue"], row["residualRate"]
    if residual_value is not _MISSING:
        residual_text = _amount(residual_value, path + "/residualValue", scale)
    elif residual_rate is not _MISSING:
        residual_text = _residual_from_rate(
            cost_text,
            _rate_text(residual_rate, path + "/residualRate"),
            scale,
            policy["rounding"],
            path + "/residualRate",
        )
    elif base is not None:
        residual_text = base["residualValue"]
    else:
        fail(
            E_BATCH_INPUT,
            path,
            "residualValue or residualRate is required",
        )
    if parse_amount_text(residual_text, path) >= parse_amount_text(cost_text, path):
        fail(
            E_BATCH_INPUT,
            path + "/residualValue",
            "the residual must be below the original cost",
        )

    disposal = row["disposalPeriod"]
    if disposal is _MISSING:
        disposal = base["disposalPeriod"] if base is not None else None
    schedule = _schedule_of(policy, in_service, disposal, life)

    if _row_has_baseline(row):
        if (
            row["monthsDepreciated"] is _MISSING
            or row["baselineCumulativeDepreciation"] is _MISSING
        ):
            fail(
                E_BATCH_INPUT,
                path,
                "a new baseline needs monthsDepreciated and baselineCumulativeDepreciation",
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
        months_period = row["monthsPeriod"]
        if months_period is _MISSING:
            months_period = document_period
        else:
            months_period = _period(months_period, path + "/monthsPeriod")
        stated = require_int(
            row["monthsDepreciated"],
            path + "/monthsDepreciated",
            minimum=0,
            maximum=life,
        )
        cumulative = _amount(
            row["baselineCumulativeDepreciation"],
            path + "/baselineCumulativeDepreciation",
            scale,
        )
        basis = row["monthsBasis"]
        expected = _closing_months(schedule, baseline_period)
        if basis is _MISSING:
            candidates = {}
            for candidate in MONTHS_BASES:
                candidates[candidate] = _convert_months(
                    stated, months_period, baseline_period, schedule, candidate
                )
            matches = [name for name, value in candidates.items() if value == expected]
            if len(matches) == 1:
                basis = matches[0]
            elif len(matches) == 2:
                basis = "CLOSING"
            else:
                fail(
                    E_BATCH_INPUT,
                    path + "/monthsDepreciated",
                    (
                        "the stated month count is inconsistent with the depreciation "
                        "schedule: baseline %s expects %d months, CLOSING gives %d and "
                        "OPENING gives %d"
                        % (
                            baseline_period,
                            expected,
                            candidates["CLOSING"],
                            candidates["OPENING"],
                        )
                    ),
                )
        else:
            basis = require_enum(basis, MONTHS_BASES, path + "/monthsBasis")
            converted = _convert_months(
                stated, months_period, baseline_period, schedule, basis
            )
            if converted != expected:
                fail(
                    E_BATCH_INPUT,
                    path + "/monthsDepreciated",
                    (
                        "monthsBasis=%s gives %d months at %s but the schedule expects %d"
                        % (basis, converted, baseline_period, expected)
                    ),
                )
        source = row["baselineSource"]
        if source is _MISSING:
            if parse_amount_text(cumulative, path) == 0 and expected == 0:
                source = "initial_zero"
            else:
                fail(
                    E_BATCH_INPUT,
                    path + "/baselineSource",
                    "baselineSource is required for a non-zero opening",
                )
        else:
            source = require_enum(source, BASELINE_SOURCES, path + "/baselineSource")
        if source == "initial_zero" and (
            parse_amount_text(cumulative, path) != 0 or expected != 0
        ):
            fail(
                E_BATCH_INPUT,
                path + "/baselineSource",
                "initial_zero requires a zero opening cumulative and zero months",
            )
    else:
        if base is None:
            fail(
                E_BATCH_INPUT,
                path,
                "monthsDepreciated and baselineCumulativeDepreciation are required",
            )
        for key in ("monthsBasis", "monthsPeriod", "baselinePeriod", "baselineSource"):
            if row[key] is not _MISSING:
                fail(
                    E_BATCH_INPUT,
                    path + "/" + key,
                    (
                        "%s only applies to a new baseline; supply monthsDepreciated "
                        "and baselineCumulativeDepreciation as well, or omit it" % key
                    ),
                )
        baseline_period = base["baselinePeriod"]
        expected = _closing_months(schedule, baseline_period)
        if expected != base["baselineMonthsDepreciated"]:
            fail(
                E_BATCH_CONFLICT,
                path + "/usefulLifeMonths",
                (
                    "the changed terms no longer match the carried baseline: baseline %s "
                    "expects %d months but the stored revision has %d; record a new "
                    "confirmed baseline from %s"
                    % (
                        baseline_period,
                        expected,
                        base["baselineMonthsDepreciated"],
                        effective_period,
                    )
                ),
            )
        cumulative = base["baselineCumulativeDepreciation"]
        source = base["baselineSource"]

    def _account(value, fallback_key):
        if value is _MISSING:
            if base is not None:
                return base[fallback_key]
            return None
        if value is None:
            return None
        return ids.require_id(value, path + "/" + fallback_key)

    expense = _account(row["expenseAccountCode"], "expenseAccountCode")
    accumulated = _account(
        row["accumulatedDepreciationCode"], "accumulatedDepreciationCode"
    )
    return {
        "effectivePeriod": effective_period,
        "inServicePeriod": in_service,
        "originalCost": cost_text,
        "residualValue": residual_text,
        "usefulLifeMonths": life,
        "disposalPeriod": disposal,
        "expenseAccountCode": expense,
        "accumulatedDepreciationCode": accumulated,
        "baselinePeriod": baseline_period,
        "baselineMonthsDepreciated": _closing_months(schedule, baseline_period),
        "baselineCumulativeDepreciation": cumulative,
        "baselineSource": source,
    }


# ---------------------------------------------------------------------------
# Document parsing
# ---------------------------------------------------------------------------


def parse_batch_document(obj, action):
    """Normalise one batch JSON document for ``init`` / ``add`` / ``update``."""
    path = "/"
    require_object(obj, path)
    require_full = action in ("init", "add")
    required = ["schemaVersion", "companyId", "ledgerId", "currency", "periodId", "assets"]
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
    effective_period = obj.get("effectivePeriod")
    if effective_period is None:
        effective_period = document_period
    else:
        effective_period = _period(effective_period, "/effectivePeriod")
    policy = _parse_policy(obj["policy"], "/policy") if "policy" in obj else None
    accounts = _parse_accounts(obj.get("accounts"), "/accounts")
    assets = require_array(obj["assets"], "/assets")
    if not assets:
        fail(E_BATCH_INPUT, "/assets", "at least one asset is required")
    rows = []
    seen = set()
    external = {}
    for index, raw in enumerate(assets):
        row = _parse_asset_row(raw, "/assets/%d" % index, require_full)
        if row["assetId"] in seen:
            fail(E_BATCH_DUPLICATE, "/assets/%d/assetId" % index, "duplicate assetId")
        seen.add(row["assetId"])
        if row["externalCurrentDepreciation"] is not _MISSING:
            if policy is None:
                fail(
                    E_BATCH_INPUT,
                    "/assets/%d/externalCurrentDepreciation" % index,
                    "externalCurrentDepreciation needs the policy scale",
                )
            external[row["assetId"]] = _amount(
                row["externalCurrentDepreciation"],
                "/assets/%d/externalCurrentDepreciation" % index,
                policy["scale"],
            )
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
        "external": external,
    }


# ---------------------------------------------------------------------------
# Stored basis construction and merging
# ---------------------------------------------------------------------------


def _build_basis(doc):
    policy = doc["policy"]
    if policy is None:
        fail(E_BATCH_INPUT, "/policy", "policy is required")
    records = []
    seen = set()
    for row in doc["rows"]:
        if row["assetId"] in seen:  # pragma: no cover - guarded by the parser
            fail(E_BATCH_DUPLICATE, row["path"] + "/assetId", "duplicate assetId")
        seen.add(row["assetId"])
        revision = _resolve_revision(
            row,
            None,
            policy,
            doc["periodId"],
            doc["effectivePeriod"],
            policy["scale"],
        )
        records.append(
            {
                "assetId": row["assetId"],
                "assetName": None if row["assetName"] is _MISSING else row["assetName"],
                "revisions": [revision],
            }
        )
    records.sort(key=lambda item: item["assetId"])
    return {
        "schemaVersion": VERSION_BASIS,
        "moduleVersion": MODULE_VERSION,
        "companyId": doc["companyId"],
        "ledgerId": doc["ledgerId"],
        "currency": doc["currency"],
        "policy": policy,
        "accounts": doc["accounts"],
        "assets": records,
    }


def _latest_revision(record):
    return record["revisions"][-1]


def _mode_add(basis, doc):
    if doc["policy"] is not None and doc["policy"] != basis["policy"]:
        fail(
            E_BATCH_CONFLICT,
            "/policy",
            "the account set policy is established by init and cannot change through add",
        )
    by_id = {record["assetId"]: record for record in basis["assets"]}
    merged = list(basis["assets"])
    for row in doc["rows"]:
        if row["assetId"] in by_id:
            existing = by_id[row["assetId"]]
            candidate = _resolve_revision(
                row,
                None,
                basis["policy"],
                doc["periodId"],
                doc["effectivePeriod"],
                basis["policy"]["scale"],
            )
            if candidate == _latest_revision(existing):
                continue
            fail(
                E_BATCH_CONFLICT,
                row["path"] + "/assetId",
                (
                    "asset %s already exists with different facts (%s); list it "
                    "under action=update to record a change"
                    % (row["assetId"], ", ".join(_changed_fields(candidate, _latest_revision(existing))))
                ),
            )
        revision = _resolve_revision(
            row,
            None,
            basis["policy"],
            doc["periodId"],
            doc["effectivePeriod"],
            basis["policy"]["scale"],
        )
        record = {
            "assetId": row["assetId"],
            "assetName": None if row["assetName"] is _MISSING else row["assetName"],
            "revisions": [revision],
        }
        merged.append(record)
        by_id[record["assetId"]] = record
    merged.sort(key=lambda item: item["assetId"])
    return _with_assets(basis, merged, doc["accounts"])


def _mode_update(basis, doc):
    if doc["policy"] is not None and doc["policy"] != basis["policy"]:
        fail(
            E_BATCH_CONFLICT,
            "/policy",
            "the account set policy cannot change through update",
        )
    by_id = {record["assetId"]: record for record in basis["assets"]}
    merged = []
    for record in basis["assets"]:
        row = next((item for item in doc["rows"] if item["assetId"] == record["assetId"]), None)
        if row is None:
            merged.append(record)
            continue
        latest = _latest_revision(record)
        if snap.month_index(doc["effectivePeriod"]) < snap.month_index(
            latest["effectivePeriod"]
        ):
            fail(
                E_BATCH_CONFLICT,
                row["path"] + "/effectivePeriod",
                (
                    "effectivePeriod %s precedes the latest recorded revision %s for "
                    "asset %s" % (
                        doc["effectivePeriod"],
                        latest["effectivePeriod"],
                        record["assetId"],
                    )
                ),
            )
        # Merge onto the revision currently in force: replacing the latest
        # revision amends it, a later effective period extends it.
        base = latest
        revision = _resolve_revision(
            row,
            base,
            basis["policy"],
            doc["periodId"],
            doc["effectivePeriod"],
            basis["policy"]["scale"],
        )
        revisions = list(record["revisions"])
        same_calc = {
            key: value for key, value in revision.items() if key != "effectivePeriod"
        } == {
            key: value for key, value in latest.items() if key != "effectivePeriod"
        }
        if snap.month_index(doc["effectivePeriod"]) == snap.month_index(
            latest["effectivePeriod"]
        ):
            revisions[-1] = revision
        elif same_calc:
            # A pure effective-period bump without a fact change is not a new
            # revision; keep the memory minimal.
            revisions = list(record["revisions"])
        else:
            revisions.append(revision)
        name = record["assetName"]
        if row["assetName"] is not _MISSING:
            name = row["assetName"]
        merged.append(
            {"assetId": record["assetId"], "assetName": name, "revisions": revisions}
        )
    unknown = [row for row in doc["rows"] if row["assetId"] not in by_id]
    if unknown:
        fail(
            E_BATCH_CONFLICT,
            unknown[0]["path"] + "/assetId",
            "asset %s is not recorded; use action=add" % unknown[0]["assetId"],
        )
    merged.sort(key=lambda item: item["assetId"])
    return _with_assets(basis, merged, doc["accounts"])


def _changed_fields(left, right):
    return sorted(key for key in REVISION_FIELDS if left.get(key) != right.get(key))


def _with_assets(basis, assets, accounts):
    updated = {
        "schemaVersion": VERSION_BASIS,
        "moduleVersion": MODULE_VERSION,
        "companyId": basis["companyId"],
        "ledgerId": basis["ledgerId"],
        "currency": basis["currency"],
        "policy": basis["policy"],
        "accounts": accounts or basis["accounts"],
        "assets": assets,
    }
    return updated


def validate_basis(obj, path="/basis"):
    """Strictly validate a stored basis document before using it."""
    require_object(obj, path)
    check_fields(obj, BASIS_FIELDS, path)
    if obj["schemaVersion"] != VERSION_BASIS:
        fail(E_BATCH_STATE, path + "/schemaVersion", "unsupported stored basis version")
    ids.require_module_version(obj["moduleVersion"], path + "/moduleVersion")
    ids.require_id(obj["companyId"], path + "/companyId")
    ids.require_id(obj["ledgerId"], path + "/ledgerId")
    ids.require_currency(obj["currency"], path + "/currency")
    policy = _parse_policy(obj["policy"], path + "/policy")
    _parse_accounts(obj.get("accounts"), path + "/accounts")
    assets = []
    seen = set()
    for index, raw in enumerate(require_array(obj["assets"], path + "/assets")):
        item_path = "%s/assets/%d" % (path, index)
        require_object(raw, item_path)
        check_fields(raw, ("assetId", "revisions"), item_path, allowed=RECORD_FIELDS)
        asset_id = ids.require_id(raw["assetId"], item_path + "/assetId")
        if asset_id in seen:
            fail(E_BATCH_STATE, item_path + "/assetId", "duplicate stored assetId")
        seen.add(asset_id)
        revisions = []
        last_index = None
        for rindex, raw_revision in enumerate(
            require_array(raw["revisions"], item_path + "/revisions")
        ):
            rpath = "%s/revisions/%d" % (item_path, rindex)
            require_object(raw_revision, rpath)
            check_fields(raw_revision, REVISION_FIELDS, rpath)
            revision = _validate_stored_revision(raw_revision, rpath, policy)
            index_value = snap.month_index(revision["effectivePeriod"])
            if last_index is not None and index_value <= last_index:
                fail(
                    E_BATCH_STATE,
                    rpath + "/effectivePeriod",
                    "asset revisions must be strictly increasing",
                )
            last_index = index_value
            revisions.append(revision)
        if not revisions:
            fail(E_BATCH_STATE, item_path + "/revisions", "an asset needs a revision")
        assets.append(
            {
                "assetId": asset_id,
                "assetName": _optional_text(
                    raw.get("assetName"), item_path + "/assetName"
                ),
                "revisions": revisions,
            }
        )
    return {
        "schemaVersion": VERSION_BASIS,
        "moduleVersion": obj["moduleVersion"],
        "companyId": obj["companyId"],
        "ledgerId": obj["ledgerId"],
        "currency": obj["currency"],
        "policy": policy,
        "accounts": _parse_accounts(obj.get("accounts"), path + "/accounts"),
        "assets": assets,
    }


def _validate_stored_revision(raw, path, policy):
    revision = dict(raw)
    revision["effectivePeriod"] = _period(raw["effectivePeriod"], path + "/effectivePeriod")
    revision["inServicePeriod"] = _period(
        raw["inServicePeriod"], path + "/inServicePeriod"
    )
    revision["disposalPeriod"] = (
        None
        if raw["disposalPeriod"] is None
        else _period(raw["disposalPeriod"], path + "/disposalPeriod")
    )
    revision["usefulLifeMonths"] = require_int(
        raw["usefulLifeMonths"], path + "/usefulLifeMonths", minimum=1
    )
    revision["originalCost"] = _amount(raw["originalCost"], path + "/originalCost", policy["scale"])
    revision["residualValue"] = _amount(
        raw["residualValue"], path + "/residualValue", policy["scale"]
    )
    if parse_amount_text(revision["residualValue"], path) >= parse_amount_text(
        revision["originalCost"], path
    ):
        fail(
            E_BATCH_STATE,
            path + "/residualValue",
            "the residual must be below the original cost",
        )
    revision["baselinePeriod"] = _period(raw["baselinePeriod"], path + "/baselinePeriod")
    revision["baselineMonthsDepreciated"] = require_int(
        raw["baselineMonthsDepreciated"],
        path + "/baselineMonthsDepreciated",
        minimum=0,
        maximum=revision["usefulLifeMonths"],
    )
    revision["baselineCumulativeDepreciation"] = _amount(
        raw["baselineCumulativeDepreciation"],
        path + "/baselineCumulativeDepreciation",
        policy["scale"],
    )
    revision["baselineSource"] = require_enum(
        raw["baselineSource"], BASELINE_SOURCES, path + "/baselineSource"
    )
    for key in ("expenseAccountCode", "accumulatedDepreciationCode"):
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
        policy,
        revision["inServicePeriod"],
        revision["disposalPeriod"],
        revision["usefulLifeMonths"],
    )
    expected = _closing_months(schedule, revision["baselinePeriod"])
    if expected != revision["baselineMonthsDepreciated"]:
        fail(
            E_BATCH_STATE,
            path + "/baselineMonthsDepreciated",
            "the stored baseline months do not match the stored schedule",
        )
    if revision["baselineSource"] == "initial_zero" and (
        parse_amount_text(
            revision["baselineCumulativeDepreciation"], path
        )
        != 0
        or revision["baselineMonthsDepreciated"] != 0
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


def resolve_state_root(value):
    """Resolve a state root, refusing anything inside the installation tree."""
    if not value:
        fail(E.E_INPUT_REQUIRED, "/state", "an explicit state root is required")
    resolved = os.path.realpath(os.path.abspath(value))
    install = _installation_root()
    if resolved == install or resolved.startswith(install + os.sep):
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
        self.directory = os.path.join(
            self.root, self.company_id, self.ledger_id, STATE_DIRNAME
        )
        self.basis_path = os.path.join(self.directory, BASIS_NAME)
        self.lock_path = os.path.join(self.directory, LOCK_NAME)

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
        data = canonical_bytes(basis) + b"\n"
        if os.path.isfile(self.basis_path):
            with open(self.basis_path, "rb") as handle:
                if handle.read() == data:
                    return False
        _atomic_write(self.basis_path, data)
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

    def show(self):
        basis = self.read_basis()
        if basis is None:
            fail(
                E_BATCH_BASIS_MISSING,
                "/basis",
                "no saved basis exists for this company and ledger",
            )
        assets = []
        for record in basis["assets"]:
            revision = _latest_revision(record)
            assets.append(
                {
                    "assetId": record["assetId"],
                    "assetName": record["assetName"],
                    "effectivePeriod": revision["effectivePeriod"],
                    "inServicePeriod": revision["inServicePeriod"],
                    "usefulLifeMonths": revision["usefulLifeMonths"],
                    "originalCost": revision["originalCost"],
                    "residualValue": revision["residualValue"],
                    "disposalPeriod": revision["disposalPeriod"],
                    "baselinePeriod": revision["baselinePeriod"],
                    "baselineMonthsDepreciated": revision["baselineMonthsDepreciated"],
                    "baselineCumulativeDepreciation": revision[
                        "baselineCumulativeDepreciation"
                    ],
                    "baselineSource": revision["baselineSource"],
                    "expenseAccountCode": revision["expenseAccountCode"],
                    "accumulatedDepreciationCode": revision[
                        "accumulatedDepreciationCode"
                    ],
                    "accountsComplete": bool(
                        revision["expenseAccountCode"]
                        and revision["accumulatedDepreciationCode"]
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
            "assetCount": len(assets),
            "assets": assets,
        }


# ---------------------------------------------------------------------------
# Batch computation
# ---------------------------------------------------------------------------


def _kernel_call(revision, policy, period, months, cumulative, opening_basis):
    return depreciation.compute_asset_depreciation(
        period_id=period,
        scale=policy["scale"],
        rounding=policy["rounding"],
        method=policy["depreciationMethod"],
        start_rule=policy["startRule"],
        end_rule=policy["endRule"],
        asset_id=revision["assetId"] if "assetId" in revision else "",
        original_cost=revision["originalCost"],
        residual_value=revision["residualValue"],
        useful_life_months=revision["usefulLifeMonths"],
        in_service_period=revision["inServicePeriod"],
        disposal_period=revision["disposalPeriod"],
        opening_months_depreciated=months,
        opening_cumulative_depreciation=cumulative,
        opening_basis=opening_basis,
    )


def _baseline_fact_key(revision):
    """The four stored fields that describe one carried opening baseline."""
    return (
        revision["baselinePeriod"],
        revision["baselineMonthsDepreciated"],
        revision["baselineCumulativeDepreciation"],
        revision["baselineSource"],
    )


def _revision_for_month(revisions, period):
    """The last revision whose effective period is on or before ``period``.

    ``revisions`` is the contiguous run that shares the target baseline and is
    ordered by effective period.  A month before the first revision's effective
    period (the run-up needed to establish the opening) still uses that first
    revision, mirroring how a single revision projects from its baseline.
    """
    chosen = revisions[0]
    target = snap.month_index(period)
    for revision in revisions:
        if snap.month_index(revision["effectivePeriod"]) <= target:
            chosen = revision
    return chosen


def _with_asset_id(revision, asset_id):
    if revision.get("assetId") == asset_id:
        return revision
    enriched = dict(revision)
    enriched["assetId"] = asset_id
    return enriched


def _applied_segment(record, revision, period):
    """The contiguous same-baseline revisions actually walked for ``period``.

    Revisions effective after ``period`` never participate, so a future revision
    cannot change an earlier month's applied basis.  Starting from the target
    revision, earlier revisions that still share its baseline fact group are
    kept; a different baseline ends the run.
    """
    target = snap.month_index(period)
    applicable = [
        item
        for item in record["revisions"]
        if snap.month_index(item["effectivePeriod"]) <= target
    ]
    key = _baseline_fact_key(revision)
    first = len(applicable) - 1
    while first > 0 and _baseline_fact_key(applicable[first - 1]) == key:
        first -= 1
    return applicable[first:]


def _compute_one(record, revision, policy, period):
    """Walk from the carried baseline to ``period`` using the single core.

    Only revisions effective on or before ``period`` participate.  Starting from
    the target revision, earlier revisions that still share its baseline fact
    group are kept; a different baseline ends the run.  The first revision of
    that run projects from its baseline, and every later revision switches terms
    only from its own effective month.  This way a parameter change continues
    from the previous month's closing instead of rewriting earlier months.
    """
    if snap.month_index(period) <= snap.month_index(revision["baselinePeriod"]):
        fail(
            E_BATCH_INPUT,
            "/periodId",
            (
                "period %s is not after the baseline period %s for asset %s"
                % (period, revision["baselinePeriod"], record["assetId"])
            ),
        )
    run = _applied_segment(record, revision, period)
    months = run[0]["baselineMonthsDepreciated"]
    cumulative = parse_amount_text(run[0]["baselineCumulativeDepreciation"], "/basis")
    cursor = snap.next_period(run[0]["baselinePeriod"])
    while snap.month_index(cursor) < snap.month_index(period):
        step = _kernel_call(
            _with_asset_id(_revision_for_month(run, cursor), record["assetId"]),
            policy,
            cursor,
            months,
            cumulative,
            "projected",
        )
        months = step.closing_months_depreciated
        cumulative = step.closing_cumulative
        cursor = snap.next_period(cursor)
    current = _with_asset_id(_revision_for_month(run, period), record["assetId"])
    opening_basis = (
        "book_confirmed"
        if current["baselineSource"] == "book_confirmed"
        and snap.month_index(period) == snap.month_index(current["baselinePeriod"]) + 1
        else "projected"
    )
    return _kernel_call(current, policy, period, months, cumulative, opening_basis)


def _select_revision(record, period):
    selected = None
    target = snap.month_index(period)
    for revision in record["revisions"]:
        if snap.month_index(revision["effectivePeriod"]) <= target:
            selected = revision
    return selected


def _difference(computed_text, external_text, scale):
    computed = parse_amount_text(computed_text, "/computed")
    external = parse_amount_text(external_text, "/external")
    delta = computed - external
    return format_amount(
        quantize_amount(delta, scale, "HALF_UP"), scale
    )


def _detail(record, revision, core, policy, external):
    data = core.to_dict(policy["scale"])
    data["assetName"] = record["assetName"]
    data["effectivePeriod"] = revision["effectivePeriod"]
    data["inServicePeriod"] = revision["inServicePeriod"]
    data["disposalPeriod"] = revision["disposalPeriod"]
    data["usefulLifeMonths"] = revision["usefulLifeMonths"]
    data["originalCost"] = revision["originalCost"]
    data["residualValue"] = revision["residualValue"]
    data["baselinePeriod"] = revision["baselinePeriod"]
    data["baselineSource"] = revision["baselineSource"]
    data["expenseAccountCode"] = revision["expenseAccountCode"]
    data["accumulatedDepreciationCode"] = revision[
        "accumulatedDepreciationCode"
    ]
    if external is None:
        data["externalCurrentDepreciation"] = None
        data["differenceToExternal"] = None
    else:
        data["externalCurrentDepreciation"] = external
        data["differenceToExternal"] = _difference(
            data["periodDepreciation"], external, policy["scale"]
        )
    return data


def _voucher(company, ledger, currency, period, policy, details):
    """Aggregate a balanced candidate voucher from the computed details."""
    expense = {}
    accumulated = {}
    for item in details:
        amount = parse_amount_text(item["periodDepreciation"], "/detail")
        if amount == 0:
            continue
        expense[item["expenseAccountCode"]] = (
            expense.get(item["expenseAccountCode"], decimal.Decimal(0)) + amount
        )
        accumulated[item["accumulatedDepreciationCode"]] = (
            accumulated.get(item["accumulatedDepreciationCode"], decimal.Decimal(0))
            + amount
        )
    scale = policy["scale"]
    entries = []
    for code in sorted(expense):
        entries.append(Entry(code, "debit", format_amount(expense[code], scale)))
    for code in sorted(accumulated):
        entries.append(Entry(code, "credit", format_amount(accumulated[code], scale)))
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
        "dep-batch",
        "%s 固定资产折旧计提" % period,
        entries,
    )


def compute_batch(basis, period, external=None):
    """Compute one period for every in-effect asset of a stored basis."""
    policy = basis["policy"]
    scale = policy["scale"]
    external = external or {}
    details = []
    blocked = []
    not_effective = []
    for record in basis["assets"]:
        revision = _select_revision(record, period)
        if revision is None:
            not_effective.append(record["assetId"])
            continue
        revision = dict(revision)
        revision["assetId"] = record["assetId"]
        external_text = external.get(record["assetId"])
        try:
            core = _compute_one(record, revision, policy, period)
        except EfsError as error:
            blocked.append(
                {
                    "assetId": record["assetId"],
                    "assetName": record["assetName"],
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
        details.append(_detail(record, revision, core, policy, external_text))

    details.sort(key=lambda item: item["assetId"])
    blocked.sort(key=lambda item: item["assetId"])
    totals = _totals(details, blocked, not_effective, scale)
    status, voucher_status, missing = _status(details, blocked, totals, scale)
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
            amount = parse_amount_text(item["periodDepreciation"], "/detail")
            if amount == 0:
                continue
            trace.append(
                {
                    "assetId": item["assetId"],
                    "expenseAccountCode": item["expenseAccountCode"],
                    "accumulatedDepreciationCode": item[
                        "accumulatedDepreciationCode"
                    ],
                    "amount": item["periodDepreciation"],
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
        "blockedAssets": blocked,
        "notEffectiveAssetIds": not_effective,
        "totals": totals,
        "candidateVouchers": candidates,
        "voucherTrace": trace,
        "voucherGroups": groups,
        "missingAccounts": missing,
        "externalComparison": _external_comparison(details, scale),
        "warnings": _warnings(details, blocked, not_effective),
    }
    return result


def _voucher_groups(details, scale):
    """Aggregate the applied details by (expense, accumulated) account pair."""
    grouped = {}
    for item in details:
        amount = parse_amount_text(item["periodDepreciation"], "/detail")
        if amount == 0:
            continue
        key = (item["expenseAccountCode"], item["accumulatedDepreciationCode"])
        entry = grouped.setdefault(
            key, {"amount": decimal.Decimal(0), "assetIds": []}
        )
        entry["amount"] += amount
        entry["assetIds"].append(item["assetId"])
    groups = []
    for (expense, accumulated) in sorted(grouped):
        entry = grouped[(expense, accumulated)]
        groups.append(
            {
                "expenseAccountCode": expense,
                "accumulatedDepreciationCode": accumulated,
                "amount": _money(entry["amount"], scale),
                "assetIds": sorted(entry["assetIds"]),
            }
        )
    return groups


def _applied_basis_digest(basis, period):
    """Digest the revisions actually applied to ``period``.

    The walk for a target revision can start from an earlier revision that
    shares the same carried baseline (see ``_compute_one``), and those earlier
    terms move the opening even when the target revision is unchanged.  The
    digest therefore records the whole applied segment, while keeping the
    single-revision canonical form unchanged.  Revisions effective after
    ``period`` are excluded.

    A future revision recorded today must not change an earlier month's
    provenance digest, otherwise the historical run would look modified even
    though its calculation basis is untouched.
    """
    applied = []
    for record in basis["assets"]:
        revision = _select_revision(record, period)
        if revision is None:
            continue
        entry = {
            "assetId": record["assetId"],
            "revision": revision,
        }
        segment = _applied_segment(record, revision, period)
        if len(segment) > 1:
            entry["appliedRevisions"] = segment
        applied.append(entry)
    return sha256_hex({"policy": basis["policy"], "assets": applied})


def _totals(details, blocked, not_effective, scale):
    period_total = decimal.Decimal(0)
    closing_total = decimal.Decimal(0)
    net_total = decimal.Decimal(0)
    accrued = 0
    zero = 0
    for item in details:
        period_amount = parse_amount_text(item["periodDepreciation"], "/detail")
        period_total += period_amount
        closing_total += parse_amount_text(item["closingCumulative"], "/detail")
        net_total += parse_amount_text(item["netBookValue"], "/detail")
        if period_amount == 0:
            zero += 1
        else:
            accrued += 1
    return {
        "assetCount": len(details),
        "accruedCount": accrued,
        "noDepreciationCount": zero,
        "blockedCount": len(blocked),
        "notEffectiveCount": len(not_effective),
        "totalPeriodDepreciation": _money(period_total, scale),
        "totalClosingCumulative": _money(closing_total, scale),
        "totalNetBookValue": _money(net_total, scale),
        "coveredDepreciation": _money(period_total, scale),
        "uncoveredAssetIds": [item["assetId"] for item in blocked],
    }


def _money(value, scale):
    return format_amount(quantize_amount(value, scale, "HALF_UP"), scale)


def _account_conflicts(details):
    """Non-zero lines whose expense and accumulated accounts are identical.

    Booking the same account on both sides nets to zero, so such a batch cannot
    form a meaningful voucher.  Only a non-zero amount with both codes present
    and literally equal is a conflict: different assets sharing one side stay
    legal, an empty code follows the existing missing-account path, and a zero
    line never blocks.
    """
    conflicts = []
    for item in details:
        if parse_amount_text(item["periodDepreciation"], "/detail") == 0:
            continue
        expense = item["expenseAccountCode"]
        accumulated = item["accumulatedDepreciationCode"]
        if not expense or not accumulated:
            continue
        if expense != accumulated:
            continue
        conflicts.append({"assetId": item["assetId"], "accountCode": expense})
    return conflicts


def _status(details, blocked, totals, scale):
    if blocked and not details:
        return "blocked", "blocked", []
    if blocked:
        return "partial_blocked", "blocked", []
    if parse_amount_text(totals["totalPeriodDepreciation"], "/totals") == 0:
        return "computed", "no_depreciation", []
    missing = []
    for item in details:
        if parse_amount_text(item["periodDepreciation"], "/detail") == 0:
            continue
        absent = [
            key
            for key in ("expenseAccountCode", "accumulatedDepreciationCode")
            if not item[key]
        ]
        if absent:
            missing.append({"assetId": item["assetId"], "missing": absent})
    if missing:
        return "computed", "accounts_incomplete", missing
    if _account_conflicts(details):
        return "computed", "accounts_incomplete", []
    return "computed", "candidate", []


def _external_comparison(details, scale):
    items = []
    external_total = decimal.Decimal(0)
    computed_total = decimal.Decimal(0)
    provided = False
    for item in details:
        if item["externalCurrentDepreciation"] is None:
            continue
        provided = True
        external_total += parse_amount_text(
            item["externalCurrentDepreciation"], "/external"
        )
        computed_total += parse_amount_text(item["periodDepreciation"], "/detail")
        items.append(
            {
                "assetId": item["assetId"],
                "externalCurrentDepreciation": item[
                    "externalCurrentDepreciation"
                ],
                "computedPeriodDepreciation": item["periodDepreciation"],
                "difference": item["differenceToExternal"],
            }
        )
    if not provided:
        return {
            "provided": False,
            "totalExternal": None,
            "totalComputed": None,
            "difference": None,
            "items": [],
        }
    return {
        "provided": True,
        "totalExternal": _money(external_total, scale),
        "totalComputed": _money(computed_total, scale),
        "difference": _money(computed_total - external_total, scale),
        "items": items,
    }


def _warnings(details, blocked, not_effective):
    warnings = []
    projected = [
        item["assetId"] for item in details if item["openingBasis"] == "projected"
    ]
    if projected:
        warnings.append(
            {
                "code": "EFS_ASSET_OPENING_PROJECTED",
                "message": (
                    "期初累计基于已确认基线按规则推算（或用户提供口径），不是外部财务系统"
                    "最新过账余额；涉及资产：%s" % "、".join(projected)
                ),
            }
        )
    if blocked:
        warnings.append(
            {
                "code": "EFS_ASSET_BATCH_BLOCKED",
                "message": (
                    "存在阻断资产，覆盖金额仅含未阻断资产，且不生成批次建议凭证：%s"
                    % "、".join(item["assetId"] for item in blocked)
                ),
            }
        )
    if not_effective:
        warnings.append(
            {
                "code": "EFS_ASSET_NOT_EFFECTIVE",
                "message": "以下资产在该期间尚无已生效依据，未纳入计算：%s"
                % "、".join(not_effective),
            }
        )
    for conflict in _account_conflicts(details):
        warnings.append(
            {
                "code": "EFS_ASSET_ACCOUNT_CONFLICT",
                "message": (
                    "资产 %s 的费用科目与累计折旧科目均为 %s，借方与贷方使用同一"
                    "科目形成借贷冲突，未生成建议凭证；请修正该资产的科目映射后重算。"
                    % (conflict["assetId"], conflict["accountCode"])
                ),
            }
        )
    return warnings


# ---------------------------------------------------------------------------
# Output rendering
# ---------------------------------------------------------------------------


def _summary_markdown(result):
    lines = []
    lines.append("# %s 固定资产折旧批量计算" % result["periodId"])
    lines.append("")
    lines.append(
        "- 企业/账套：`%s` / `%s`（%s）"
        % (result["companyId"], result["ledgerId"], result["currency"])
    )
    lines.append("- 模块版本：`%s`" % result["moduleVersion"])
    lines.append("- 计算状态：`%s`；凭证状态：`%s`" % (result["status"], result["voucherStatus"]))
    lines.append("- 入账状态：未入账候选（`posted=false`），正式过账由外部财务系统完成")
    lines.append("")
    totals = result["totals"]
    lines.append("## 汇总")
    lines.append("")
    lines.append("| 项目 | 金额/数量 |")
    lines.append("|---|---|")
    lines.append("| 本月计提合计 | %s |" % totals["totalPeriodDepreciation"])
    lines.append("| 期末累计折旧合计 | %s |" % totals["totalClosingCumulative"])
    lines.append("| 期末净值合计 | %s |" % totals["totalNetBookValue"])
    lines.append(
        "| 资产数（计提/零计提/阻断/未生效） | %d / %d / %d / %d |"
        % (
            totals["accruedCount"],
            totals["noDepreciationCount"],
            totals["blockedCount"],
            totals["notEffectiveCount"],
        )
    )
    lines.append("")
    lines.append("## 明细")
    lines.append("")
    lines.append(
        "| 资产编码 | 名称 | 期初口径 | 期初累计 | 本月折旧 | 期末累计 | 净值 | 状态 |"
    )
    lines.append("|---|---|---|---|---|---|---|---|")
    for item in result["details"]:
        lines.append(
            "| %s | %s | %s | %s | %s | %s | %s | %s |"
            % (
                item["assetId"],
                item["assetName"] or "",
                item["openingBasis"],
                item["openingCumulative"],
                item["periodDepreciation"],
                item["closingCumulative"],
                item["netBookValue"],
                item["status"],
            )
        )
    lines.append("")
    if result["blockedAssets"]:
        lines.append("## 阻断资产")
        lines.append("")
        for item in result["blockedAssets"]:
            lines.append(
                "- `%s`：%s（%s）"
                % (item["assetId"], item["error"]["message"], item["error"]["code"])
            )
        lines.append("")
    if result["missingAccounts"]:
        lines.append("## 待补科目")
        lines.append("")
        for item in result["missingAccounts"]:
            lines.append("- `%s`：缺少 %s" % (item["assetId"], "、".join(item["missing"])))
        lines.append("")
    comparison = result["externalComparison"]
    if comparison["provided"]:
        lines.append("## 外部折旧复核")
        lines.append("")
        lines.append("| 资产编码 | 外部本月折旧 | 计算本月折旧 | 差异 |")
        lines.append("|---|---|---|---|")
        for item in comparison["items"]:
            lines.append(
                "| %s | %s | %s | %s |"
                % (
                    item["assetId"],
                    item["externalCurrentDepreciation"],
                    item["computedPeriodDepreciation"],
                    item["difference"],
                )
            )
        lines.append(
            "| 合计 | %s | %s | %s |"
            % (
                comparison["totalExternal"],
                comparison["totalComputed"],
                comparison["difference"],
            )
        )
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
                "费用科目与累计折旧科目相同，形成借贷冲突，未生成建议凭证；"
                "修正科目映射后重算即可输出。"
            )
        else:
            lines.append(
                "科目不完整，未生成建议凭证；补齐费用科目与累计折旧科目后重算即可输出。"
            )
        lines.append("")
    elif result["voucherStatus"] == "no_depreciation":
        lines.append("本月无应计提折旧，未生成建议凭证。")
        lines.append("")
    else:
        lines.append("存在阻断资产，按规则不生成批次建议凭证。")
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
            "assetId",
            "assetName",
            "effectivePeriod",
            "baselinePeriod",
            "baselineSource",
            "openingBasis",
            "inServicePeriod",
            "disposalPeriod",
            "usefulLifeMonths",
            "originalCost",
            "residualValue",
            "openingMonthsDepreciated",
            "openingCumulative",
            "monthlyDepreciation",
            "periodDepreciation",
            "closingMonthsDepreciated",
            "closingCumulative",
            "netBookValue",
            "remainingMonths",
            "isFinalMonth",
            "expenseAccountCode",
            "accumulatedDepreciationCode",
            "externalCurrentDepreciation",
            "differenceToExternal",
        )
    )
    for item in result["details"]:
        writer.writerow(
            (
                item["assetId"],
                item["assetName"] or "",
                item["effectivePeriod"],
                item["baselinePeriod"],
                item["baselineSource"],
                item["openingBasis"],
                item["inServicePeriod"],
                item["disposalPeriod"] or "",
                item["usefulLifeMonths"],
                item["originalCost"],
                item["residualValue"],
                item["openingMonthsDepreciated"],
                item["openingCumulative"],
                item["monthlyDepreciation"],
                item["periodDepreciation"],
                item["closingMonthsDepreciated"],
                item["closingCumulative"],
                item["netBookValue"],
                item["remainingMonths"],
                "true" if item["isFinalMonth"] else "false",
                item["expenseAccountCode"] or "",
                item["accumulatedDepreciationCode"] or "",
                item["externalCurrentDepreciation"] or "",
                item["differenceToExternal"] or "",
            )
        )
    return buffer.getvalue()


def _write_json(path, obj):
    _atomic_write(path, canonical_bytes(obj) + b"\n")


def write_outputs(out_dir, result):
    os.makedirs(out_dir, exist_ok=True)
    _write_json(os.path.join(out_dir, "depreciation-batch-result.json"), result)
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
# Command entry points (called from enterprise_month_end.py)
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
    action = args.action
    if action not in ACTIONS:
        fail(E.E_INPUT_REQUIRED, "/action", "unsupported basis action")
    if not args.state:
        fail(E.E_INPUT_REQUIRED, "/state", "an explicit state root is required")
    if action == "show":
        company, ledger, currency = _resolve_identity(args)
    else:
        document = parse_batch_document(_load_batch_input(args.input), action)
        company, ledger, currency = _resolve_identity(args, document)
        if currency is None:
            currency = document["currency"]
    store = StateStore(args.state, company, ledger, currency)
    if action == "show":
        summary = store.show()
        print(
            "EFS-02 basis show: company=%s ledger=%s assets=%d"
            % (summary["companyId"], summary["ledgerId"], summary["assetCount"])
        )
        for item in summary["assets"]:
            print(
                "  %s %s effective=%s baseline=%s months=%d source=%s accounts=%s"
                % (
                    item["assetId"],
                    item["assetName"] or "",
                    item["effectivePeriod"],
                    item["baselinePeriod"],
                    item["baselineMonthsDepreciated"],
                    item["baselineSource"],
                    "complete" if item["accountsComplete"] else "incomplete",
                )
            )
        if args.out:
            _write_json(os.path.join(args.out, "basis-summary.json"), summary)
        return 0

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
            candidate = _mode_add(existing, document)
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
                old_ids = {item["assetId"] for item in existing["assets"]}
                new_ids = {item["assetId"] for item in basis["assets"]}
                fail(
                    E_BATCH_CONFLICT,
                    "/basis",
                    (
                        "a basis already exists for this company and ledger with "
                        "different facts (added=%s changed=%s removed=%s); use "
                        "action=add or action=update"
                        % (
                            sorted(new_ids - old_ids),
                            sorted(
                                item["assetId"]
                                for item in existing["assets"]
                                if item["assetId"] in new_ids
                                and canonical_bytes(item)
                                != canonical_bytes(
                                    next(
                                        candidate
                                        for candidate in basis["assets"]
                                        if candidate["assetId"] == item["assetId"]
                                    )
                                )
                            ),
                            sorted(old_ids - new_ids),
                        )
                    ),
                )
        changed = store.write_basis(basis)
    print(
        "EFS-02 basis %s: company=%s ledger=%s assets=%d %s"
        % (
            action,
            basis["companyId"],
            basis["ledgerId"],
            len(basis["assets"]),
            "written" if changed else "unchanged (idempotent)",
        )
    )
    if args.out:
        _write_json(
            os.path.join(args.out, "basis-update-result.json"),
            {
                "schemaVersion": VERSION_SUMMARY,
                "action": action,
                "companyId": basis["companyId"],
                "ledgerId": basis["ledgerId"],
                "assetCount": len(basis["assets"]),
                "changed": changed,
            },
        )
    return 0


def run_depreciate(args):
    period = _period(args.period, "/periodId")
    document = parse_batch_document(
        _load_batch_input(args.input), "init"
    ) if args.input else None
    if document is not None:
        company, ledger, currency = _resolve_identity(args, document)
        if currency is None:
            currency = document["currency"]
    else:
        company, ledger, currency = _resolve_identity(args)

    if args.save_basis and not args.state:
        fail(E.E_INPUT_REQUIRED, "/state", "--save-basis requires an explicit state root")

    if args.state:
        store = StateStore(args.state, company, ledger, currency)
        with store.lock():
            existing = store.read_basis()
            if document is not None:
                candidate = validate_basis(_build_basis(document))
                if existing is None:
                    if not args.save_basis:
                        fail(
                            E_BATCH_BASIS_MISSING,
                            "/basis",
                            "no saved basis exists; add --save-basis to remember this input",
                        )
                    store.write_basis(candidate)
                    existing = candidate
                elif canonical_bytes(existing) != canonical_bytes(candidate):
                    fail(
                        E_BATCH_CONFLICT,
                        "/basis",
                        (
                            "the input differs from the saved basis; record changes with "
                            "basis action=add or action=update"
                        ),
                    )
            if existing is None:
                fail(
                    E_BATCH_BASIS_MISSING,
                    "/basis",
                    "no saved basis exists for this company and ledger",
                )
            if document is not None and document["external"]:
                external = document["external"]
            else:
                external = None
            result = compute_batch(existing, period, external)
            store.write_run(result)
    else:
        basis = _build_basis(document)
        result = compute_batch(basis, period, document["external"])

    write_outputs(args.out, result)
    print(
        "EFS-02 depreciate: period=%s status=%s voucher=%s assets=%d total=%s"
        % (
            period,
            result["status"],
            result["voucherStatus"],
            result["totals"]["assetCount"],
            result["totals"]["totalPeriodDepreciation"],
        )
    )
    if result["blockedAssets"]:
        print("blocked=%s" % ",".join(item["assetId"] for item in result["blockedAssets"]))
    print("outputs are candidate/not-posted; review %s/summary.md" % args.out)
    return 0

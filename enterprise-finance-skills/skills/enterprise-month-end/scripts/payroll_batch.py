#!/usr/bin/env python3
"""EFS-R06 lightweight payroll batch accrual and reusable business memory.

This module is the only writer of the payroll business memory (``basis.json``
and ``periods/<periodId>.json``) and the batch calculation orchestrator.  It
never re-implements payroll arithmetic: every component is quantized by
``payroll_engine.compute_payroll_components``, the single pure routine the
month-end shell also uses, so the two entries cannot drift.

Design boundaries:

* The reusable policy, the account mapping and the department/expense
  attribution are versioned per ``effectivePeriod``.  A target period only
  uses the latest revision whose ``effectivePeriod`` is not later than the
  target, so recording a change never silently rewrites an earlier month.
* Wage amounts are *period facts*, not reusable policy.  A month without its
  own wage rows is refused unless the caller explicitly declares "this month
  continues last month's confirmed standard with no change"; only then are the
  previous period's recorded rows reused, and the declaration plus the source
  period and digest are written into the result and the period record.
* Business data lives outside the installation directory and the state root is
  realpath-normalised, so upgrades and path aliases cannot split or overwrite
  the memory.
* Outputs are deterministic: no timestamps, no random ids.  A repeated call for
  the same period and facts produces byte-identical documents.
"""

import base64
import contextlib
import csv
import decimal
import hashlib
import io
import errno
import os
import stat
import sys
import time
import uuid

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_HERE)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import payroll_engine as engine  # noqa: E402
from efs_core import errors as E  # noqa: E402
from efs_core import ids  # noqa: E402
from efs_core.amounts import (  # noqa: E402
    format_amount,
    parse_amount_text,
    quantize_amount,
    sum_decimals,
)
from efs_core.canonical import canonical_bytes, sha256_hex  # noqa: E402
from efs_core.errors import EfsError, fail  # noqa: E402
from efs_core.fields import (  # noqa: E402
    check_fields,
    require_array,
    require_bool,
    require_enum,
    require_int,
    require_object,
    require_text,
)
from efs_core.identity import business_id  # noqa: E402
from efs_core.jsonstrict import load_path  # noqa: E402
from efs_core.voucher import (  # noqa: E402
    VERSION_VOUCHER,
    Entry,
    build_candidate_voucher,
)

try:  # POSIX advisory locking; the runtime targets POSIX hosts.
    import fcntl
except ImportError:  # pragma: no cover - exercised only on exotic hosts
    fcntl = None

MODULE = engine.MODULE
MODULE_VERSION = "1.2.0"
VERSION_BATCH = "efs/payroll-batch/v1"
VERSION_BASIS = "efs/payroll-basis/v1"
VERSION_PERIOD = "efs/payroll-period/v1"
VERSION_RESULT = "efs/payroll-batch-result/v1"
VERSION_SUMMARY = "efs/payroll-basis-summary/v1"
# Batch vouchers are a module-specific delivery contract: they carry the
# frozen voucher fields plus the explicit unposted marker.  They are not
# ``efs/voucher/v1`` documents; a separate unmodified v1 export is written for
# consumers that need the public contract.
VERSION_BATCH_VOUCHER = "efs/payroll-batch-voucher/v1"

SOURCE_SYSTEM = "payroll-batch"
SOURCE_ID = "payroll-accrual-month"
STATE_DIRNAME = "payroll-accrual"
BASIS_NAME = "basis.json"
PERIODS_DIRNAME = "periods"
LOCK_NAME = ".basis.lock"

ACTIONS = ("init", "update", "show")
ROUNDING_MODES = ("HALF_UP", "HALF_EVEN")
PERIOD_STATUSES = ("open", "closed")

DEFAULT_REUSE_DECLARATION = "本月沿用上月标准且无变化"

COMPONENTS = ("gross", "employer-si", "employer-hf", "personal-si", "personal-hf")
COMPONENT_ORDER = {name: index for index, name in enumerate(COMPONENTS)}
COMPONENT_FIELDS = engine.COMPONENT_FIELDS
COMPONENT_SLOTS = {
    "gross": "wages",
    "employer-si": "employer",
    "employer-hf": "employer",
    "personal-si": None,
    "personal-hf": None,
}
APPLICABILITY_COMPONENTS = (
    (
        "housingFund",
        "housingFundApplicable",
        (
            ("employer-hf", "employerHousingFund"),
            ("personal-hf", "personalHousingFund"),
        ),
    ),
    (
        "socialInsurance",
        "socialInsuranceApplicable",
        (
            ("employer-si", "employerSocialInsurance"),
            ("personal-si", "personalSocialInsurance"),
        ),
    ),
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
    "accountMapping",
    "housingFundApplicable",
    "socialInsuranceApplicable",
    "attributions",
    "allocations",
    "periodStatus",
    "reusePreviousStandard",
)
POLICY_FIELDS = ("scale", "rounding")
MAPPING_FIELDS = (
    "wagePayableCode",
    "socialInsurancePayableCode",
    "housingFundPayableCode",
)
ATTRIBUTION_FIELDS = (
    "departmentId",
    "departmentName",
    "expenseNature",
    "expenseAccountCode",
    "effectivePeriod",
)
ALLOCATION_FIELDS = (
    "departmentId",
    "departmentName",
    "expenseNature",
    "expenseAccountCode",
    "grossWages",
    "employerSocialInsurance",
    "employerHousingFund",
    "personalSocialInsurance",
    "personalHousingFund",
)
REUSE_FIELDS = ("declaration", "previousPeriodId", "confirmedBy")

BASIS_FIELDS = (
    "schemaVersion",
    "moduleVersion",
    "companyId",
    "ledgerId",
    "currency",
    "policyRevisions",
    "accountMappingRevisions",
    "attributionRevisions",
)

E_BATCH_INPUT = "PAYROLL_BATCH_INPUT_INVALID"
E_BATCH_CONFLICT = "PAYROLL_BATCH_CONFLICT"
E_BATCH_DUPLICATE = "EFS_STRUCT_DUPLICATE"
E_BATCH_IDENTITY = "PAYROLL_BATCH_IDENTITY_MISMATCH"
E_BATCH_LAYOUT = "PAYROLL_BATCH_STATE_LAYOUT"
E_BATCH_STATE = "PAYROLL_BATCH_STATE_INVALID"
E_STATE_IO = "PAYROLL_BATCH_STATE_IO"
E_BATCH_LOCK = "PAYROLL_BATCH_LOCK_TIMEOUT"
E_BATCH_BASIS_MISSING = "PAYROLL_BATCH_BASIS_MISSING"
E_POLICY_REQUIRED = "PAYROLL_BATCH_POLICY_REQUIRED"
E_MAPPING_REQUIRED = "PAYROLL_BATCH_MAPPING_REQUIRED"
E_PERIOD_DATA_MISSING = "PAYROLL_PERIOD_DATA_MISSING"
E_REUSE_SOURCE = "PAYROLL_REUSE_SOURCE_MISSING"
E_BASIS_CONFLICT = "PAYROLL_BASIS_CONFLICT"
E_EFFECTIVE_NOT_APPLICABLE = "PAYROLL_BATCH_EFFECTIVE_NOT_APPLICABLE"
E_EFFECTIVE_REQUIRED = "PAYROLL_BATCH_EFFECTIVE_PERIOD_REQUIRED"
E_REUSE_APPLICABILITY_OVERRIDE = "PAYROLL_REUSE_APPLICABILITY_OVERRIDE"
E_ACCOUNT_UNMAPPED = "PAYROLL_ACCOUNT_UNMAPPED"
E_ACCOUNT_CONFLICT = "PAYROLL_ACCOUNT_CONFLICT"
E_ROW_EMPTY = engine.E_ROW_EMPTY
E_PERSONAL_EXCEEDS_GROSS = engine.E_PERSONAL_EXCEEDS_GROSS
E_ZERO_ACCRUAL = engine.E_ZERO_ACCRUAL
E_PERIOD_CLOSED = E.E_PERIOD_CLOSED

_ZERO = decimal.Decimal(0)


# ---------------------------------------------------------------------------
# Small parsing helpers
# ---------------------------------------------------------------------------


def _period(value, path="/periodId"):
    if type(value) is not str:
        fail(E.E_VALUE_PERIOD, path, "expected a YYYY-MM accounting period")
    ids.parse_period(value, path)
    return value


def _previous_period(value):
    """Return the calendar month immediately before ``YYYY-MM``."""
    year, month = ids.parse_period(value, "/periodId")
    if month == 1:
        if year <= 1:
            fail(E.E_VALUE_PERIOD, "/periodId", "period has no earlier month")
        return "%04d-12" % (year - 1)
    return "%04d-%02d" % (year, month - 1)


def _money(value, scale):
    return format_amount(quantize_amount(value, scale, "HALF_UP"), scale)


def _issue(code, severity, path, message):
    return {"code": code, "severity": severity, "path": path, "message": message}


def _parse_policy(obj, path="/policy"):
    require_object(obj, path)
    check_fields(obj, POLICY_FIELDS, path)
    return {
        "scale": require_int(obj["scale"], path + "/scale", minimum=0, maximum=64),
        "rounding": require_enum(obj["rounding"], ROUNDING_MODES, path + "/rounding"),
    }


def _parse_mapping(obj, path="/accountMapping"):
    require_object(obj, path)
    check_fields(obj, (), path, allowed=MAPPING_FIELDS)
    mapping = {}
    for field in MAPPING_FIELDS:
        if field in obj:
            mapping[field] = ids.require_id(obj[field], path + "/" + field)
    return mapping


def _parse_accounts(obj, path="/accounts"):
    accounts = {}
    for index, raw in enumerate(require_array(obj, path)):
        item_path = "%s/%d" % (path, index)
        require_object(raw, item_path)
        check_fields(
            raw,
            ("code",),
            item_path,
            allowed=("code", "name", "enabled", "postable"),
        )
        code = ids.require_id(raw["code"], item_path + "/code")
        if code in accounts:
            fail(E.E_STRUCT_DUPLICATE, item_path + "/code", "duplicate account code")
        entry = {"enabled": True, "postable": True}
        if "name" in raw:
            entry["name"] = require_text(raw["name"], item_path + "/name")
        if "enabled" in raw:
            entry["enabled"] = require_bool(raw["enabled"], item_path + "/enabled")
        if "postable" in raw:
            entry["postable"] = require_bool(
                raw["postable"], item_path + "/postable"
            )
        accounts[code] = entry
    return accounts


def _parse_attribution(obj, path, default_effective):
    require_object(obj, path)
    check_fields(
        obj,
        ("departmentId", "expenseNature", "expenseAccountCode"),
        path,
        allowed=ATTRIBUTION_FIELDS,
    )
    effective = default_effective
    if "effectivePeriod" in obj:
        effective = _period(obj["effectivePeriod"], path + "/effectivePeriod")
    elif effective is None:
        fail(
            E.E_INPUT_REQUIRED,
            path + "/effectivePeriod",
            "an attribution change needs an explicit effectivePeriod",
        )
    item = {
        "departmentId": ids.require_id(obj["departmentId"], path + "/departmentId"),
        "expenseNature": ids.require_id(
            obj["expenseNature"], path + "/expenseNature"
        ),
        "expenseAccountCode": ids.require_id(
            obj["expenseAccountCode"], path + "/expenseAccountCode"
        ),
        "effectivePeriod": effective,
    }
    if "departmentName" in obj:
        item["departmentName"] = require_text(
            obj["departmentName"], path + "/departmentName"
        )
    return item


def _parse_allocation(obj, path, applicability):
    housing = applicability["housingFund"]
    social = applicability["socialInsurance"]
    required = ["departmentId", "expenseNature", "grossWages"]
    if social:
        required.extend(
            ("employerSocialInsurance", "personalSocialInsurance")
        )
    if housing:
        required.extend(("employerHousingFund", "personalHousingFund"))
    require_object(obj, path)
    check_fields(obj, tuple(required), path, allowed=ALLOCATION_FIELDS)
    parse_amount_text(obj["grossWages"], path + "/grossWages")
    amounts = {"gross": obj["grossWages"]}
    if "departmentName" in obj:
        require_text(obj["departmentName"], path + "/departmentName")
    for component in ("employer-si", "employer-hf", "personal-si", "personal-hf"):
        field = COMPONENT_FIELDS[component]
        applicable = housing if component.endswith("-hf") else social
        if field in obj:
            value = parse_amount_text(obj[field], path + "/" + field)
            if not applicable:
                if value != 0:
                    fail(
                        E_BATCH_CONFLICT,
                        path + "/" + field,
                        (
                            "the contribution is declared not applicable but a "
                            "non-zero amount was supplied"
                        ),
                    )
                continue
            amounts[component] = obj[field]
    allocation = {
        "departmentId": ids.require_id(obj["departmentId"], path + "/departmentId"),
        "expenseNature": ids.require_id(
            obj["expenseNature"], path + "/expenseNature"
        ),
        "amounts": amounts,
    }
    if "departmentName" in obj:
        allocation["departmentName"] = obj["departmentName"]
    if "expenseAccountCode" in obj:
        allocation["expenseAccountCode"] = ids.require_id(
            obj["expenseAccountCode"], path + "/expenseAccountCode"
        )
    return allocation


def _parse_reuse(obj, path):
    require_object(obj, path)
    check_fields(obj, ("declaration",), path, allowed=REUSE_FIELDS)
    declaration = require_text(obj["declaration"], path + "/declaration")
    reuse = {"declaration": declaration}
    if "previousPeriodId" in obj:
        reuse["previousPeriodId"] = _period(
            obj["previousPeriodId"], path + "/previousPeriodId"
        )
    if "confirmedBy" in obj:
        reuse["confirmedBy"] = require_text(
            obj["confirmedBy"], path + "/confirmedBy"
        )
    return reuse


def parse_document(obj, require_allocations, default_period=None):
    """Parse one ``efs/payroll-batch/v1`` document.

    ``require_allocations`` is true for ``accrue`` and false for the ``basis``
    actions, which only persist reusable policy, mapping and attribution.
    """
    require_object(obj, "/")
    check_fields(
        obj,
        ("companyId", "ledgerId", "currency"),
        "/",
        allowed=DOCUMENT_FIELDS,
    )
    if "schemaVersion" in obj and obj["schemaVersion"] != VERSION_BATCH:
        fail(
            E.E_VERSION_UNSUPPORTED,
            "/schemaVersion",
            "unsupported payroll batch schemaVersion",
        )
    period_id = None
    if "periodId" in obj:
        period_id = _period(obj["periodId"], "/periodId")
    if period_id is None and default_period is not None:
        period_id = _period(default_period, "/periodId")
    effective_period = None
    if "effectivePeriod" in obj:
        effective_period = _period(obj["effectivePeriod"], "/effectivePeriod")
    if require_allocations and period_id is None:
        fail(
            E.E_STRUCT_MISSING_FIELD,
            "/periodId",
            "an accrual document needs its accounting period",
        )
    housing = True
    if "housingFundApplicable" in obj:
        housing = require_bool(obj["housingFundApplicable"], "/housingFundApplicable")
    social = True
    if "socialInsuranceApplicable" in obj:
        social = require_bool(
            obj["socialInsuranceApplicable"], "/socialInsuranceApplicable"
        )
    applicability = {"housingFund": housing, "socialInsurance": social}
    declared_applicability = {
        "housingFund": "housingFundApplicable" in obj,
        "socialInsurance": "socialInsuranceApplicable" in obj,
    }
    policy = None
    if "policy" in obj:
        policy = _parse_policy(obj["policy"])
    mapping = None
    if "accountMapping" in obj:
        mapping = _parse_mapping(obj["accountMapping"])
    accounts = None
    if "accounts" in obj:
        accounts = _parse_accounts(obj["accounts"])
    default_effective = effective_period or period_id
    attributions = []
    if "attributions" in obj:
        for index, raw in enumerate(require_array(obj["attributions"], "/attributions")):
            attributions.append(
                _parse_attribution(
                    raw,
                    "/attributions/%d" % index,
                    effective_period or period_id,
                )
            )
    allocations = []
    if "allocations" in obj:
        seen = set()
        for index, raw in enumerate(require_array(obj["allocations"], "/allocations")):
            item_path = "/allocations/%d" % index
            allocation = _parse_allocation(raw, item_path, applicability)
            # Keep the original input row position for diagnostics; the rows
            # are sorted afterwards so a duplicate key is order independent.
            allocation["sourceIndex"] = index
            key = (allocation["departmentId"], allocation["expenseNature"])
            if key in seen:
                fail(
                    E.E_STRUCT_DUPLICATE,
                    item_path + "/departmentId",
                    "duplicate department and expense nature allocation",
                )
            seen.add(key)
            allocations.append(allocation)
        allocations.sort(
            key=lambda item: (item["departmentId"], item["expenseNature"])
        )
    elif require_allocations:
        fail(
            E.E_STRUCT_MISSING_FIELD,
            "/allocations",
            "an accrual document needs this period's payroll rows",
        )
    period_status = "open"
    if "periodStatus" in obj:
        period_status = require_enum(
            obj["periodStatus"], PERIOD_STATUSES, "/periodStatus"
        )
    reuse = None
    if "reusePreviousStandard" in obj:
        reuse = _parse_reuse(obj["reusePreviousStandard"], "/reusePreviousStandard")
        if allocations:
            fail(
                E_BATCH_CONFLICT,
                "/reusePreviousStandard",
                "a reuse declaration must not be combined with current wage rows",
            )
    return {
        "companyId": ids.require_id(obj["companyId"], "/companyId"),
        "ledgerId": ids.require_id(obj["ledgerId"], "/ledgerId"),
        "currency": ids.require_currency(obj["currency"], "/currency"),
        "periodId": period_id,
        "effectivePeriod": default_effective,
        "declaredEffective": "effectivePeriod" in obj,
        "policy": policy,
        "accountMapping": mapping,
        "accounts": accounts,
        "applicability": applicability,
        "declaredApplicability": declared_applicability,
        "attributions": attributions,
        "allocations": allocations,
        "periodStatus": period_status,
        "reuse": reuse,
    }


# ---------------------------------------------------------------------------
# Reusable business memory
# ---------------------------------------------------------------------------


def _sort_revisions(revisions):
    revisions.sort(
        key=lambda item: (
            item["effectivePeriod"],
            item.get("departmentId", ""),
            item.get("expenseNature", ""),
        )
    )
    return revisions


def _validate_basis(obj, path="/basis"):
    require_object(obj, path)
    check_fields(obj, BASIS_FIELDS, path)
    if obj["schemaVersion"] != VERSION_BASIS:
        fail(E.E_VERSION_UNSUPPORTED, path + "/schemaVersion", "unsupported basis schemaVersion")
    basis = {
        "schemaVersion": VERSION_BASIS,
        "moduleVersion": ids.require_module_version(
            obj["moduleVersion"], path + "/moduleVersion"
        ),
        "companyId": ids.require_id(obj["companyId"], path + "/companyId"),
        "ledgerId": ids.require_id(obj["ledgerId"], path + "/ledgerId"),
        "currency": ids.require_currency(obj["currency"], path + "/currency"),
        "policyRevisions": [],
        "accountMappingRevisions": [],
        "attributionRevisions": [],
    }
    seen = set()
    for index, raw in enumerate(
        require_array(obj["policyRevisions"], path + "/policyRevisions")
    ):
        item_path = "%s/policyRevisions/%d" % (path, index)
        require_object(raw, item_path)
        check_fields(
            raw,
            ("effectivePeriod", "scale", "rounding"),
            item_path,
            allowed=("effectivePeriod", "scale", "rounding"),
        )
        revision = _parse_policy(
            {field: raw[field] for field in POLICY_FIELDS}, item_path
        )
        revision["effectivePeriod"] = _period(
            raw["effectivePeriod"], item_path + "/effectivePeriod"
        )
        if revision["effectivePeriod"] in seen:
            fail(
                E.E_STRUCT_DUPLICATE,
                item_path + "/effectivePeriod",
                "duplicate policy effective period",
            )
        seen.add(revision["effectivePeriod"])
        basis["policyRevisions"].append(revision)
    if not basis["policyRevisions"]:
        fail(
            E.E_STRUCT_ORDER,
            path + "/policyRevisions",
            "a basis needs at least one policy revision",
        )
    seen = set()
    for index, raw in enumerate(
        require_array(obj["accountMappingRevisions"], path + "/accountMappingRevisions")
    ):
        item_path = "%s/accountMappingRevisions/%d" % (path, index)
        require_object(raw, item_path)
        check_fields(
            raw,
            ("effectivePeriod",),
            item_path,
            allowed=("effectivePeriod",) + MAPPING_FIELDS,
        )
        revision = {
            field: ids.require_id(raw[field], item_path + "/" + field)
            for field in MAPPING_FIELDS
            if field in raw
        }
        if "wagePayableCode" not in revision:
            fail(
                E.E_STRUCT_MISSING_FIELD,
                item_path + "/wagePayableCode",
                "an account mapping revision needs the wage payable account",
            )
        revision["effectivePeriod"] = _period(
            raw["effectivePeriod"], item_path + "/effectivePeriod"
        )
        if revision["effectivePeriod"] in seen:
            fail(
                E.E_STRUCT_DUPLICATE,
                item_path + "/effectivePeriod",
                "duplicate account mapping effective period",
            )
        seen.add(revision["effectivePeriod"])
        basis["accountMappingRevisions"].append(revision)
    if not basis["accountMappingRevisions"]:
        fail(
            E.E_STRUCT_ORDER,
            path + "/accountMappingRevisions",
            "a basis needs at least one account mapping revision",
        )
    seen = set()
    for index, raw in enumerate(
        require_array(obj["attributionRevisions"], path + "/attributionRevisions")
    ):
        item_path = "%s/attributionRevisions/%d" % (path, index)
        item = _parse_attribution(raw, item_path, None)
        key = (item["departmentId"], item["expenseNature"], item["effectivePeriod"])
        if key in seen:
            fail(
                E.E_STRUCT_DUPLICATE,
                item_path,
                "duplicate attribution revision",
            )
        seen.add(key)
        basis["attributionRevisions"].append(item)
    _sort_revisions(basis["policyRevisions"])
    _sort_revisions(basis["accountMappingRevisions"])
    _sort_revisions(basis["attributionRevisions"])
    return basis


def _empty_basis(company_id, ledger_id, currency):
    return {
        "schemaVersion": VERSION_BASIS,
        "moduleVersion": MODULE_VERSION,
        "companyId": company_id,
        "ledgerId": ledger_id,
        "currency": currency,
        "policyRevisions": [],
        "accountMappingRevisions": [],
        "attributionRevisions": [],
    }


def _revision_at(revisions, effective_period):
    for revision in revisions:
        if revision["effectivePeriod"] == effective_period:
            return revision
    return None


def _select_revision(revisions, period_id):
    selected = None
    for revision in revisions:
        if revision["effectivePeriod"] <= period_id:
            selected = revision
        else:
            break
    return selected


def _select_attribution(revisions, department_id, expense_nature, period_id):
    selected = None
    for revision in revisions:
        if (
            revision["departmentId"] == department_id
            and revision["expenseNature"] == expense_nature
            and revision["effectivePeriod"] <= period_id
        ):
            if selected is None or revision["effectivePeriod"] >= selected["effectivePeriod"]:
                selected = revision
    return selected


def _merge_basis(existing, document, effective_period):
    """Add the document's reusable facts as effective-period revisions."""
    changed = existing is None
    basis = (
        _empty_basis(
            document["companyId"], document["ledgerId"], document["currency"]
        )
        if existing is None
        else {
            "schemaVersion": existing["schemaVersion"],
            "moduleVersion": existing["moduleVersion"],
            "companyId": existing["companyId"],
            "ledgerId": existing["ledgerId"],
            "currency": existing["currency"],
            "policyRevisions": [dict(item) for item in existing["policyRevisions"]],
            "accountMappingRevisions": [
                dict(item) for item in existing["accountMappingRevisions"]
            ],
            "attributionRevisions": [
                dict(item) for item in existing["attributionRevisions"]
            ],
        }
    )
    if document["policy"] is not None:
        current = _select_revision(basis["policyRevisions"], effective_period)
        existing_rev = _revision_at(basis["policyRevisions"], effective_period)
        if existing_rev is not None:
            for field in POLICY_FIELDS:
                if existing_rev[field] != document["policy"][field]:
                    fail(
                        E_BASIS_CONFLICT,
                        "/policy/" + field,
                        (
                            "a policy revision for this effective period already "
                            "exists with a different value; choose another "
                            "effectivePeriod"
                        ),
                    )
        elif current is not None and all(
            current[field] == document["policy"][field] for field in POLICY_FIELDS
        ):
            pass
        else:
            revision = dict(document["policy"])
            revision["effectivePeriod"] = effective_period
            basis["policyRevisions"].append(revision)
            changed = True
    if document["accountMapping"] is not None:
        existing_rev = _revision_at(
            basis["accountMappingRevisions"], effective_period
        )
        if existing_rev is not None:
            for field, code in document["accountMapping"].items():
                if existing_rev.get(field) != code:
                    fail(
                        E_BASIS_CONFLICT,
                        "/accountMapping/" + field,
                        (
                            "an account mapping revision for this effective period "
                            "already exists with a different value"
                        ),
                    )
        else:
            current = _select_revision(
                basis["accountMappingRevisions"], effective_period
            )
            provided = dict(document["accountMapping"])
            if current is None or any(
                current.get(field) != code for field, code in provided.items()
            ):
                revision = dict(current or {})
                revision.update(provided)
                revision["effectivePeriod"] = effective_period
                basis["accountMappingRevisions"].append(revision)
                changed = True
    for attribution in document["attributions"]:
        if _merge_attribution(basis, attribution):
            changed = True
    for allocation in document["allocations"]:
        account = allocation.get("expenseAccountCode")
        if account is None:
            resolved = _resolve_attribution(
                document,
                basis,
                allocation["departmentId"],
                allocation["expenseNature"],
                effective_period,
            )
            if resolved is None:
                continue
            account = resolved["expenseAccountCode"]
        derived = {
            "departmentId": allocation["departmentId"],
            "expenseNature": allocation["expenseNature"],
            "expenseAccountCode": account,
            "effectivePeriod": effective_period,
        }
        if "departmentName" in allocation:
            derived["departmentName"] = allocation["departmentName"]
        if _merge_attribution(basis, derived):
            changed = True
    _sort_revisions(basis["policyRevisions"])
    _sort_revisions(basis["accountMappingRevisions"])
    _sort_revisions(basis["attributionRevisions"])
    return basis, changed


def _attribution_same(stored, attribution):
    """Whether a stored attribution revision equals the supplied facts.

    ``departmentName`` is a display fact of the versioned attribution, so a
    rename is a real change.  An absent name on the new input means "no name
    fact supplied" and must not erase the stored name.
    """
    if stored["expenseAccountCode"] != attribution["expenseAccountCode"]:
        return False
    if "departmentName" in attribution:
        return stored.get("departmentName") == attribution["departmentName"]
    return True


def _check_unmerged_attributions(document, basis, period_id):
    """Refuse document-level attributions that are not in the saved basis.

    A call without ``--save-basis`` never merges the document's reusable facts,
    so silently ignoring a conflicting explicit attribution would compute with
    an old account and hide the contradiction.  Such a change must be recorded
    with ``--save-basis``/``basis action=update`` and carries an explicit
    effectivePeriod.
    """
    if document is None or basis is None:
        return
    for index, item in enumerate(document["attributions"]):
        if item["effectivePeriod"] > period_id:
            continue
        stored = _select_attribution(
            basis["attributionRevisions"],
            item["departmentId"],
            item["expenseNature"],
            item["effectivePeriod"],
        )
        if stored is None or not _attribution_same(stored, item):
            fail(
                E_BASIS_CONFLICT,
                "/attributions/%d" % index,
                (
                    "an explicit attribution that is not recorded in the saved "
                    "basis cannot be applied without --save-basis or basis "
                    "action=update; it would otherwise be silently ignored"
                ),
            )


def _check_document_attribution_accounts(document):
    """Validate explicitly supplied, already-effective attribution accounts.

    This is independent of whether a current wage row uses the account: a
    document that names an attribution account must have it in its accounts
    list (when that list is supplied), enabled and postable.
    """
    if document is None or document["accounts"] is None:
        return
    accounts = document["accounts"]
    for index, item in enumerate(document["attributions"]):
        # Validate every explicitly supplied attribution that will be saved,
        # including rows whose own effectivePeriod is in the future.
        entry = accounts.get(item["expenseAccountCode"])
        if entry is None or not entry["enabled"] or not entry["postable"]:
            fail(
                E_ACCOUNT_UNMAPPED,
                "/attributions/%d/expenseAccountCode" % index,
                (
                    "the explicitly provided attribution account is missing, "
                    "disabled or not postable in the supplied accounts"
                ),
            )


def _check_document_accounts(document):
    """Validate every account a basis action is about to persist."""
    if document is None or document["accounts"] is None:
        return
    accounts = document["accounts"]
    for field, code in (document["accountMapping"] or {}).items():
        entry = accounts.get(code)
        if entry is None or not entry["enabled"] or not entry["postable"]:
            fail(
                E_ACCOUNT_UNMAPPED,
                "/accountMapping/" + field,
                (
                    "the supplied payable account is missing, disabled or not "
                    "postable in the supplied accounts"
                ),
            )
    for index, allocation in enumerate(document["allocations"]):
        code = allocation.get("expenseAccountCode")
        if code is None:
            continue
        entry = accounts.get(code)
        if entry is None or not entry["enabled"] or not entry["postable"]:
            source_index = allocation.get("sourceIndex", index)
            fail(
                E_ACCOUNT_UNMAPPED,
                "/allocations/%d/expenseAccountCode" % source_index,
                (
                    "the supplied expense account is missing, disabled or not "
                    "postable in the supplied accounts"
                ),
            )
    _check_document_attribution_accounts(document)


def _required_mapping_fields(document):
    applicability = (document or {}).get("applicability") or {}
    fields = ["wagePayableCode"]
    if applicability.get("socialInsurance", True):
        fields.append("socialInsurancePayableCode")
    if applicability.get("housingFund", True):
        fields.append("housingFundPayableCode")
    return fields


def _check_merged_basis_accounts(
    document, basis, effective, include_allocations=True
):
    """Validate accounts inherited into the version a basis action saves."""
    if document is None or document["accounts"] is None:
        return
    accounts = document["accounts"]
    mapping = _mapping_from_basis(basis, effective)
    required = _required_mapping_fields(document)
    for field, code in mapping.items():
        if field not in required:
            continue
        entry = accounts.get(code)
        if entry is None or not entry["enabled"] or not entry["postable"]:
            fail(
                E_ACCOUNT_UNMAPPED,
                "/accountMapping/" + field,
                (
                    "the inherited payable account for the saved version is "
                    "missing, disabled or not postable"
                ),
            )
    if include_allocations:
        allocations, _attributions = _resolve_current_allocations(
            document, basis, effective
        )
        checks = [
            (
                allocation["expenseAccountCode"],
                allocation.get("sourceIndex", 0),
            )
            for allocation in allocations
        ]
    else:
        # Row-level explicit codes are the compute path's job (structured
        # partial_blocked); only inherited/resolved codes are a saved-version
        # concern here.
        checks = []
        for index, allocation in enumerate(document["allocations"]):
            if allocation.get("expenseAccountCode") is not None:
                continue
            attribution = _resolve_attribution(
                document,
                basis,
                allocation["departmentId"],
                allocation["expenseNature"],
                effective,
            )
            source_index = allocation.get("sourceIndex", index)
            if attribution is None:
                fail(
                    E_ACCOUNT_UNMAPPED,
                    "/allocations/%d/expenseAccountCode" % source_index,
                    (
                        "no expense account is supplied or stored for the "
                        "saved version"
                    ),
                )
            checks.append(
                (attribution["expenseAccountCode"], source_index)
            )
    for code, source_index in checks:
        entry = accounts.get(code)
        if entry is None or not entry["enabled"] or not entry["postable"]:
            fail(
                E_ACCOUNT_UNMAPPED,
                "/allocations/%d/expenseAccountCode" % source_index,
                (
                    "the inherited or resolved expense account for the saved "
                    "version is missing, disabled or not postable"
                ),
            )


def _merge_attribution(basis, attribution):
    effective = attribution["effectivePeriod"]
    existing_rev = None
    for item in basis["attributionRevisions"]:
        if (
            item["departmentId"] == attribution["departmentId"]
            and item["expenseNature"] == attribution["expenseNature"]
            and item["effectivePeriod"] == effective
        ):
            existing_rev = item
            break
    if existing_rev is not None:
        if existing_rev["expenseAccountCode"] != attribution["expenseAccountCode"]:
            fail(
                E_BASIS_CONFLICT,
                "/attributions",
                (
                    "an attribution revision for this department, expense "
                    "nature and effective period already exists with a "
                    "different expense account"
                ),
            )
        if (
            "departmentName" in attribution
            and existing_rev.get("departmentName") != attribution["departmentName"]
        ):
            # A correction explicitly effective at this period updates that
            # version only; earlier versions are untouched.
            existing_rev["departmentName"] = attribution["departmentName"]
            return True
        return False
    # An unchanged attribution resend must not grow the revision list.  If the
    # same account *and* the same (supplied) name already apply at this
    # effective period, keep the existing version.  A renamed attribution is a
    # new version effective from this period, never an edit of the old one.
    current = _select_attribution(
        basis["attributionRevisions"],
        attribution["departmentId"],
        attribution["expenseNature"],
        effective,
    )
    if current is not None and _attribution_same(current, attribution):
        return False
    new_revision = dict(attribution)
    if (
        "departmentName" not in new_revision
        and current is not None
        and "departmentName" in current
    ):
        # Changing only the account must not drop the effective display name:
        # the new version inherits it unless the change explicitly supplies one.
        new_revision["departmentName"] = current["departmentName"]
    basis["attributionRevisions"].append(new_revision)
    return True


def _reusable_change(document, basis, period_id):
    """True when the document changes a reusable fact effective at ``period``.

    An unchanged resend (for example the host always includes the same policy
    and mapping) is not a change and does not need an explicit effective
    period.  A real change after the initial import does.
    """
    if basis is None:
        return False
    if document["policy"] is not None:
        selected = _select_revision(basis["policyRevisions"], period_id)
        stored = (
            None
            if selected is None
            else {"scale": selected["scale"], "rounding": selected["rounding"]}
        )
        if stored != document["policy"]:
            return True
    if document["accountMapping"]:
        selected = _select_revision(
            basis["accountMappingRevisions"], period_id
        )
        stored = (
            {}
            if selected is None
            else {field: selected.get(field) for field in MAPPING_FIELDS}
        )
        for field, code in document["accountMapping"].items():
            if stored.get(field) != code:
                return True
    candidates = list(document["attributions"])
    for allocation in document["allocations"]:
        account = allocation.get("expenseAccountCode")
        if account is None:
            resolved = _resolve_attribution_for_change(
                document,
                basis,
                allocation["departmentId"],
                allocation["expenseNature"],
                period_id,
            )
            if resolved is None:
                continue
            account = resolved["expenseAccountCode"]
        candidate = {
            "departmentId": allocation["departmentId"],
            "expenseNature": allocation["expenseNature"],
            "expenseAccountCode": account,
            "effectivePeriod": document["effectivePeriod"] or period_id,
        }
        if "departmentName" in allocation:
            candidate["departmentName"] = allocation["departmentName"]
        candidates.append(candidate)
    for item in candidates:
        if item["effectivePeriod"] > period_id:
            continue
        stored = _select_attribution(
            basis["attributionRevisions"],
            item["departmentId"],
            item["expenseNature"],
            period_id,
        )
        if stored is None or not _attribution_same(stored, item):
            return True
    return False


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
    try:
        return os.path.commonpath([skill, core])
    except ValueError:  # pragma: no cover - different drives on Windows
        return core


def _reject_if_physically_inside_installation(path, label="/state"):
    """Refuse *path* when it physically is the install root or a descendant.

    ``realpath`` alone is not enough on a case-insensitive filesystem: an alias
    such as ``ENTERPRISE-MONTH-END`` keeps its spelling but has the install
    directory's inode.  Walk the path and its ancestors and compare inodes.
    """
    install = os.path.realpath(_installation_root())
    current = os.path.realpath(path)
    while True:
        if os.path.exists(current):
            try:
                if os.path.samefile(current, install):
                    fail(
                        E_BATCH_LAYOUT,
                        label,
                        (
                            "the state root must live outside the skill "
                            "installation directory; business memory inside "
                            "the package would be lost on upgrade"
                        ),
                    )
            except OSError:
                pass
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent


def resolve_state_root(value):
    """Resolve a state root, refusing anything inside the installation tree."""
    if not value:
        fail(E.E_INPUT_REQUIRED, "/state", "an explicit state root is required")
    resolved = os.path.realpath(os.path.abspath(value))
    install = os.path.realpath(_installation_root())
    if resolved == install or resolved.startswith(install + os.sep):
        fail(
            E_BATCH_LAYOUT,
            "/state",
            (
                "the state root must live outside the skill installation directory; "
                "business memory inside the package would be lost on upgrade"
            ),
        )
    _reject_if_physically_inside_installation(resolved)
    return resolved


def _state_component(value):
    """Map an identifier to a case-distinct, reversible state directory name.

    Lower-case identifiers keep the historical ``<id>`` layout (``.`` / ``..``
    and dot-prefixed names are encoded because they are unsafe as directory
    names).  Any other identifier is stored as ``~<lower-case base32(id)>``:
    base32 has no case, so two encoded components cannot fold together on a
    case-insensitive filesystem, and the encoding is reversible.  The ``~``
    prefix cannot occur in a legal id, so an encoded component never collides
    with a legacy lower-case one.
    """
    if value == value.lower() and not value.startswith("."):
        return value
    encoded = base64.b32encode(value.encode("utf-8")).decode("ascii").lower()
    return "~" + encoded.rstrip("=")


def _state_component_value(segment):
    """Reverse :func:`_state_component` (used by discovery/tests)."""
    if not segment.startswith("~"):
        return segment
    payload = segment[1:].upper()
    padding = "=" * (-len(payload) % 8)
    return base64.b32decode(payload + padding).decode("utf-8")


def _atomic_write(path, data, mode=None):
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    temp = os.path.join(
        directory,
        ".%s.tmp.%d.%s"
        % (os.path.basename(path), os.getpid(), uuid.uuid4().hex),
    )
    create_mode = 0o666 if mode is None else mode
    descriptor = -1
    try:
        descriptor = os.open(
            temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, create_mode
        )
        if mode is not None:
            # Tighten/restore the original mode *before* writing any bytes.
            os.fchmod(descriptor, mode)
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except BaseException:
        if descriptor >= 0:
            try:
                os.close(descriptor)
            except OSError:
                pass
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


def _make_backup(path):
    """Hard-link the current file so a failed replace can restore its inode."""
    if not os.path.lexists(path):
        return None
    backup = "%s.bak.%d.%s" % (path, os.getpid(), uuid.uuid4().hex)
    os.link(path, backup)
    return backup


def _discard_backup(backup):
    if backup is None:
        return
    try:
        os.unlink(backup)
    except OSError:  # pragma: no cover - best effort cleanup
        pass


def _restore_backup(path, backup, existed):
    """Restore the original inode/metadata from a hard-link backup."""
    try:
        if backup is not None:
            os.replace(backup, path)
        elif not existed and os.path.lexists(path):
            os.unlink(path)
    except OSError:  # pragma: no cover - best effort restore
        pass


class StateStore(object):
    """One account set's payroll memory under an explicit, isolated root."""

    def __init__(self, root, company_id, ledger_id, currency=None):
        self.root = resolve_state_root(root)
        self.company_id = ids.require_id(company_id, "/companyId")
        self.ledger_id = ids.require_id(ledger_id, "/ledgerId")
        self.currency = (
            None if currency is None else ids.require_currency(currency, "/currency")
        )
        self.company_segment = _state_component(self.company_id)
        self.ledger_segment = _state_component(self.ledger_id)
        self.account_root = os.path.join(
            self.root, self.company_segment, self.ledger_segment
        )
        self.directory = os.path.join(
            self.account_root,
            STATE_DIRNAME,
        )
        self.basis_path = os.path.join(self.directory, BASIS_NAME)
        self.periods_dir = os.path.join(self.directory, PERIODS_DIRNAME)
        self.lock_path = os.path.join(self.directory, LOCK_NAME)
        self._guard_layout()

    def _guard_path(self, path, boundary):
        """Refuse a state path that is a symlink or escapes its account set."""
        absolute = os.path.abspath(path)
        resolved = os.path.realpath(absolute)
        _reject_if_physically_inside_installation(resolved)
        boundary_path = os.path.realpath(boundary)
        try:
            inside = os.path.commonpath([resolved, boundary_path]) == boundary_path
        except ValueError:  # pragma: no cover - different drives
            inside = False
        if not inside:
            fail(
                E_BATCH_LAYOUT,
                "/state",
                "a state path escapes this account set's directory",
            )
        if os.path.islink(absolute) or resolved != absolute:
            fail(
                E_BATCH_LAYOUT,
                "/state",
                "a state path is a symbolic link; refusing to follow it",
            )

    def _guard_layout(self):
        """Validate every derived path (module dir, basis, periods, lock)."""
        self._guard_path(self.account_root, self.root)
        for path in (
            self.directory,
            self.basis_path,
            self.periods_dir,
            self.lock_path,
        ):
            self._guard_path(path, self.account_root)

    def _guard_period_path(self, period_id):
        path = os.path.join(self.periods_dir, period_id + ".json")
        self._guard_path(path, self.account_root)
        return path

    def _assert_regular_period_target(self, path, period_id):
        """A period target must be absent or a regular file."""
        if not os.path.lexists(path):
            return
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode):
            fail(
                E_BATCH_LAYOUT,
                "/periods/" + period_id,
                "the period target is not a regular file",
            )

    @contextlib.contextmanager
    def lock(self, timeout=30.0):
        self._guard_layout()
        os.makedirs(self.directory, exist_ok=True)
        self._guard_layout()
        self._guard_path(self.lock_path, self.account_root)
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
        self._guard_layout()
        if not os.path.isfile(self.basis_path):
            return None
        basis = _validate_basis(load_path(self.basis_path))
        if basis["companyId"] != self.company_id or basis["ledgerId"] != self.ledger_id:
            fail(
                E_BATCH_IDENTITY,
                "/basis",
                "the stored basis belongs to another company or ledger",
            )
        if self.currency is None:
            # A CLI reuse without --currency resolves the effective currency
            # from the saved basis; period writes/comparisons must use it.
            self.currency = basis["currency"]
        elif basis["currency"] != self.currency:
            fail(E_BATCH_IDENTITY, "/basis/currency", "the stored currency differs")
        return basis

    def write_basis(self, basis):
        self._guard_layout()
        data = canonical_bytes(basis) + b"\n"
        if os.path.isfile(self.basis_path):
            with open(self.basis_path, "rb") as handle:
                if handle.read() == data:
                    return False
            if not os.access(self.basis_path, os.W_OK):
                raise PermissionError(
                    errno.EACCES, "the saved basis is not writable", self.basis_path
                )
        mode = (
            stat.S_IMODE(os.stat(self.basis_path).st_mode)
            if os.path.isfile(self.basis_path)
            else None
        )
        _atomic_write(self.basis_path, data, mode)
        return True

    def period_path(self, period_id):
        return self._guard_period_path(period_id)

    def _check_period_record(self, record, period_id):
        if (
            record.get("companyId") != self.company_id
            or record.get("ledgerId") != self.ledger_id
        ):
            fail(
                E_BATCH_IDENTITY,
                "/periods/" + period_id,
                "the stored period belongs to another company or ledger",
            )
        if record.get("periodId") != period_id:
            fail(
                E_BATCH_IDENTITY,
                "/periods/" + period_id,
                "the stored period's periodId does not match its file name",
            )
        if self.currency is not None and record.get("currency") != self.currency:
            fail(
                E_BATCH_IDENTITY,
                "/periods/" + period_id,
                "the stored period currency differs from the account set",
            )

    def validate_period_write(self, period_id):
        """Validate the target path and any existing record before writing."""
        self._guard_layout()
        path = self._guard_period_path(period_id)
        self._assert_regular_period_target(path, period_id)
        if os.path.isfile(path):
            record = load_path(path)
            require_object(record, "/periods/" + period_id)
            self._check_period_record(record, period_id)
        return path

    def write_period(self, record):
        self._guard_layout()
        data = canonical_bytes(record) + b"\n"
        path = self._guard_period_path(record["periodId"])
        self._assert_regular_period_target(path, record["periodId"])
        if os.path.isfile(path):
            existing = load_path(path)
            require_object(existing, "/periods/" + record["periodId"])
            self._check_period_record(existing, record["periodId"])
            with open(path, "rb") as handle:
                if handle.read() == data:
                    return False
            if not os.access(path, os.W_OK):
                raise PermissionError(
                    errno.EACCES, "the saved period is not writable", path
                )
        mode = (
            stat.S_IMODE(os.stat(path).st_mode)
            if os.path.isfile(path)
            else None
        )
        _atomic_write(path, data, mode)
        return True

    def read_period(self, period_id):
        self._guard_layout()
        path = self._guard_period_path(period_id)
        self._assert_regular_period_target(path, period_id)
        if not os.path.isfile(path):
            return None
        record = load_path(path)
        require_object(record, "/periods/" + period_id)
        self._check_period_record(record, period_id)
        return record

    def period_ids(self):
        self._guard_layout()
        if not os.path.isdir(self.periods_dir):
            return []
        return sorted(
            name[:-5]
            for name in os.listdir(self.periods_dir)
            if name.endswith(".json") and not name.startswith(".")
        )

    def show(self):
        basis = self.read_basis()
        if basis is None:
            fail(
                E_BATCH_BASIS_MISSING,
                "/basis",
                "no saved basis exists for this company and ledger",
            )
        latest_policy = basis["policyRevisions"][-1]
        latest_mapping = basis["accountMappingRevisions"][-1]
        periods = []
        for period_id in self.period_ids():
            record = self.read_period(period_id)
            periods.append(
                {
                    "periodId": period_id,
                    "status": record.get("status"),
                    "voucherStatus": record.get("voucherStatus"),
                    "posted": bool(record.get("posted")),
                    "dataSource": record.get("dataSource"),
                }
            )
        return {
            "schemaVersion": VERSION_SUMMARY,
            "moduleVersion": basis["moduleVersion"],
            "companyId": basis["companyId"],
            "ledgerId": basis["ledgerId"],
            "currency": basis["currency"],
            "policy": latest_policy,
            "policyRevisions": basis["policyRevisions"],
            "accountMapping": latest_mapping,
            "accountMappingRevisions": basis["accountMappingRevisions"],
            "attributions": basis["attributionRevisions"],
            "periods": periods,
        }


# ---------------------------------------------------------------------------
# Input resolution
# ---------------------------------------------------------------------------


def _guard_discovery_path(path, root):
    """Refuse to read a discovered basis that is a link or escapes the root."""
    absolute = os.path.abspath(path)
    if os.path.islink(absolute):
        fail(
            E_BATCH_LAYOUT,
            "/state",
            "a discovered state path is a symbolic link; refusing to read it",
        )
    resolved = os.path.realpath(absolute)
    if resolved != absolute:
        fail(
            E_BATCH_LAYOUT,
            "/state",
            "a discovered state path resolves through a symbolic link; refusing it",
        )
    root_real = os.path.realpath(root)
    try:
        inside = os.path.commonpath([resolved, root_real]) == root_real
    except ValueError:  # pragma: no cover - different drives
        inside = False
    if not inside:
        fail(
            E_BATCH_LAYOUT,
            "/state",
            "a discovered state path escapes the state root",
        )
    _reject_if_physically_inside_installation(resolved)


def _discover_identity(value):
    """Infer the single saved account set when no document is supplied."""
    root = resolve_state_root(value)

    def subdirectories(path):
        if not os.path.isdir(path):
            return []
        result = []
        for name in sorted(os.listdir(path)):
            if name.startswith("."):
                continue
            full = os.path.join(path, name)
            try:
                info = os.lstat(full)
            except OSError:
                continue
            if stat.S_ISLNK(info.st_mode):
                fail(
                    E_BATCH_LAYOUT,
                    "/state",
                    (
                        "a discovered state directory is a symbolic link; "
                        "refusing to enumerate it"
                    ),
                )
            if stat.S_ISDIR(info.st_mode):
                result.append(name)
        return result

    identities = []
    for company_segment in subdirectories(root):
        company_dir = os.path.join(root, company_segment)
        for ledger_segment in subdirectories(company_dir):
            basis_path = os.path.join(
                company_dir, ledger_segment, STATE_DIRNAME, BASIS_NAME
            )
            if not os.path.lexists(basis_path):
                continue
            _guard_discovery_path(basis_path, root)
            if not os.path.isfile(basis_path):
                continue
            basis = _validate_basis(load_path(basis_path))
            identity = (basis["companyId"], basis["ledgerId"])
            if identity not in identities:
                identities.append(identity)
    if not identities:
        fail(
            E_BATCH_BASIS_MISSING,
            "/basis",
            "no saved account set exists under the state root",
        )
    if len(identities) != 1:
        fail(
            E_BATCH_IDENTITY,
            "/companyId",
            (
                "the saved state does not contain exactly one account set; "
                "pass --company and --ledger explicitly"
            ),
        )
    return identities[0]


def _resolve_identity(args, document=None, state_root=None):
    company = getattr(args, "company", None)
    ledger = getattr(args, "ledger", None)
    currency = getattr(args, "currency", None)
    if document is not None:
        if company is None:
            company = document["companyId"]
        elif company != document["companyId"]:
            fail(E_BATCH_IDENTITY, "/companyId", "the input company differs from --company")
        if ledger is None:
            ledger = document["ledgerId"]
        elif ledger != document["ledgerId"]:
            fail(E_BATCH_IDENTITY, "/ledgerId", "the input ledger differs from --ledger")
        if currency is None:
            currency = document["currency"]
        elif currency != document["currency"]:
            fail(E_BATCH_IDENTITY, "/currency", "the input currency differs from --currency")
    if (
        document is None
        and state_root
        and (company is None or ledger is None)
    ):
        discovered_company, discovered_ledger = _discover_identity(state_root)
        if company is not None and company != discovered_company:
            fail(
                E_BATCH_IDENTITY,
                "/companyId",
                "the supplied company differs from the saved account set",
            )
        if ledger is not None and ledger != discovered_ledger:
            fail(
                E_BATCH_IDENTITY,
                "/ledgerId",
                "the supplied ledger differs from the saved account set",
            )
        company = company or discovered_company
        ledger = ledger or discovered_ledger
    if company is None or ledger is None:
        fail(
            E.E_INPUT_REQUIRED,
            "/identity",
            "--company and --ledger are required without an input document",
        )
    ids.require_id(company, "/companyId")
    ids.require_id(ledger, "/ledgerId")
    if currency is not None:
        ids.require_currency(currency, "/currency")
    return company, ledger, currency


def _resolve_mapping(document, basis):
    selected = None
    if basis is not None:
        selected = _select_revision(basis["accountMappingRevisions"], document["periodId"])
    if selected is None:
        if not document["accountMapping"]:
            fail(
                E_MAPPING_REQUIRED,
                "/accountMapping",
                (
                    "no account mapping is supplied and no saved mapping "
                    "applies to this period"
                ),
            )
        return dict(document["accountMapping"])
    mapping = {
        field: selected[field]
        for field in MAPPING_FIELDS
        if selected.get(field) is not None
    }
    if document["accountMapping"]:
        for field, code in document["accountMapping"].items():
            if field in mapping and mapping[field] != code:
                fail(
                    E_BASIS_CONFLICT,
                    "/accountMapping/" + field,
                    (
                        "the supplied account mapping contradicts the saved "
                        "revision effective for this period; record the change "
                        "with basis action=update"
                    ),
                )
            mapping[field] = code
    return mapping


def _resolve_policy(document, basis):
    selected = None
    if basis is not None:
        selected = _select_revision(basis["policyRevisions"], document["periodId"])
    if selected is not None:
        stored = {"scale": selected["scale"], "rounding": selected["rounding"]}
        if document["policy"] is not None and document["policy"] != stored:
            fail(
                E_BASIS_CONFLICT,
                "/policy",
                (
                    "the supplied policy contradicts the saved revision "
                    "effective for this period; record the change with basis "
                    "action=update"
                ),
            )
        return stored
    if document["policy"] is not None:
        return document["policy"]
    fail(
        E_POLICY_REQUIRED,
        "/policy",
        "no accounting policy is supplied and no saved policy applies to this period",
    )


def _resolve_attribution(document, basis, department_id, expense_nature, period_id):
    """Return the effective attribution for ``period_id``.

    When a saved/merged basis exists it is authoritative: ``_merge_basis`` has
    already folded the document's explicit attributions into it (including the
    inherited display name of an account-only change).  Re-mixing the raw
    document entries would let an unnamed same-period entry shadow the merged
    version during the first call.  Only a stateless call (no basis) falls back
    to the document entries.
    """
    if basis is not None:
        return _select_attribution(
            basis["attributionRevisions"],
            department_id,
            expense_nature,
            period_id,
        )
    if document is not None:
        return _select_attribution(
            document["attributions"],
            department_id,
            expense_nature,
            period_id,
        )
    return None


def _resolve_attribution_for_change(
    document, basis, department_id, expense_nature, period_id
):
    """Effective attribution as seen before the document is merged."""
    candidates = []
    if basis is not None:
        candidates.extend(basis["attributionRevisions"])
    if document is not None:
        candidates.extend(document["attributions"])
    return _select_attribution(candidates, department_id, expense_nature, period_id)


def _resolve_current_allocations(document, basis, period_id=None):
    effective_period = (
        document["periodId"] if period_id is None else period_id
    )
    resolved = []
    used_attributions = []
    for index, allocation in enumerate(document["allocations"]):
        source_index = allocation.get("sourceIndex", index)
        row_path = "/allocations/%d" % source_index
        account = allocation.get("expenseAccountCode")
        attribution = _resolve_attribution(
            document,
            basis,
            allocation["departmentId"],
            allocation["expenseNature"],
            effective_period,
        )
        if account is None:
            if attribution is None:
                fail(
                    E_ACCOUNT_UNMAPPED,
                    row_path + "/expenseAccountCode",
                    (
                        "no expense account is supplied or stored for this "
                        "department and expense nature"
                    ),
                )
            account = attribution["expenseAccountCode"]
        elif (
            attribution is not None
            and attribution["expenseAccountCode"] != account
        ):
            fail(
                E_BASIS_CONFLICT,
                row_path + "/expenseAccountCode",
                (
                    "the supplied expense account contradicts the saved "
                    "attribution effective for this period; record the change "
                    "with basis action=update"
                ),
            )
        item = {
            "departmentId": allocation["departmentId"],
            "expenseNature": allocation["expenseNature"],
            "expenseAccountCode": account,
            "amounts": dict(allocation["amounts"]),
            "sourceIndex": source_index,
        }
        if attribution is not None:
            # The effective attribution version is authoritative, including
            # the case where that version deliberately has no name: do not
            # borrow a row/earlier-period name for this month.
            if "departmentName" in attribution:
                item["departmentName"] = attribution["departmentName"]
        elif "departmentName" in allocation:
            item["departmentName"] = allocation["departmentName"]
        used_attributions.append(
            {
                "departmentId": allocation["departmentId"],
                "expenseNature": allocation["expenseNature"],
                "expenseAccountCode": account,
            }
        )
        resolved.append(item)
    return resolved, used_attributions


def _previous_record(store, period_id, reuse):
    explicit = reuse.get("previousPeriodId")
    if explicit is not None:
        if explicit >= period_id:
            fail(
                E_REUSE_SOURCE,
                "/reusePreviousStandard/previousPeriodId",
                "the reuse source must be an earlier period",
            )
        record = store.read_period(explicit)
        if record is None:
            fail(
                E_REUSE_SOURCE,
                "/reusePreviousStandard/previousPeriodId",
                "the declared previous period has no recorded payroll facts",
            )
        return explicit, record
    # "上月" is the calendar month immediately before the target.  Do not fall
    # back to an earlier month: the declaration "no change since last month"
    # only authorises the immediately preceding period.  A gap requires either
    # that period's own data or an explicit previousPeriodId in the declaration.
    expected = _previous_period(period_id)
    record = store.read_period(expected)
    if record is None:
        fail(
            E_REUSE_SOURCE,
            "/periodId",
            (
                "the immediately preceding period %s has no recorded payroll "
                "facts; provide that period's data or set previousPeriodId "
                "explicitly in the reuse declaration"
            )
            % expected,
        )
    return expected, record


def _validate_reused_source_row(previous_id, index, item, applicability):
    """A reused source row must still carry every applicable wage amount."""
    item_path = "/periods/%s/appliedAllocations/%d" % (previous_id, index)
    if type(item) is not dict:
        fail(E_BATCH_STATE, item_path, "the reused source row is not an object")
    for field in ("departmentId", "expenseNature", "expenseAccountCode"):
        value = item.get(field)
        if type(value) is not str or not value:
            fail(
                E_BATCH_STATE,
                item_path + "/" + field,
                "the reused source row is missing its identity field",
            )
    amounts = item.get("amounts")
    if type(amounts) is not dict:
        fail(
            E_BATCH_STATE,
            item_path + "/amounts",
            "the reused source row has no amount map",
        )
    required = ["gross"]
    if applicability["socialInsurance"]:
        required.extend(("employer-si", "personal-si"))
    if applicability["housingFund"]:
        required.extend(("employer-hf", "personal-hf"))
    for component in required:
        if component not in amounts:
            fail(
                E_BATCH_STATE,
                item_path + "/amounts/" + component,
                "the reused source row is missing a required amount",
            )

    def absent_or_zero(component):
        if component not in amounts:
            return
        value = parse_amount_text(
            amounts[component], item_path + "/amounts/" + component
        )
        if value != 0:
            fail(
                E_BATCH_STATE,
                item_path + "/amounts/" + component,
                (
                    "a component marked not applicable carries a non-zero "
                    "amount"
                ),
            )

    if not applicability["socialInsurance"]:
        absent_or_zero("employer-si")
        absent_or_zero("personal-si")
    if not applicability["housingFund"]:
        absent_or_zero("employer-hf")
        absent_or_zero("personal-hf")
    for component, text in amounts.items():
        if component not in COMPONENTS:
            fail(
                E_BATCH_STATE,
                item_path + "/amounts/" + component,
                "the reused source row has an unknown component",
            )
        parse_amount_text(text, item_path + "/amounts/" + component)


def _resolve_reused_allocations(store, period_id, reuse):
    previous_id, previous = _previous_record(store, period_id, reuse)
    if previous.get("status") != "computed":
        fail(
            E_REUSE_SOURCE,
            "/periods/" + previous_id,
            "the previous period was not computed cleanly and cannot be reused",
        )
    saved = previous.get("appliedAllocations")
    if type(saved) is not list or not saved:
        fail(
            E_REUSE_SOURCE,
            "/periods/" + previous_id,
            "the previous period carries no reusable wage rows",
        )
    if "applicability" in previous:
        stored_applicability = previous["applicability"]
        if type(stored_applicability) is not dict:
            fail(
                E_BATCH_STATE,
                "/periods/%s/applicability" % previous_id,
                "the reused source applicability is not an object",
            )
    else:
        stored_applicability = {}
    applicability = {}
    for key in ("housingFund", "socialInsurance"):
        if key in stored_applicability:
            value = stored_applicability[key]
            if type(value) is not bool:
                fail(
                    E_BATCH_STATE,
                    "/periods/%s/applicability/%s" % (previous_id, key),
                    "the reused source applicability must be a boolean",
                )
            applicability[key] = value
        else:
            applicability[key] = True
    resolved = []
    for index, item in enumerate(saved):
        _validate_reused_source_row(
            previous_id, index, item, applicability
        )
        resolved.append(
            {
                "departmentId": item["departmentId"],
                "expenseNature": item["expenseNature"],
                "expenseAccountCode": item["expenseAccountCode"],
                "amounts": dict(item["amounts"]),
                **(
                    {"departmentName": item["departmentName"]}
                    if "departmentName" in item
                    else {}
                ),
            }
        )
    resolved.sort(key=lambda item: (item["departmentId"], item["expenseNature"]))
    source = {
        "kind": "reused_previous_standard",
        "previousPeriodId": previous_id,
        "previousDigest": sha256_hex(previous),
        "declaration": reuse["declaration"],
        "applicability": applicability,
    }
    if "confirmedBy" in reuse:
        source["confirmedBy"] = reuse["confirmedBy"]
    return resolved, applicability, source, [
        {
            "departmentId": item["departmentId"],
            "expenseNature": item["expenseNature"],
            "expenseAccountCode": item["expenseAccountCode"],
        }
        for item in resolved
    ]


# ---------------------------------------------------------------------------
# Batch computation
# ---------------------------------------------------------------------------


def _account_problem(accounts, code):
    if accounts is None:
        return False
    entry = accounts.get(code)
    return entry is None or not entry["enabled"] or not entry["postable"]


def compute_batch(resolved):
    """Compute one period, its subtotals and its candidate vouchers."""
    policy = resolved["policy"]
    scale = policy["scale"]
    mapping = resolved["accountMapping"]
    applicability = resolved["applicability"]
    accounts = resolved["accounts"]
    allocations = resolved["allocations"]
    global_issues = []
    row_issues = {index: [] for index in range(len(allocations))}

    if resolved["periodStatus"] != "open":
        global_issues.append(
            _issue(
                E_PERIOD_CLOSED,
                "blocking",
                "/periodStatus",
                "the accounting period is closed",
            )
        )

    active_fields = ["wagePayableCode"]
    if applicability["socialInsurance"]:
        active_fields.append("socialInsurancePayableCode")
    if applicability["housingFund"]:
        active_fields.append("housingFundPayableCode")
    for field in active_fields:
        if not mapping.get(field):
            global_issues.append(
                _issue(
                    E_MAPPING_REQUIRED,
                    "blocking",
                    "/accountMapping/" + field,
                    "the payable account mapping is required for this period",
                )
            )
    for field in active_fields:
        code = mapping.get(field)
        if code and _account_problem(accounts, code):
            global_issues.append(
                _issue(
                    E_ACCOUNT_UNMAPPED,
                    "blocking",
                    "/accountMapping/" + field,
                    "the payable account is missing, disabled or not postable",
                )
            )
    payable_codes = [
        mapping[field] for field in active_fields if mapping.get(field)
    ]
    if len(set(payable_codes)) != len(payable_codes):
        global_issues.append(
            _issue(
                E_ACCOUNT_CONFLICT,
                "blocking",
                "/accountMapping",
                "the payable accounts must be distinct",
            )
        )
    expense_codes = {
        allocation["expenseAccountCode"] for allocation in allocations
    }
    if expense_codes.intersection(set(payable_codes)):
        global_issues.append(
            _issue(
                E_ACCOUNT_CONFLICT,
                "blocking",
                "/accountMapping",
                "an expense account must not also be a payable account",
            )
        )
    for index, allocation in enumerate(allocations):
        source_index = allocation.get("sourceIndex", index)
        if _account_problem(accounts, allocation["expenseAccountCode"]):
            row_issues[index].append(
                _issue(
                    E_ACCOUNT_UNMAPPED,
                    "blocking",
                    "/allocations/%d/expenseAccountCode" % source_index,
                    "the expense account is missing, disabled or not postable",
                )
            )

    rows = [
        {
            "department_id": allocation["departmentId"],
            "department_name": allocation.get("departmentName"),
            "expense_nature": allocation["expenseNature"],
            "expense_account_code": allocation["expenseAccountCode"],
            "amounts": dict(allocation["amounts"]),
        }
        for allocation in allocations
    ]
    all_zero_input = bool(allocations) and all(
        sum_decimals(
            [
                parse_amount_text(value, "/allocations")
                for value in allocation["amounts"].values()
            ],
            "/allocations",
        )
        == 0
        for allocation in allocations
    )
    computation = engine.compute_payroll_components(
        rows, scale, policy["rounding"], "/allocations"
    )
    for code, path, message in computation.issues:
        if all_zero_input and code == E_ROW_EMPTY:
            # A wholly zero sheet is an explicit "nothing to accrue" warning,
            # not a broken row.  A zero row mixed with real rows still blocks.
            continue
        index = int(path.rsplit("/", 1)[1])
        source_index = allocations[index].get("sourceIndex", index)
        row_issues[index].append(
            _issue(code, "blocking", "/allocations/%d" % source_index, message)
        )

    blocked_indices = {index for index, items in row_issues.items() if items}
    included = [
        detail
        for detail in computation.details
        if detail.row_index not in blocked_indices
    ]
    included.sort(
        key=lambda detail: (
            detail.department_id,
            detail.expense_nature,
            COMPONENT_ORDER[detail.component],
        )
    )

    totals = _totals(included, scale)
    all_zero = all(
        totals[field] == _money(_ZERO, scale)
        for field in (
            "gross",
            "employerSocialInsurance",
            "employerHousingFund",
            "personalSocialInsurance",
            "personalHousingFund",
        )
    )

    issues = list(global_issues)
    for index in sorted(row_issues):
        issues.extend(row_issues[index])
    if global_issues:
        status = "blocked"
        voucher_status = "blocked"
    elif blocked_indices:
        status = "partial_blocked" if included else "blocked"
        voucher_status = "blocked"
    elif all_zero:
        status = "computed"
        voucher_status = "no_accrual"
    else:
        status = "computed"
        voucher_status = "candidate"

    candidates = []
    emitted_slots = set()
    if status == "computed" and voucher_status == "candidate":
        candidates = _candidate_vouchers(
            resolved, scope="batch", details=included, totals=totals
        )
        emitted_slots = {voucher["slot"] for voucher in candidates}
        if not candidates:
            voucher_status = "accounts_incomplete"

    warnings = []
    if status == "computed" and voucher_status == "no_accrual":
        warnings.append(
            _issue(
                E_ZERO_ACCRUAL,
                "warning",
                "/allocations",
                "the payroll rows produce no accrual amount at the policy scale",
            )
        )
    warnings.extend(resolved.get("reuseWarnings", ()))
    issues.extend(warnings)

    details_out = [
        _detail_dict(detail, emitted_slots) for detail in included
    ]
    blocked_rows = []
    for index in sorted(blocked_indices):
        allocation = allocations[index]
        blocked_rows.append(
            {
                "departmentId": allocation["departmentId"],
                "expenseNature": allocation["expenseNature"],
                "sourceIndex": allocation.get("sourceIndex", index),
                "issues": row_issues[index],
            }
        )

    result = {
        "schemaVersion": VERSION_RESULT,
        "module": MODULE,
        "moduleVersion": MODULE_VERSION,
        "companyId": resolved["companyId"],
        "ledgerId": resolved["ledgerId"],
        "currency": resolved["currency"],
        "periodId": resolved["periodId"],
        "status": status,
        "voucherStatus": voucher_status,
        "posted": False,
        "policy": policy,
        "accountMapping": {
            field: mapping.get(field) for field in MAPPING_FIELDS
        },
        "housingFundApplicable": applicability["housingFund"],
        "socialInsuranceApplicable": applicability["socialInsurance"],
        "basisDigest": resolved["basisDigest"],
        "dataSource": resolved["dataSource"],
        "details": details_out,
        "blockedRows": blocked_rows,
        "totals": totals,
        "byDepartment": _by_department(included, scale),
        "byExpenseAttribution": _by_attribution(included, scale),
        "byAccount": _by_account(included, scale),
        "candidateVouchers": candidates,
        "issues": issues,
        "warnings": warnings,
    }
    if "reuseSource" in resolved:
        result["reuseSource"] = resolved["reuseSource"]
    return result


def _totals(details, scale):
    grouped = {component: [] for component in COMPONENTS}
    for detail in details:
        grouped[detail.component].append(
            parse_amount_text(detail.amount, "/details")
        )
    gross = sum_decimals(grouped["gross"], "/totals")
    employer_si = sum_decimals(grouped["employer-si"], "/totals")
    employer_hf = sum_decimals(grouped["employer-hf"], "/totals")
    personal_si = sum_decimals(grouped["personal-si"], "/totals")
    personal_hf = sum_decimals(grouped["personal-hf"], "/totals")
    employer_total = sum_decimals([employer_si, employer_hf], "/totals")
    return {
        "gross": _money(gross, scale),
        "employerSocialInsurance": _money(employer_si, scale),
        "employerHousingFund": _money(employer_hf, scale),
        "employerTotal": _money(employer_total, scale),
        "personalSocialInsurance": _money(personal_si, scale),
        "personalHousingFund": _money(personal_hf, scale),
        "expenseTotal": _money(
            sum_decimals([gross, employer_total], "/totals"), scale
        ),
        "detailCount": len(details),
    }


def _detail_dict(detail, emitted_slots):
    item = {
        "detailId": detail.detail_id,
        "component": detail.component,
        "departmentId": detail.department_id,
        "expenseNature": detail.expense_nature,
        "expenseAccountCode": detail.expense_account_code,
        "rawAmount": detail.raw_amount,
        "amount": detail.amount,
        "roundingDelta": detail.rounding_delta,
    }
    slot = COMPONENT_SLOTS[detail.component]
    if slot is not None and slot in emitted_slots:
        item["slot"] = slot
    if detail.department_name is not None:
        item["departmentName"] = detail.department_name
    return item


def _component_sums(details):
    grouped = {component: [] for component in COMPONENTS}
    for detail in details:
        grouped[detail.component].append(
            parse_amount_text(detail.amount, "/details")
        )
    return {component: sum_decimals(values, "/subtotal") for component, values in grouped.items()}


def _by_department(details, scale):
    groups = {}
    for detail in details:
        groups.setdefault(
            detail.department_id,
            {"name": detail.department_name, "details": []},
        )["details"].append(detail)
    rows = []
    for department_id in sorted(groups):
        group = groups[department_id]
        sums = _component_sums(group["details"])
        employer_total = sum_decimals(
            [sums["employer-si"], sums["employer-hf"]], "/subtotal"
        )
        row = {
            "departmentId": department_id,
            "gross": _money(sums["gross"], scale),
            "employerSocialInsurance": _money(sums["employer-si"], scale),
            "employerHousingFund": _money(sums["employer-hf"], scale),
            "employerTotal": _money(employer_total, scale),
            "personalSocialInsurance": _money(sums["personal-si"], scale),
            "personalHousingFund": _money(sums["personal-hf"], scale),
            "expenseTotal": _money(
                sum_decimals([sums["gross"], employer_total], "/subtotal"), scale
            ),
        }
        if group["name"] is not None:
            row["departmentName"] = group["name"]
        rows.append(row)
    return rows


def _by_attribution(details, scale):
    groups = {}
    for detail in details:
        key = (
            detail.department_id,
            detail.expense_nature,
            detail.expense_account_code,
        )
        groups.setdefault(key, []).append(detail)
    rows = []
    for key in sorted(groups):
        sums = _component_sums(groups[key])
        employer_total = sum_decimals(
            [sums["employer-si"], sums["employer-hf"]], "/subtotal"
        )
        rows.append(
            {
                "departmentId": key[0],
                "expenseNature": key[1],
                "expenseAccountCode": key[2],
                "gross": _money(sums["gross"], scale),
                "employerSocialInsurance": _money(sums["employer-si"], scale),
                "employerHousingFund": _money(sums["employer-hf"], scale),
                "employerTotal": _money(employer_total, scale),
                "personalSocialInsurance": _money(sums["personal-si"], scale),
                "personalHousingFund": _money(sums["personal-hf"], scale),
                "expenseTotal": _money(
                    sum_decimals([sums["gross"], employer_total], "/subtotal"),
                    scale,
                ),
            }
        )
    return rows


def _by_account(details, scale):
    groups = {}
    for detail in details:
        if detail.component not in ("gross", "employer-si", "employer-hf"):
            continue
        groups.setdefault(detail.expense_account_code, []).append(detail)
    rows = []
    for code in sorted(groups):
        sums = _component_sums(groups[code])
        employer_total = sum_decimals(
            [sums["employer-si"], sums["employer-hf"]], "/subtotal"
        )
        rows.append(
            {
                "expenseAccountCode": code,
                "gross": _money(sums["gross"], scale),
                "employerTotal": _money(employer_total, scale),
                "expenseTotal": _money(
                    sum_decimals([sums["gross"], employer_total], "/subtotal"),
                    scale,
                ),
            }
        )
    return rows


def _deterministic_uuid(*parts):
    digest = bytearray(hashlib.sha256(canonical_bytes(list(parts))).digest()[:16])
    digest[6] = (digest[6] & 0x0F) | 0x40
    digest[8] = (digest[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(digest)))


def _candidate_vouchers(resolved, scope, details, totals):
    scale = resolved["policy"]["scale"]
    expense = {}
    for detail in details:
        if detail.component == "gross":
            bucket = "wages"
        elif detail.component in ("employer-si", "employer-hf"):
            bucket = "employer"
        else:
            continue
        amount = parse_amount_text(detail.amount, "/details")
        if amount == 0:
            continue
        entry = expense.setdefault(
            bucket, {}
        )
        entry[detail.expense_account_code] = sum_decimals(
            [entry.get(detail.expense_account_code, _ZERO), amount], "/voucher"
        )
    period_id = resolved["periodId"]
    date = ids.month_bounds(period_id)[1].isoformat()
    business = business_id(
        resolved["companyId"],
        resolved["ledgerId"],
        period_id,
        MODULE,
        SOURCE_SYSTEM,
        SOURCE_ID,
    )
    mapping = resolved["accountMapping"]
    vouchers = []
    definitions = [
        (
            "wages",
            "工资计提",
            totals["gross"],
            [("wagePayableCode", totals["gross"])],
        ),
        (
            "employer",
            "单位承担社保公积金计提",
            totals["employerTotal"],
            [
                ("socialInsurancePayableCode", totals["employerSocialInsurance"]),
                ("housingFundPayableCode", totals["employerHousingFund"]),
            ],
        ),
    ]
    for slot, summary, total_text, credit_defs in definitions:
        total = parse_amount_text(total_text, "/totals")
        if total == 0:
            continue
        debit_lines = [
            Entry(code, "debit", format_amount(amount, scale))
            for code, amount in sorted(expense.get(slot, {}).items())
            if amount > 0
        ]
        credit_lines = []
        for field, amount_text in credit_defs:
            amount = parse_amount_text(amount_text, "/totals")
            if amount == 0:
                continue
            code = mapping.get(field)
            if code is None:
                return []
            credit_lines.append(Entry(code, "credit", format_amount(amount, scale)))
        execution_id = _deterministic_uuid(
            resolved["companyId"],
            resolved["ledgerId"],
            period_id,
            MODULE,
            MODULE_VERSION,
            SOURCE_SYSTEM,
            SOURCE_ID,
            scope,
            slot,
        )
        try:
            voucher = build_candidate_voucher(
                resolved["companyId"],
                resolved["ledgerId"],
                period_id,
                date,
                resolved["currency"],
                MODULE,
                SOURCE_SYSTEM,
                SOURCE_ID,
                business,
                execution_id,
                slot,
                summary,
                tuple(debit_lines) + tuple(credit_lines),
            )
        except EfsError:
            return []
        candidate = voucher.to_dict()
        # The frozen efs/voucher/v1 contract is closed and has no posting flag.
        # The batch delivery therefore publishes a distinct module contract
        # (same fields plus the explicit unposted marker); the unmodified v1
        # projection is exported separately for public consumers.
        candidate["schemaVersion"] = VERSION_BATCH_VOUCHER
        candidate["posted"] = False
        vouchers.append(candidate)
    return vouchers


# ---------------------------------------------------------------------------
# Period record and output documents
# ---------------------------------------------------------------------------


def build_period_record(resolved, result):
    # ``sourceIndex`` is a diagnostic-only input position.  It must not enter
    # the stored period facts or their digest, otherwise reordering the same
    # rows would change an otherwise identical period record.
    stored_allocations = [
        {key: value for key, value in item.items() if key != "sourceIndex"}
        for item in resolved["allocations"]
    ]
    applied = {
        "policy": resolved["policy"],
        "accountMapping": {
            field: resolved["accountMapping"].get(field) for field in MAPPING_FIELDS
        },
        "applicability": resolved["applicability"],
        "attributions": resolved["attributions"],
    }
    input_digest = sha256_hex(
        {
            "periodId": resolved["periodId"],
            "periodStatus": resolved["periodStatus"],
            "applicability": resolved["applicability"],
            "allocations": stored_allocations,
        }
    )
    record = {
        "schemaVersion": VERSION_PERIOD,
        "moduleVersion": MODULE_VERSION,
        "companyId": resolved["companyId"],
        "ledgerId": resolved["ledgerId"],
        "currency": resolved["currency"],
        "periodId": resolved["periodId"],
        "status": result["status"],
        "voucherStatus": result["voucherStatus"],
        "posted": False,
        "dataSource": resolved["dataSource"],
        "appliedBasis": applied,
        "basisDigest": resolved["basisDigest"],
        "inputDigest": input_digest,
        "applicability": resolved["applicability"],
        "appliedAllocations": stored_allocations,
        "result": result,
    }
    if "reuseSource" in resolved:
        record["reuseSource"] = resolved["reuseSource"]
    return record


def _write_json(path, obj):
    _atomic_write(path, canonical_bytes(obj) + b"\n")


def _summary_markdown(result):
    lines = [
        "# 工资及社保公积金计提结果（%s）" % result["periodId"],
        "",
        "- 企业 / 账套：%s / %s" % (result["companyId"], result["ledgerId"]),
        "- 币种：%s" % result["currency"],
        "- 状态：%s；凭证：%s；已入账：否"
        % (result["status"], result["voucherStatus"]),
        "- 数据来源：%s" % result["dataSource"],
        "- 依据摘要：%s" % result["basisDigest"],
        "",
        "## 计提总额",
        "",
        "| 组件 | 金额 |",
        "|---|---|",
    ]
    totals = result["totals"]
    for component in (
        "gross",
        "employerSocialInsurance",
        "employerHousingFund",
        "employerTotal",
        "personalSocialInsurance",
        "personalHousingFund",
        "expenseTotal",
    ):
        lines.append("| %s | %s |" % (component, totals[component]))
    lines.extend(
        [
            "",
            "个人承担部分仅在明细与下列披露性小计中列示，不进入费用、"
            "不进入建议凭证或 posting。",
            "",
            "## 按部门",
            "",
            "| 部门 | 应发工资 | 单位社保 | 单位公积金 | 个人社保 | 个人公积金 |",
            "|---|---|---|---|---|---|",
        ]
    )
    for row in result["byDepartment"]:
        lines.append(
            "| %s | %s | %s | %s | %s | %s |"
            % (
                row.get("departmentName") or row["departmentId"],
                row["gross"],
                row["employerSocialInsurance"],
                row["employerHousingFund"],
                row["personalSocialInsurance"],
                row["personalHousingFund"],
            )
        )
    lines.extend(["", "## 建议凭证", ""])
    if result["candidateVouchers"]:
        for voucher in result["candidateVouchers"]:
            lines.append(
                "- `%s` %s（%s，status=candidate，posted=false）"
                % (voucher["slot"], voucher["summary"], voucher["voucherId"])
            )
            for entry in voucher["entries"]:
                lines.append(
                    "  - %s %s %s"
                    % (entry["side"], entry["accountCode"], entry["amount"])
                )
    else:
        lines.append("- 无（阻断或无计提金额）")
    lines.extend(["", "## 阻断与警告", ""])
    if result["issues"]:
        for issue in result["issues"]:
            lines.append(
                "- [%s] %s %s：%s"
                % (
                    issue["severity"],
                    issue["code"],
                    issue["path"],
                    issue["message"],
                )
            )
    else:
        lines.append("- 无")
    if "reuseSource" in result:
        source = result["reuseSource"]
        lines.extend(
            [
                "",
                "## 沿用来源期间声明",
                "",
                "- 结果未录入本月新的工资表；按明确声明沿用来源期间 `%s` 的已确认标准。"
                % source["previousPeriodId"],
                "- 声明：%s" % source["declaration"],
                "- 来源摘要：%s" % source["previousDigest"],
            ]
        )
        for key, override in sorted(
            source.get("applicabilityOverrides", {}).items()
        ):
            excluded = override.get("excludedAmounts", {})
            lines.append(
                "- 声明不适用项 `%s`：来源期间适用，已按本月声明排除"
                "（%s）。"
                % (
                    key,
                    "、".join(
                        "%s=%s" % (field, amount)
                        for field, amount in sorted(excluded.items())
                    )
                    or "来源无金额",
                )
            )
    lines.append("")
    return "\n".join(lines)


def _details_csv(result):
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(
        (
            "detailId",
            "component",
            "departmentId",
            "expenseNature",
            "expenseAccountCode",
            "slot",
            "rawAmount",
            "amount",
            "roundingDelta",
        )
    )
    for detail in result["details"]:
        writer.writerow(
            (
                detail["detailId"],
                detail["component"],
                detail["departmentId"],
                detail["expenseNature"],
                detail["expenseAccountCode"],
                detail.get("slot", ""),
                detail["rawAmount"],
                detail["amount"],
                detail["roundingDelta"],
            )
        )
    return buffer.getvalue()


def _public_voucher(batch_voucher):
    """Return the unmodified frozen ``efs/voucher/v1`` projection."""
    public = dict(batch_voucher)
    public["schemaVersion"] = VERSION_VOUCHER
    public.pop("posted", None)
    return public


def write_outputs(out_dir, result):
    os.makedirs(out_dir, exist_ok=True)
    _write_json(os.path.join(out_dir, "payroll-batch-result.json"), result)
    _atomic_write(
        os.path.join(out_dir, "summary.md"),
        _summary_markdown(result).encode("utf-8"),
    )
    _atomic_write(
        os.path.join(out_dir, "details.csv"),
        _details_csv(result).encode("utf-8"),
    )
    candidates = result["candidateVouchers"]
    public = [_public_voucher(voucher) for voucher in candidates]
    single = os.path.join(out_dir, "voucher.json")
    many = os.path.join(out_dir, "vouchers.json")
    public_single = os.path.join(out_dir, "voucher-v1.json")
    public_many = os.path.join(out_dir, "vouchers-v1.json")
    keep = set()
    if len(candidates) == 1:
        _write_json(single, candidates[0])
        _write_json(public_single, public[0])
        keep = {single, public_single}
    elif len(candidates) > 1:
        _write_json(many, candidates)
        _write_json(public_many, public)
        keep = {many, public_many}
    for path in (single, many, public_single, public_many):
        if path not in keep and os.path.isfile(path):
            os.unlink(path)


# ---------------------------------------------------------------------------
# Command entry points (called from payroll_accrual.py)
# ---------------------------------------------------------------------------


def _load_input(path):
    if not path:
        fail(E.E_INPUT_REQUIRED, "/input", "an input document is required")
    return load_path(path)


def run_basis(args):
    action = args.action
    if action not in ACTIONS:
        fail(E.E_INPUT_REQUIRED, "/action", "unsupported basis action")
    if not args.state:
        fail(E.E_INPUT_REQUIRED, "/state", "an explicit state root is required")
    document = None
    if action != "show":
        document = parse_document(_load_input(args.input), require_allocations=False)
        if action == "update" and not document["declaredEffective"]:
            fail(
                E_EFFECTIVE_REQUIRED,
                "/effectivePeriod",
                (
                    "basis action=update needs an explicit effectivePeriod; "
                    "periodId does not substitute for a recorded change"
                ),
            )
    company, ledger, currency = _resolve_identity(args, document, args.state)
    store = StateStore(args.state, company, ledger, currency)
    if action == "show":
        summary = store.show()
        print(
            "EFS-R06 basis show: company=%s ledger=%s policy=%s/%s mapping=%s/%s/%s periods=%d"
            % (
                summary["companyId"],
                summary["ledgerId"],
                summary["policy"]["scale"],
                summary["policy"]["rounding"],
                summary["accountMapping"].get("wagePayableCode"),
                summary["accountMapping"].get("socialInsurancePayableCode"),
                summary["accountMapping"].get("housingFundPayableCode"),
                len(summary["periods"]),
            )
        )
        for row in summary["periods"]:
            print(
                "  %s status=%s voucher=%s source=%s"
                % (
                    row["periodId"],
                    row["status"],
                    row["voucherStatus"],
                    row["dataSource"],
                )
            )
        if args.out:
            _write_json(os.path.join(args.out, "basis-summary.json"), summary)
        return 0
    effective = document["effectivePeriod"]
    if effective is None:
        fail(
            E.E_INPUT_REQUIRED,
            "/effectivePeriod",
            "a basis change needs an explicit effectivePeriod",
        )
    _check_document_accounts(document)
    with store.lock():
        existing = store.read_basis()
        if action == "update" and existing is None:
            fail(
                E_BATCH_BASIS_MISSING,
                "/basis",
                "no saved basis exists; run action=init first",
            )
        if action == "init" and existing is None:
            if document["policy"] is None:
                fail(
                    E_POLICY_REQUIRED,
                    "/policy",
                    "a new basis needs an explicit accounting policy",
                )
            if document["accountMapping"] is None:
                fail(
                    E_MAPPING_REQUIRED,
                    "/accountMapping",
                    "a new basis needs an explicit account mapping",
                )
        basis, changed = _merge_basis(existing, document, effective)
        if action == "init" and existing is not None and changed:
            fail(
                E_BASIS_CONFLICT,
                "/basis",
                (
                    "a basis already exists for this company and ledger with "
                    "different facts; use action=update"
                ),
            )
        basis = _validate_basis(basis)
        _check_merged_basis_accounts(document, basis, effective)
        basis_existed = os.path.isfile(store.basis_path)
        basis_data = canonical_bytes(basis) + b"\n"
        basis_existing = None
        try:
            if basis_existed:
                with open(store.basis_path, "rb") as handle:
                    basis_existing = handle.read()
        except OSError as error:
            fail(
                E_STATE_IO,
                "/state",
                "reading the payroll basis failed: %s" % error,
            )
        written = False
        if basis_existing != basis_data:
            basis_backup = None
            try:
                basis_backup = _make_backup(store.basis_path)
            except OSError as error:
                fail(
                    E_STATE_IO,
                    "/state",
                    "preparing the payroll basis write failed: %s" % error,
                )
            try:
                written = store.write_basis(basis)
            except OSError as error:
                _discard_backup(basis_backup)
                fail(
                    E_STATE_IO,
                    "/state",
                    "writing the payroll basis failed: %s" % error,
                )
            except BaseException:
                _discard_backup(basis_backup)
                raise
            _discard_backup(basis_backup)
        changed = changed or written
    print(
        "EFS-R06 basis %s: company=%s ledger=%s policyRevisions=%d mappingRevisions=%d attributions=%d %s"
        % (
            action,
            basis["companyId"],
            basis["ledgerId"],
            len(basis["policyRevisions"]),
            len(basis["accountMappingRevisions"]),
            len(basis["attributionRevisions"]),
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
                "policyRevisions": len(basis["policyRevisions"]),
                "accountMappingRevisions": len(basis["accountMappingRevisions"]),
                "attributions": len(basis["attributionRevisions"]),
                "changed": changed,
            },
        )
    return 0


def _resolve_document_input(document, basis):
    period_id = document["periodId"]
    policy = _resolve_policy(document, basis)
    mapping = _resolve_mapping(document, basis)
    allocations, attributions = _resolve_current_allocations(document, basis)
    applied = {
        "policy": policy,
        "accountMapping": mapping,
        "applicability": document["applicability"],
        "attributions": attributions,
    }
    return {
        "companyId": document["companyId"],
        "ledgerId": document["ledgerId"],
        "currency": document["currency"],
        "periodId": period_id,
        "periodStatus": document["periodStatus"],
        "policy": policy,
        "accountMapping": mapping,
        "accounts": document["accounts"],
        "applicability": document["applicability"],
        "allocations": allocations,
        "attributions": attributions,
        "basisDigest": sha256_hex(applied),
        "dataSource": "current_period_input",
    }


def _resolve_reuse_input(
    basis, store, period_id, period_status, accounts, document, reuse
):
    policy = (
        _resolve_policy(document, basis)
        if document is not None
        else _resolve_policy_from_basis(basis, period_id)
    )
    mapping = _resolve_mapping(document, basis) if document is not None else _mapping_from_basis(basis, period_id)
    allocations, applicability, source, _previous_attributions = (
        _resolve_reused_allocations(
            store, period_id, reuse
        )
    )
    scale = policy["scale"]

    # Re-resolve the expense attribution against the target period's effective
    # revision: a reuse month must follow the same attribution as a month that
    # supplies new rows, not the attribution frozen in the source period.
    attributions = []
    for item in allocations:
        attribution = _resolve_attribution(
            document,
            basis,
            item["departmentId"],
            item["expenseNature"],
            period_id,
        )
        if attribution is not None:
            item["expenseAccountCode"] = attribution["expenseAccountCode"]
            if "departmentName" in attribution:
                item["departmentName"] = attribution["departmentName"]
            else:
                item.pop("departmentName", None)
        attributions.append(
            {
                "departmentId": item["departmentId"],
                "expenseNature": item["expenseNature"],
                "expenseAccountCode": item["expenseAccountCode"],
            }
        )

    reuse_warnings = []
    if document is not None:
        declared = document.get("declaredApplicability") or {}
        overrides = {}
        for key, flag_field, spec in APPLICABILITY_COMPONENTS:
            if not declared.get(key):
                continue
            declared_value = document["applicability"][key]
            if declared_value == applicability[key]:
                continue
            if declared_value and not applicability[key]:
                fail(
                    E_BATCH_CONFLICT,
                    "/" + flag_field,
                    (
                        "the reused standard carries no contributions for the "
                        "explicitly applicable item, so it cannot be applied"
                    ),
                )
            excluded = {}
            for component, field in spec:
                total = _ZERO
                present = False
                for item in allocations:
                    text = item["amounts"].pop(component, None)
                    if text is not None:
                        present = True
                        total = sum_decimals(
                            [total, parse_amount_text(text, "/reuse")], "/reuse"
                        )
                if present:
                    excluded[field] = _money(total, scale)
            applicability[key] = False
            overrides[key] = {
                "declaredApplicable": False,
                "sourceApplicable": True,
                "excludedAmounts": excluded,
            }
            reuse_warnings.append(
                _issue(
                    E_REUSE_APPLICABILITY_OVERRIDE,
                    "warning",
                    "/" + flag_field,
                    (
                        "the reused standard included this item but the current "
                        "declaration marks it not applicable; the source amounts "
                        "were excluded for this month and recorded in reuseSource"
                    ),
                )
            )
        if overrides:
            source["applicabilityOverrides"] = overrides
    source["applicability"] = applicability
    applied = {
        "policy": policy,
        "accountMapping": mapping,
        "applicability": applicability,
        "attributions": attributions,
    }
    return {
        "companyId": basis["companyId"],
        "ledgerId": basis["ledgerId"],
        "currency": basis["currency"],
        "periodId": period_id,
        "periodStatus": period_status,
        "policy": policy,
        "accountMapping": mapping,
        "accounts": accounts,
        "applicability": applicability,
        "allocations": allocations,
        "attributions": attributions,
        "basisDigest": sha256_hex(applied),
        "dataSource": "reused_previous_standard",
        "reuseSource": source,
        "reuseWarnings": reuse_warnings,
    }


def _resolve_policy_from_basis(basis, period_id):
    if basis is not None:
        selected = _select_revision(basis["policyRevisions"], period_id)
        if selected is not None:
            return {"scale": selected["scale"], "rounding": selected["rounding"]}
    fail(
        E_POLICY_REQUIRED,
        "/policy",
        "no saved policy applies to this period",
    )


def _mapping_from_basis(basis, period_id):
    if basis is not None:
        selected = _select_revision(basis["accountMappingRevisions"], period_id)
        if selected is not None:
            return {
                field: selected[field]
                for field in MAPPING_FIELDS
                if selected.get(field) is not None
            }
    return {}


def run_accrue(args):
    period = _period(args.period, "/periodId")
    document = None
    if args.input:
        document = parse_document(
            _load_input(args.input),
            require_allocations=False,
            default_period=period,
        )
        if document["periodId"] is not None and document["periodId"] != period:
            fail(
                E_BATCH_IDENTITY,
                "/periodId",
                "the input period differs from --period",
            )
        document["periodId"] = period
        if document["effectivePeriod"] > period:
            fail(
                E_EFFECTIVE_NOT_APPLICABLE,
                "/effectivePeriod",
                (
                    "the document's effectivePeriod is later than --period, so "
                    "no supplied configuration is effective for this month; "
                    "record future changes with basis action=update instead of "
                    "applying them early"
                ),
            )
    company, ledger, currency = _resolve_identity(args, document, args.state)
    if args.save_basis and not args.state:
        fail(
            E.E_INPUT_REQUIRED,
            "/state",
            "--save-basis requires an explicit state root",
        )
    reuse = None
    if document is not None and document["reuse"] is not None:
        reuse = document["reuse"]
    if args.reuse_previous_standard:
        if reuse is not None:
            fail(
                E_BATCH_CONFLICT,
                "/reusePreviousStandard",
                "the reuse declaration is supplied twice",
            )
        reuse = {
            "declaration": args.reuse_declaration
            or DEFAULT_REUSE_DECLARATION
        }
    if reuse is not None and not args.state:
        fail(
            E.E_INPUT_REQUIRED,
            "/state",
            "the reuse declaration requires a saved state root",
        )
    has_rows = document is not None and bool(document["allocations"])
    if args.reuse_previous_standard and has_rows:
        fail(
            E_BATCH_CONFLICT,
            "/reusePreviousStandard",
            (
                "a reuse declaration must not be combined with this period's "
                "own wage rows"
            ),
        )

    if args.state:
        store = StateStore(args.state, company, ledger, currency)
        if not has_rows and reuse is None:
            fail(
                E_PERIOD_DATA_MISSING,
                "/allocations" if document is not None else "/periodId",
                (
                    "no payroll rows were supplied for this period; "
                    "provide --input or explicitly declare "
                    "--reuse-previous-standard"
                ),
            )
        with store.lock():
            existing = store.read_basis()
            if (
                document is not None
                and existing is not None
                and not args.save_basis
            ):
                _check_unmerged_attributions(document, existing, period)
            _check_document_attribution_accounts(document)
            if (
                document is not None
                and args.save_basis
                and existing is not None
                and not document["declaredEffective"]
                and _reusable_change(document, existing, period)
            ):
                fail(
                    E_EFFECTIVE_REQUIRED,
                    "/effectivePeriod",
                    (
                        "changing the saved policy, account mapping or "
                        "attribution needs an explicit effectivePeriod; only "
                        "the initial import may seed the current period"
                    ),
                )
            candidate_basis = None
            basis_changed = False
            basis_for_compute = existing
            if document is not None and args.save_basis:
                if not has_rows and existing is None:
                    fail(
                        E_BATCH_BASIS_MISSING,
                        "/basis",
                        (
                            "no saved basis exists for this company and ledger; "
                            "record it before declaring reuse"
                        ),
                    )
                if has_rows and existing is None and document["policy"] is None:
                    fail(
                        E_POLICY_REQUIRED,
                        "/policy",
                        (
                            "the first saved basis needs an explicit accounting "
                            "policy"
                        ),
                    )
                if (
                    has_rows
                    and existing is None
                    and document["accountMapping"] is None
                ):
                    fail(
                        E_MAPPING_REQUIRED,
                        "/accountMapping",
                        (
                            "the first saved basis needs an explicit account "
                            "mapping"
                        ),
                    )
                effective = document["effectivePeriod"] or period
                candidate_basis, basis_changed = _merge_basis(
                    existing, document, effective
                )
                candidate_basis = _validate_basis(candidate_basis)
                _check_merged_basis_accounts(
                    document,
                    candidate_basis,
                    effective,
                    include_allocations=False,
                )
                basis_for_compute = candidate_basis
            if has_rows:
                if basis_for_compute is None and not args.save_basis:
                    fail(
                        E_BATCH_BASIS_MISSING,
                        "/basis",
                        (
                            "no saved basis exists for this company and ledger; "
                            "add --save-basis to remember this input"
                        ),
                    )
                resolved = _resolve_document_input(document, basis_for_compute)
            else:
                if basis_for_compute is None:
                    fail(
                        E_BATCH_BASIS_MISSING,
                        "/basis",
                        "no saved basis exists for this company and ledger",
                    )
                if reuse is None:
                    fail(
                        E_PERIOD_DATA_MISSING,
                        "/periodId",
                        (
                            "no payroll rows were supplied for this period; "
                            "provide --input or explicitly declare "
                            "--reuse-previous-standard"
                        ),
                    )
                resolved = _resolve_reuse_input(
                    basis_for_compute,
                    store,
                    period,
                    document["periodStatus"] if document is not None else "open",
                    document["accounts"] if document is not None else None,
                    document,
                    reuse,
                )
            result = compute_batch(resolved)
            # A blocked/partial diagnostic is not a confirmed business result:
            # never persist a rejected mapping or overwrite an already computed
            # period with it.  Only a computed result may advance the memory.
            if result["status"] == "computed":
                record = build_period_record(resolved, result)
                period_id = record["periodId"]
                # Validate the period target and any existing record *before*
                # committing the basis, so a rejected period leaves no new
                # business memory behind.
                store.validate_period_write(period_id)
                period_path = store.period_path(period_id)
                period_data = canonical_bytes(record) + b"\n"
                try:
                    period_existing = None
                    if os.path.isfile(period_path):
                        with open(period_path, "rb") as handle:
                            period_existing = handle.read()
                    basis_existing = None
                    if os.path.isfile(store.basis_path):
                        with open(store.basis_path, "rb") as handle:
                            basis_existing = handle.read()
                except OSError as error:
                    fail(
                        E_STATE_IO,
                        "/state",
                        "reading the payroll state failed: %s" % error,
                    )
                period_existed = period_existing is not None
                basis_existed = basis_existing is not None
                period_needed = period_existing != period_data
                basis_data = (
                    canonical_bytes(candidate_basis) + b"\n"
                    if candidate_basis is not None
                    else None
                )
                basis_needed = (
                    basis_data is not None and basis_existing != basis_data
                )
                period_backup = None
                basis_backup = None
                try:
                    if period_needed:
                        period_backup = _make_backup(period_path)
                    if basis_needed:
                        basis_backup = _make_backup(store.basis_path)
                except OSError as error:
                    _discard_backup(period_backup)
                    _discard_backup(basis_backup)
                    fail(
                        E_STATE_IO,
                        "/state",
                        "preparing the payroll state write failed: %s" % error,
                    )
                period_written = False
                basis_written = False
                try:
                    if period_needed:
                        period_written = store.write_period(record)
                    if basis_needed:
                        basis_written = store.write_basis(candidate_basis)
                except OSError as error:
                    if period_written:
                        _restore_backup(
                            period_path, period_backup, period_existed
                        )
                    if basis_written:
                        _restore_backup(
                            store.basis_path, basis_backup, basis_existed
                        )
                    _discard_backup(period_backup)
                    _discard_backup(basis_backup)
                    fail(
                        E_STATE_IO,
                        "/state",
                        "writing payroll state failed: %s" % error,
                    )
                except BaseException:
                    if period_written:
                        _restore_backup(
                            period_path, period_backup, period_existed
                        )
                    if basis_written:
                        _restore_backup(
                            store.basis_path, basis_backup, basis_existed
                        )
                    _discard_backup(period_backup)
                    _discard_backup(basis_backup)
                    raise
                _discard_backup(period_backup)
                _discard_backup(basis_backup)
    else:
        if not has_rows:
            fail(
                E_PERIOD_DATA_MISSING,
                "/allocations" if document is not None else "/periodId",
                (
                    "this period needs its own payroll rows; a stateless call "
                    "cannot reuse saved memory"
                ),
            )
        _check_document_attribution_accounts(document)
        resolved = _resolve_document_input(document, None)
        result = compute_batch(resolved)

    write_outputs(args.out, result)
    if args.state and result["status"] != "computed":
        print(
            "diagnostic result only: blocked/partial output did not write or "
            "overwrite basis and period records"
        )
    print(
        "EFS-R06 payroll accrue: period=%s status=%s voucher=%s details=%d gross=%s employer=%s"
        % (
            period,
            result["status"],
            result["voucherStatus"],
            len(result["details"]),
            result["totals"]["gross"],
            result["totals"]["employerTotal"],
        )
    )
    if result["blockedRows"]:
        print(
            "blocked=%s"
            % ",".join(
                "%s:%s" % (row["departmentId"], row["expenseNature"])
                for row in result["blockedRows"]
            )
        )
    if result["warnings"]:
        print("warnings=%s" % ",".join(item["code"] for item in result["warnings"]))
    print("outputs are candidate/not-posted; review %s/summary.md" % args.out)
    return 0


# ---------------------------------------------------------------------------
# CLI shell (invoked from payroll_accrual.py)
# ---------------------------------------------------------------------------


def _parser():
    import argparse

    parser = argparse.ArgumentParser(
        prog="payroll_accrual.py",
        description=(
            "Remember reusable payroll facts and compute one accounting "
            "period's accrual and candidate vouchers."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)
    basis = sub.add_parser("basis", help="remember or inspect reusable payroll facts")
    basis.add_argument(
        "--action", required=True, choices=ACTIONS, help="init, update or show"
    )
    basis.add_argument("--state", required=True, help="explicit business memory root")
    basis.add_argument("--input", help="batch payroll JSON document")
    basis.add_argument("--company", help="company ID (optional with --input)")
    basis.add_argument("--ledger", help="ledger ID (optional with --input)")
    basis.add_argument("--currency", help="three-letter currency code")
    basis.add_argument("--out", help="optional output directory")
    accrue = sub.add_parser(
        "accrue", help="compute one period and write its candidate vouchers"
    )
    accrue.add_argument("--period", required=True, help="target period YYYY-MM")
    accrue.add_argument("--out", required=True, help="output directory")
    accrue.add_argument("--state", help="saved business memory root")
    accrue.add_argument("--company", help="company ID")
    accrue.add_argument("--ledger", help="ledger ID")
    accrue.add_argument("--currency", help="three-letter currency code")
    accrue.add_argument("--input", help="batch payroll JSON document")
    accrue.add_argument(
        "--save-basis",
        action="store_true",
        help="remember the policy/mapping/attribution as effective from --period",
    )
    accrue.add_argument(
        "--reuse-previous-standard",
        action="store_true",
        help=(
            "explicitly declare that this month continues the previous saved "
            "standard with no change"
        ),
    )
    accrue.add_argument(
        "--reuse-declaration",
        help="the declaration text recorded with a --reuse-previous-standard call",
    )
    return parser


def main(argv=None):
    args = _parser().parse_args(argv)
    try:
        if args.command == "basis":
            return run_basis(args)
        return run_accrue(args)
    except EfsError as error:
        sys.stderr.write(
            "EFS_PAYROLL_BATCH_FAILED code=%s path=%s message=%s\n"
            % (error.code, error.path, error.message)
        )
        print("decision=rejected")
        return 2
    except OSError as error:
        sys.stderr.write(
            "EFS_PAYROLL_BATCH_FAILED code=%s path=%s message=%s\n"
            % (E_STATE_IO, "/state", "state I/O failed: %s" % error)
        )
        print("decision=rejected")
        return 2


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""EFS-R08 batch profit close: account memory, one-call closing, candidate vouchers.

This module is the product path for the profit-close module. It is reached
through the existing ``profit_close.py`` entry point as the ``basis`` and
``close`` subcommands; the legacy ``--evaluate`` / ``--bundle`` / ``--example``
path is untouched.

Boundaries that this module keeps:

* One explicit account set (``companyId`` / ``ledgerId`` / ``currency``), one
  natural month and one externally supplied *current-period* trial balance.
  Saved business memory may remember account classification, abnormal handling
  and the current-year-profit account, but it never remembers balances: a
  closing run always requires this period's own trial balance and refuses to
  reuse a previous period's numbers.
* Account classification is never guessed from a code prefix. A non-zero
  account is closed only when its class is reliably known from the saved basis,
  from an explicit category in the batch document, or from the remembered
  current-year-profit mapping. Any non-zero account whose class cannot be
  determined blocks the run; it is never silently treated as a balance-sheet
  account.
* The closing amounts and directions come from the single shared core
  :func:`profit_close.compute_closing`; this module does not implement a second
  algorithm. It aggregates the per-account result into balanced income and
  expense candidate vouchers instead of one voucher per account.
* The run only produces candidates. Nothing is posted, no period is closed and
  no balance is modified in place.

State layout (must live outside the skill installation directory)::

    <state_root>/<companyId>/<ledgerId>/profit-close/
    ├── basis.json              # classification + current-year-profit versions
    └── runs/<periodId>.json    # archived result; never reused as next balances
"""

import argparse
import contextlib
import csv
import decimal
import hashlib
import io
import json
import os
import sys
import uuid
from dataclasses import dataclass

import profit_close as pc
from efs_core import ids
from efs_core.amounts import (
    fraction_digits,
    format_amount,
    parse_amount_text,
    quantize_amount,
    rounding_delta,
    sum_decimals,
)
from efs_core.canonical import canonical_bytes, sha256_hex
from efs_core.contexts import (
    AccountingPeriod,
    AccountingPolicy,
    ChartOfAccounts,
    Company,
    WorkspaceBinding,
)
from efs_core import errors as E
from efs_core.errors import EfsError, fail
from efs_core.fields import (
    check_fields,
    require_array,
    require_bool,
    require_enum,
    require_int,
    require_object,
    require_text,
)
from efs_core.jsonstrict import load_path
from efs_core.voucher import (
    Entry,
    build_candidate_voucher,
    validate_voucher_against_context,
)

MODULE = pc.MODULE
MODULE_VERSION = "1.2.0"

DOCUMENT_VERSION = "efs/profit-close-batch/v1"
BASIS_VERSION = "efs/profit-close-basis/v1"
RESULT_VERSION = "efs/profit-close-batch-result/v1"
SUMMARY_VERSION = "efs/profit-close-basis-summary/v1"
BATCH_VOUCHER_VERSION = "efs/profit-close-batch-voucher/v1"

STATE_DIRNAME = "profit-close"
BASIS_NAME = "basis.json"
RUNS_DIRNAME = "runs"
OUTPUT_CLAIM_NAME = ".profit-close-output-owner.json"
OUTPUT_LOCK_NAME = ".profit-close-output.lock"

SIDES = ("debit", "credit")
CLASSIFICATIONS = ("revenue", "expense", "balanceSheet")
ABNORMAL_MODES = ("mirror", "block")

ISSUE_CLASSIFICATION_INCOMPLETE = "PROFIT_CLOSE_CLASSIFICATION_INCOMPLETE"
ISSUE_BASIS_MISSING = "PROFIT_CLOSE_BASIS_MISSING"
ISSUE_BASIS_NOT_EFFECTIVE = "PROFIT_CLOSE_BASIS_NOT_EFFECTIVE"
ISSUE_BASIS_CONFLICT = "PROFIT_CLOSE_BASIS_CONFLICT"
ISSUE_STATE_LAYOUT = "PROFIT_CLOSE_STATE_LAYOUT"
ISSUE_STATE_IDENTITY = "PROFIT_CLOSE_STATE_IDENTITY"
ISSUE_STATE_LOCK = "PROFIT_CLOSE_STATE_LOCK"
ISSUE_OUTPUT_OWNERSHIP = "PROFIT_CLOSE_OUTPUT_OWNERSHIP"
ISSUE_OUTPUT_LOCK = "PROFIT_CLOSE_OUTPUT_LOCK"
ISSUE_TRIAL_BALANCE_EMPTY = "PROFIT_CLOSE_TRIAL_BALANCE_EMPTY"

_CLASSIFICATION_ISSUES = frozenset(
    (
        pc.ISSUE_CLASSIFICATION_MISSING,
        pc.ISSUE_CLASSIFICATION_UNKNOWN_ACCOUNT,
        pc.ISSUE_MAPPING_CONFLICT,
        pc.ISSUE_CHART_VERSION_MISMATCH,
        ISSUE_CLASSIFICATION_INCOMPLETE,
    )
)

_DOCUMENT_FIELDS = (
    "schemaVersion",
    "companyId",
    "ledgerId",
    "currency",
    "periodId",
    "policy",
    "profitAccountCode",
    "accounts",
    "balances",
    "accountsComplete",
    "periodStatus",
    "effectivePeriod",
)

_ACCOUNT_FIELDS = (
    "code",
    "name",
    "enabled",
    "postable",
    "category",
    "classification",
    "normalDirection",
    "abnormalDirection",
    "source",
)

_BALANCE_FIELDS = (
    "accountCode",
    "side",
    "amount",
    "category",
    "classification",
)

_VERSION_FIELDS = (
    "effectivePeriod",
    "revision",
    "profitAccountCode",
    "policy",
    "accounts",
)

_BASIS_FIELDS = (
    "schemaVersion",
    "moduleVersion",
    "companyId",
    "ledgerId",
    "currency",
    "versions",
)


# ---------------------------------------------------------------------------
# Small shared helpers
# ---------------------------------------------------------------------------


def _normal_side(classification):
    return "credit" if classification == "revenue" else "debit"


def _issue(code, path, message, account_code=None):
    issue = {"code": code, "path": path, "message": message}
    if account_code is not None:
        issue["accountCode"] = account_code
    return issue


def _zero_text(scale):
    return pc._format_signed(decimal.Decimal(0), scale)


def _note_unclassified(unclassified, account_code, issue_code, message):
    """Append one disclosure per account, keeping the first (most direct) reason."""
    if any(item["accountCode"] == account_code for item in unclassified):
        return
    unclassified.append(
        {
            "accountCode": account_code,
            "issueCode": issue_code,
            "message": message,
        }
    )


def _deterministic_uuid(*parts):
    digest = hashlib.sha256(canonical_bytes(list(parts))).digest()
    return str(uuid.UUID(bytes=digest[:16], version=4))


def _optional_category(obj, path):
    first = obj.get("category")
    second = obj.get("classification")
    if first is not None and second is not None:
        if require_enum(first, CLASSIFICATIONS, path + "/category") != require_enum(
            second, CLASSIFICATIONS, path + "/classification"
        ):
            fail(
                pc.ISSUE_MAPPING_CONFLICT,
                path,
                "category and classification disagree",
            )
        return first
    if first is not None:
        return require_enum(first, CLASSIFICATIONS, path + "/category")
    if second is not None:
        return require_enum(second, CLASSIFICATIONS, path + "/classification")
    return None


def _optional_abnormal(obj, path):
    if "abnormalDirection" not in obj:
        return None
    value = obj["abnormalDirection"]
    if value is None:
        return None
    return require_enum(value, ABNORMAL_MODES, path + "/abnormalDirection")


# ---------------------------------------------------------------------------
# Batch document
# ---------------------------------------------------------------------------


def _parse_policy(obj, path):
    require_object(obj, path)
    check_fields(obj, ("scale", "rounding"), path)
    return {
        "scale": require_int(obj["scale"], path + "/scale", minimum=0, maximum=64),
        "rounding": require_enum(
            obj["rounding"], ("HALF_UP", "HALF_EVEN"), path + "/rounding"
        ),
    }


def _parse_account_spec(obj, path):
    require_object(obj, path)
    check_fields(obj, ("code",), path, allowed=_ACCOUNT_FIELDS)
    classification = _optional_category(obj, path)
    normal = None
    if "normalDirection" in obj:
        value = obj["normalDirection"]
        normal = (
            None
            if value is None
            else require_enum(value, SIDES, path + "/normalDirection")
        )
    abnormal = _optional_abnormal(obj, path)
    if classification == "balanceSheet":
        # Balance-sheet rows never take a closing entry, so any direction on
        # them is irrelevant.
        normal = None
        abnormal = None
    elif classification is None:
        # Keep explicitly provided direction tokens: a rule-only basis update
        # may change abnormal handling without repeating the category. They are
        # not used for closing until a category exists.
        pass
    else:
        expected = _normal_side(classification)
        if normal is not None and normal != expected:
            fail(
                pc.ISSUE_MAPPING_CONFLICT,
                path + "/normalDirection",
                "the normal direction conflicts with the category",
            )
        normal = expected
    return {
        "code": ids.require_id(obj["code"], path + "/code"),
        "name": (
            require_text(obj["name"], path + "/name")
            if "name" in obj
            else obj["code"]
        ),
        "enabled": (
            require_bool(obj["enabled"], path + "/enabled")
            if "enabled" in obj
            else True
        ),
        "postable": (
            require_bool(obj["postable"], path + "/postable")
            if "postable" in obj
            else True
        ),
        "classification": classification,
        "normalDirection": None if classification == "balanceSheet" else normal,
        "abnormalDirection": (
            None if classification == "balanceSheet" else abnormal
        ),
        "source": (
            require_enum(
                obj["source"], ("explicit", "balanceRow"), path + "/source"
            )
            if "source" in obj
            else "legacy"
        ),
        "_provided": frozenset(
            key
            for key in (
                "name",
                "enabled",
                "postable",
                "normalDirection",
                "abnormalDirection",
            )
            if key in obj
        ),
    }


def _clean_account(spec):
    """Strip parser bookkeeping so stored basis records stay plain JSON.

    A ``legacy`` source is expressed as the absence of the field, so reading and
    rewriting an old basis preserves its canonical bytes and digest.
    """
    data = {key: value for key, value in spec.items() if not key.startswith("_")}
    if data.get("source") == "legacy":
        data.pop("source", None)
    return data


def _parse_balance(obj, path):
    require_object(obj, path)
    check_fields(obj, ("accountCode", "side", "amount"), path, allowed=_BALANCE_FIELDS)
    parse_amount_text(obj["amount"], path + "/amount")
    return {
        "accountCode": ids.require_id(obj["accountCode"], path + "/accountCode"),
        "side": require_enum(obj["side"], SIDES, path + "/side"),
        "amount": obj["amount"],
        "category": _optional_category(obj, path),
    }


@dataclass(frozen=True)
class BatchDocument:
    company_id: str
    ledger_id: str
    currency: str
    period_id: str
    policy: object
    profit_account_code: object
    accounts: tuple
    balances: tuple
    accounts_complete: bool
    period_status: str
    effective_period: object


def parse_document(obj, path="/document", require_balances=False):
    require_object(obj, path)
    check_fields(
        obj,
        ("schemaVersion", "companyId", "ledgerId", "currency", "periodId"),
        path,
        allowed=_DOCUMENT_FIELDS,
    )
    if obj["schemaVersion"] != DOCUMENT_VERSION:
        fail(
            E.E_VERSION_UNSUPPORTED,
            path + "/schemaVersion",
            "unsupported batch document schemaVersion",
        )
    period_id = ids.require_id(obj["periodId"], path + "/periodId")
    ids.parse_period(period_id, path + "/periodId")
    accounts = ()
    if "accounts" in obj:
        raw_accounts = require_array(obj["accounts"], path + "/accounts")
        seen = set()
        parsed_accounts = []
        for index, raw in enumerate(raw_accounts):
            item_path = "%s/accounts/%d" % (path, index)
            spec = _parse_account_spec(raw, item_path)
            # Host chart rows are always an explicit configuration source,
            # regardless of any source value supplied in the document.
            spec["source"] = "explicit"
            if spec["code"] in seen:
                fail(
                    E.E_STRUCT_DUPLICATE,
                    item_path + "/code",
                    "duplicate account entry",
                )
            seen.add(spec["code"])
            parsed_accounts.append(spec)
        # Keep the caller's row order so diagnostics point at the original chart
        # row; internal mappings are sorted where they are built.
        accounts = tuple(parsed_accounts)

    balances = ()
    if "balances" in obj:
        raw_balances = require_array(obj["balances"], path + "/balances")
        seen = set()
        parsed_balances = []
        for index, raw in enumerate(raw_balances):
            item_path = "%s/balances/%d" % (path, index)
            row = _parse_balance(raw, item_path)
            if row["accountCode"] in seen:
                fail(
                    E.E_STRUCT_DUPLICATE,
                    item_path + "/accountCode",
                    "duplicate trial-balance account",
                )
            seen.add(row["accountCode"])
            parsed_balances.append(row)
        # Keep the caller's row order: diagnostics must point at the row the
        # host actually supplied, not the position after internal sorting.
        balances = tuple(parsed_balances)

    if require_balances and not balances:
        fail(
            E.E_INPUT_REQUIRED,
            path + "/balances",
            (
                "the current-period trial balance is required; a saved previous "
                "period's balances are never reused"
            ),
        )

    return BatchDocument(
        company_id=ids.require_id(obj["companyId"], path + "/companyId"),
        ledger_id=ids.require_id(obj["ledgerId"], path + "/ledgerId"),
        currency=ids.require_currency(obj["currency"], path + "/currency"),
        period_id=period_id,
        policy=(
            _parse_policy(obj["policy"], path + "/policy")
            if "policy" in obj
            else None
        ),
        profit_account_code=(
            ids.require_id(obj["profitAccountCode"], path + "/profitAccountCode")
            if "profitAccountCode" in obj
            else None
        ),
        accounts=accounts,
        balances=balances,
        accounts_complete=(
            require_bool(obj["accountsComplete"], path + "/accountsComplete")
            if "accountsComplete" in obj
            else True
        ),
        period_status=(
            require_enum(
                obj["periodStatus"], ("open", "closed"), path + "/periodStatus"
            )
            if "periodStatus" in obj
            else "open"
        ),
        effective_period=(
            ids.require_id(obj["effectivePeriod"], path + "/effectivePeriod")
            if "effectivePeriod" in obj
            else None
        ),
    )


# ---------------------------------------------------------------------------
# Basis versions and state
# ---------------------------------------------------------------------------


def _account_spec(
    code,
    name,
    enabled,
    postable,
    classification,
    normal,
    abnormal,
    source="explicit",
):
    return {
        "code": code,
        "name": name,
        "enabled": enabled,
        "postable": postable,
        "classification": classification,
        "normalDirection": None if classification == "balanceSheet" else normal,
        "abnormalDirection": None if classification == "balanceSheet" else abnormal,
        "source": source,
    }


def _account_hints(document):
    """Parsed chart rows, used to keep enabled/postable/name markers even when
    the reliable category is supplied on the balance row instead."""
    return {spec["code"]: spec for spec in document.accounts}


def _balance_row_spec(row, hints):
    spec = _account_spec(
        row["accountCode"],
        row["accountCode"],
        True,
        True,
        row["category"],
        _normal_side(row["category"]),
        None,
        source="balanceRow",
    )
    hint = hints.get(row["accountCode"])
    if hint is not None:
        provided = hint.get("_provided") or frozenset()
        if "name" in provided:
            spec["name"] = hint["name"]
        if "enabled" in provided:
            spec["enabled"] = hint["enabled"]
        if "postable" in provided:
            spec["postable"] = hint["postable"]
    return spec


def _table_add(table, spec, path, tolerate_conflicts=False):
    existing = table.get(spec["code"])
    if existing is not None:
        if spec["classification"] is not None:
            if (
                existing["classification"] is not None
                and existing["classification"] != spec["classification"]
            ):
                if tolerate_conflicts:
                    return
                fail(
                    pc.ISSUE_MAPPING_CONFLICT,
                    path,
                    "the account already has a different category",
                )
            if existing["classification"] is None:
                existing["classification"] = spec["classification"]
                existing["normalDirection"] = spec["normalDirection"]
                existing["abnormalDirection"] = spec["abnormalDirection"]
            if spec.get("source") == "explicit":
                existing["source"] = "explicit"
    else:
        table[spec["code"]] = dict(spec)


def _build_version(
    document, effective_period, strict=True, tolerate_conflicts=False
):
    if document.policy is None:
        fail(
            E.E_INPUT_REQUIRED,
            "/policy",
            "an accounting policy (scale/rounding) is required to save a basis",
        )
    if document.profit_account_code is None:
        fail(
            E.E_INPUT_REQUIRED,
            "/profitAccountCode",
            "the current-year-profit account code is required to save a basis",
        )
    table = {}
    hints = _account_hints(document)
    for index, spec in enumerate(document.accounts):
        cleaned = _clean_account(spec)
        if cleaned["classification"] is None:
            # A chart row without a reliable category is not saved; if the
            # account has a real balance it will be reported as unclassified.
            continue
        _table_add(
            table,
            cleaned,
            "/accounts/%d" % index,
            tolerate_conflicts=tolerate_conflicts,
        )
    for index, row in enumerate(document.balances):
        if row["category"] is None:
            continue
        _table_add(
            table,
            _balance_row_spec(row, hints),
            "/balances/%d" % index,
            tolerate_conflicts=tolerate_conflicts,
        )
    profit_code = document.profit_account_code
    explicit_profit = any(
        spec["code"] == profit_code and spec["classification"] is not None
        for spec in document.accounts
    )
    if not explicit_profit:
        fail(
            pc.ISSUE_PROFIT_ACCOUNT_INVALID,
            "/profitAccountCode",
            (
                "the current-year-profit account must be explicitly configured "
                "with a category in accounts[]; a balance-row category is not "
                "enough to establish the profit account"
            ),
        )
    if profit_code not in table:
        fail(
            pc.ISSUE_PROFIT_ACCOUNT_INVALID,
            "/profitAccountCode",
            (
                "the current-year-profit account is not present in the provided "
                "chart; it is never synthesized"
            ),
        )
    if table[profit_code]["classification"] != "balanceSheet":
        fail(
            pc.ISSUE_MAPPING_CONFLICT,
            "/profitAccountCode",
            "the current-year-profit account cannot be a profit-and-loss account",
        )
    if not table[profit_code].get("enabled", True) or not table[profit_code].get(
        "postable", True
    ):
        fail(
            pc.ISSUE_PROFIT_ACCOUNT_INVALID,
            "/profitAccountCode",
            (
                "the current-year-profit account must be enabled and directly "
                "postable"
            ),
        )
    if table[profit_code].get("source", "legacy") != "explicit":
        fail(
            pc.ISSUE_PROFIT_ACCOUNT_INVALID,
            "/profitAccountCode",
            (
                "the current-year-profit account must come from an explicit "
                "chart configuration, not a balance-row category"
            ),
        )
    if strict and not [code for code in table if code != profit_code]:
        fail(
            ISSUE_CLASSIFICATION_INCOMPLETE,
            "/accounts",
            (
                "no non-zero account has a reliable category; declare account "
                "categories or save a classification basis first"
            ),
        )
    accounts = [table[code] for code in sorted(table)]
    return {
        "effectivePeriod": effective_period,
        "revision": 1,
        "profitAccountCode": profit_code,
        "policy": dict(document.policy),
        "accounts": accounts,
    }


def _validate_version(obj, path):
    require_object(obj, path)
    check_fields(obj, _VERSION_FIELDS, path)
    effective = ids.require_id(obj["effectivePeriod"], path + "/effectivePeriod")
    ids.parse_period(effective, path + "/effectivePeriod")
    profit = ids.require_id(obj["profitAccountCode"], path + "/profitAccountCode")
    policy = _parse_policy(obj["policy"], path + "/policy")
    accounts = []
    seen = set()
    previous = None
    for index, raw in enumerate(require_array(obj["accounts"], path + "/accounts")):
        item_path = "%s/accounts/%d" % (path, index)
        spec = _clean_account(_parse_account_spec(raw, item_path))
        if spec["classification"] is None:
            fail(
                ISSUE_CLASSIFICATION_INCOMPLETE,
                item_path + "/category",
                "a saved account classification must define its category",
            )
        if spec["code"] in seen:
            fail(E.E_STRUCT_DUPLICATE, item_path + "/code", "duplicate account")
        if previous is not None and spec["code"] < previous:
            fail(
                E.E_STRUCT_ORDER,
                item_path + "/code",
                "accounts must be sorted by code ascending",
            )
        seen.add(spec["code"])
        previous = spec["code"]
        accounts.append(spec)
    if not accounts:
        fail(E.E_STRUCT_ORDER, path + "/accounts", "accounts must not be empty")
    if profit not in seen:
        fail(
            pc.ISSUE_PROFIT_ACCOUNT_INVALID,
            path + "/profitAccountCode",
            "the profit account is missing from the saved accounts",
        )
    profit_spec = next(spec for spec in accounts if spec["code"] == profit)
    if profit_spec["classification"] != "balanceSheet":
        fail(
            pc.ISSUE_MAPPING_CONFLICT,
            path + "/profitAccountCode",
            "the saved profit account is not a balance-sheet account",
        )
    if not profit_spec["enabled"] or not profit_spec["postable"]:
        fail(
            pc.ISSUE_PROFIT_ACCOUNT_INVALID,
            path + "/profitAccountCode",
            "the saved profit account is disabled or not directly postable",
        )
    if profit_spec.get("source", "legacy") not in ("explicit", "legacy"):
        fail(
            pc.ISSUE_PROFIT_ACCOUNT_INVALID,
            path + "/profitAccountCode",
            (
                "the saved profit account was derived from a balance-row "
                "category, not an explicit chart configuration"
            ),
        )
    return {
        "effectivePeriod": effective,
        "revision": require_int(obj["revision"], path + "/revision", minimum=1),
        "profitAccountCode": profit,
        "policy": policy,
        "accounts": accounts,
    }


def validate_basis(obj, path="/basis"):
    require_object(obj, path)
    check_fields(obj, _BASIS_FIELDS, path)
    if obj["schemaVersion"] != BASIS_VERSION:
        fail(
            E.E_VERSION_UNSUPPORTED,
            path + "/schemaVersion",
            "unsupported basis schemaVersion",
        )
    require_text(obj["moduleVersion"], path + "/moduleVersion")
    versions = []
    previous = None
    for index, raw in enumerate(require_array(obj["versions"], path + "/versions")):
        version = _validate_version(raw, "%s/versions/%d" % (path, index))
        if previous is not None and version["effectivePeriod"] <= previous:
            fail(
                E.E_STRUCT_ORDER,
                "%s/versions/%d/effectivePeriod" % (path, index),
                "basis versions must have strictly ascending effective periods",
            )
        previous = version["effectivePeriod"]
        versions.append(version)
    if not versions:
        fail(E.E_STRUCT_ORDER, path + "/versions", "versions must not be empty")
    return {
        "schemaVersion": BASIS_VERSION,
        "moduleVersion": obj["moduleVersion"],
        "companyId": ids.require_id(obj["companyId"], path + "/companyId"),
        "ledgerId": ids.require_id(obj["ledgerId"], path + "/ledgerId"),
        "currency": ids.require_currency(obj["currency"], path + "/currency"),
        "versions": versions,
    }


def _basis_from_version(version, company_id, ledger_id, currency):
    return {
        "schemaVersion": BASIS_VERSION,
        "moduleVersion": MODULE_VERSION,
        "companyId": company_id,
        "ledgerId": ledger_id,
        "currency": currency,
        "versions": [version],
    }


def _select_version(basis, period_id):
    candidates = [
        version
        for version in basis["versions"]
        if version["effectivePeriod"] <= period_id
    ]
    if not candidates:
        fail(
            ISSUE_BASIS_NOT_EFFECTIVE,
            "/basis/versions",
            (
                "the saved classification basis does not take effect until after "
                "this period; no saved mapping applies"
            ),
        )
    return max(candidates, key=lambda item: (item["effectivePeriod"], item["revision"]))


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


def resolve_state_root(value):
    if not value:
        fail(E.E_INPUT_REQUIRED, "/state", "an explicit state root is required")
    resolved = os.path.realpath(os.path.abspath(value))
    install = _installation_root()
    if resolved == install or resolved.startswith(install + os.sep):
        fail(
            ISSUE_STATE_LAYOUT,
            "/state",
            (
                "the state root must live outside the skill installation directory; "
                "business memory inside the package would be lost on upgrade"
            ),
        )
    return resolved


def _assert_outside_install(path, label):
    """Reject a path whose physical resolution lands inside the installation."""
    install = _installation_root()
    resolved = os.path.realpath(path)
    if resolved == install or resolved.startswith(install + os.sep):
        fail(
            E.E_IO,
            label,
            (
                "the path resolves inside the skill installation directory; "
                "business memory and outputs must live outside the package"
            ),
        )
    node = resolved
    while node and node != os.path.dirname(node):
        try:
            if os.path.samefile(node, install):
                fail(
                    E.E_IO,
                    label,
                    (
                        "the path resolves inside the skill installation "
                        "directory; business memory and outputs must live "
                        "outside the package"
                    ),
                )
        except OSError:
            pass
        node = os.path.dirname(node)


def _atomic_write(path, data):
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    temp = os.path.join(
        directory,
        ".%s.tmp.%d.%s"
        % (os.path.basename(path), os.getpid(), uuid.uuid4().hex),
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
        except FileNotFoundError:
            pass
        except OSError as cleanup_error:
            fail(
                E.E_IO,
                "/",
                "write failed and the temporary file could not be removed: %s"
                % cleanup_error,
            )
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


try:  # pragma: no cover - fcntl is unavailable on Windows
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None


def _assert_no_case_alias(parent, name, label):
    """Reject only a case spelling that resolves to the same physical path."""
    try:
        entries = os.listdir(parent)
    except OSError:
        return
    if name in entries:
        return
    requested = os.path.join(parent, name)
    if not os.path.exists(requested):
        # On a case-sensitive filesystem a differently-cased sibling is a
        # genuinely independent directory; creating this one is legitimate.
        return
    folded = name.casefold()
    for entry in entries:
        if entry == name or entry.casefold() != folded:
            continue
        try:
            if os.path.samefile(os.path.join(parent, entry), requested):
                fail(
                    ISSUE_STATE_IDENTITY,
                    label,
                    (
                        "a directory with the same id but a different case "
                        "resolves to the same physical path; account set ids "
                        "are case-sensitive"
                    ),
                )
        except OSError:
            continue


class StateStore(object):
    """One account set's profit-close memory under an explicit root."""

    def __init__(self, root, company_id, ledger_id, currency=None):
        self.root = resolve_state_root(root)
        self.company_id = ids.require_id(company_id, "/companyId")
        self.ledger_id = ids.require_id(ledger_id, "/ledgerId")
        self.currency = (
            None if currency is None else ids.require_currency(currency, "/currency")
        )
        _assert_no_case_alias(self.root, self.company_id, "/state")
        expected_company = os.path.join(self.root, self.company_id)
        _assert_no_case_alias(expected_company, self.ledger_id, "/state")
        expected_ledger = os.path.join(expected_company, self.ledger_id)
        self.directory = os.path.join(expected_ledger, STATE_DIRNAME)
        for level in (expected_company, expected_ledger, self.directory):
            if os.path.realpath(level) != level:
                fail(
                    ISSUE_STATE_LAYOUT,
                    "/state",
                    (
                        "the state path chain contains a symbolic link or "
                        "escapes the current account set"
                    ),
                )
        _assert_outside_install(self.directory, "/state")
        self.basis_path = os.path.join(self.directory, BASIS_NAME)
        self.lock_path = os.path.join(self.directory, ".lock")
        self._assert_member(
            os.path.join(self.directory, RUNS_DIRNAME), RUNS_DIRNAME, "/runs"
        )

    def _assert_member(self, path, relative, label="/state"):
        expected = os.path.join(self.directory, relative)
        if os.path.realpath(path) != expected:
            fail(
                ISSUE_STATE_LAYOUT,
                label,
                (
                    "the state path resolves outside this account set's "
                    "directory (symbolic link or cross-ledger redirect)"
                ),
            )
        _assert_outside_install(path, label)

    @contextlib.contextmanager
    def lock(self, timeout=30.0):
        self._assert_member(self.lock_path, ".lock")
        os.makedirs(self.directory, exist_ok=True)
        if fcntl is not None:
            try:
                handle = open(self.lock_path, "a+b")
            except OSError:
                fail(E.E_IO, "/state", "the state lock file could not be opened")
            deadline = _now() + timeout
            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if _now() >= deadline:
                        handle.close()
                        fail(
                            ISSUE_STATE_LOCK,
                            "/state",
                            "another writer holds the account-set lock; retry later",
                        )
                    _sleep()
            try:
                yield
            finally:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                finally:
                    handle.close()
            return
        with _fallback_lock_file(
            self.lock_path, ISSUE_STATE_LOCK, "/state", timeout
        ):
            yield

    def read_basis(self):
        self._assert_member(self.basis_path, BASIS_NAME, "/basis")
        if not os.path.isfile(self.basis_path):
            return None
        basis = validate_basis(_safe_load_json(self.basis_path))
        if basis["companyId"] != self.company_id or basis["ledgerId"] != self.ledger_id:
            fail(
                ISSUE_STATE_IDENTITY,
                "/basis",
                "the stored basis belongs to another company or ledger",
            )
        if self.currency is not None and basis["currency"] != self.currency:
            fail(ISSUE_STATE_IDENTITY, "/basis/currency", "the stored currency differs")
        return basis

    def write_basis(self, basis):
        self._assert_member(self.basis_path, BASIS_NAME, "/basis")
        data = canonical_bytes(basis) + b"\n"
        if os.path.isfile(self.basis_path):
            with open(self.basis_path, "rb") as handle:
                if handle.read() == data:
                    return False
        _atomic_write(self.basis_path, data)
        return True

    def run_path(self, period_id):
        relative = os.path.join(RUNS_DIRNAME, period_id + ".json")
        path = os.path.join(self.directory, relative)
        self._assert_member(path, relative, "/runs")
        return path

    def assert_run_identity(self, period_id):
        path = self.run_path(period_id)
        if not os.path.isfile(path):
            return
        try:
            existing = _safe_load_json(path)
        except EfsError:
            raise
        except (OSError, ValueError):
            fail(
                E.E_IO,
                "/runs",
                "the existing archive is not valid JSON; refusing to overwrite it",
            )
        if not isinstance(existing, dict):
            fail(
                E.E_IO,
                "/runs",
                "the existing archive is not a JSON object; refusing to overwrite it",
            )
        identity_mismatch = (
            existing.get("companyId") != self.company_id
            or existing.get("ledgerId") != self.ledger_id
            or existing.get("periodId") != period_id
        )
        # A missing or null currency is not a wildcard: an archive without a
        # verifiable currency cannot be proven to belong to this request.
        if existing.get("currency") != self.currency:
            identity_mismatch = True
        if identity_mismatch:
            fail(
                ISSUE_STATE_IDENTITY,
                "/runs",
                (
                    "the existing archive belongs to a different account set "
                    "or currency; refusing to overwrite it"
                ),
            )

    def write_run(self, result):
        data = canonical_bytes(result) + b"\n"
        path = self.run_path(result["periodId"])
        self.assert_run_identity(result["periodId"])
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
        return _safe_load_json(path)

    def period_has_run(self, period_id):
        return os.path.isfile(self.run_path(period_id))

    def has_run_since(self, period_id):
        """True when any archived result at or after ``period_id`` exists.

        A basis version is used by every later month until a newer version
        takes over, so replacing it in place would change already-archived
        results. Checking only the exact effective month is not enough.
        """
        runs_dir = os.path.join(self.directory, RUNS_DIRNAME)
        if not os.path.isdir(runs_dir):
            return False
        for name in os.listdir(runs_dir):
            if name.endswith(".json") and name[:-5] >= period_id:
                return True
        return False

    def show(self):
        basis = self.read_basis()
        if basis is None:
            fail(
                ISSUE_BASIS_MISSING,
                "/basis",
                "no saved basis exists for this company and ledger",
            )
        latest = basis["versions"][-1]
        versions = [
            {
                "effectivePeriod": version["effectivePeriod"],
                "revision": version["revision"],
                "profitAccountCode": version["profitAccountCode"],
                "accountCount": len(version["accounts"]),
            }
            for version in basis["versions"]
        ]
        return {
            "schemaVersion": SUMMARY_VERSION,
            "moduleVersion": basis["moduleVersion"],
            "companyId": basis["companyId"],
            "ledgerId": basis["ledgerId"],
            "currency": basis["currency"],
            "profitAccountCode": latest["profitAccountCode"],
            "policy": latest["policy"],
            "latestEffectivePeriod": latest["effectivePeriod"],
            "versionCount": len(basis["versions"]),
            "versions": versions,
            "accounts": latest["accounts"],
        }


def _now():
    import time

    return time.time()


def _sleep():
    import time

    time.sleep(0.05)


def _process_alive(pid):
    if type(pid) is not int or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True
    return True


def _kernel_lock_acquire(handle, timeout, code, path):
    import ctypes

    try:
        libc = ctypes.CDLL(None, use_errno=True)
    except OSError:
        libc = None
    if libc is not None and hasattr(libc, "flock"):
        deadline = _now() + timeout
        while True:
            if libc.flock(handle.fileno(), 2 | 4) == 0:  # LOCK_EX | LOCK_NB
                return "flock"
            errno = ctypes.get_errno()
            if errno not in (11, 13, 26, 35):
                fail(E.E_IO, path, "the platform file lock failed")
            if _now() >= deadline:
                fail(code, path, "another writer holds the lock; retry later")
            _sleep()
    try:
        import msvcrt
    except ImportError:
        fail(
            E.E_IO,
            path,
            "no safe file locking primitive is available on this platform",
        )
    deadline = _now() + timeout
    while True:
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return "msvcrt"
        except OSError:
            if _now() >= deadline:
                fail(code, path, "another writer holds the lock; retry later")
            _sleep()


def _kernel_lock_release(handle, kind):
    if kind == "flock":
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        libc.flock(handle.fileno(), 8)  # LOCK_UN
    else:
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


@contextlib.contextmanager
def _fallback_lock_file(path, code, path_label, timeout=30.0):
    """Kernel advisory lock used when Python's ``fcntl`` is unavailable.

    The kernel releases the lock automatically when the process exits, so there
    is no user-space stale-lock recovery window at all.
    """
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    try:
        handle = open(path, "a+b")
    except OSError:
        fail(E.E_IO, path_label, "the lock file could not be opened")
    try:
        kind = _kernel_lock_acquire(handle, timeout, code, path_label)
    except BaseException:
        handle.close()
        raise
    try:
        yield
    finally:
        try:
            _kernel_lock_release(handle, kind)
        finally:
            handle.close()


# ---------------------------------------------------------------------------
# Context construction
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BatchSource:
    """Minimal source identity for the shared core; no governance materials."""

    source_system: str
    source_id: str
    chart_id: str
    chart_revision: int
    trial_balance_sha256: str
    balances: tuple


def _accounts_map(version):
    return {spec["code"]: spec for spec in version["accounts"]}


def _known_pl_accounts(version, document):
    """Known profit-and-loss accounts for this run.

    Combines the saved version (when present), the explicitly classified
    accounts in this document, and reliable balance-row categories. A saved
    basis alone is not enough: a new chart row in the same document can also
    declare a P&L account that must appear in the trial balance.
    """
    table = {}
    if version is not None:
        for spec in version["accounts"]:
            if spec["classification"] in ("revenue", "expense"):
                table[spec["code"]] = dict(spec)
    for spec in document.accounts:
        if spec["classification"] in ("revenue", "expense"):
            table[spec["code"]] = _clean_account(spec)
    for row in document.balances:
        if row["category"] not in ("revenue", "expense"):
            continue
        if row["accountCode"] not in table:
            table[row["accountCode"]] = _account_spec(
                row["accountCode"],
                row["accountCode"],
                True,
                True,
                row["category"],
                _normal_side(row["category"]),
                None,
            )
    return [table[code] for code in sorted(table)]


def _build_contexts(document, version, period_id, trial_balance_digest, balances):
    accounts = version["accounts"]
    binding = WorkspaceBinding(
        document.company_id, document.ledger_id, document.currency
    )
    company = Company(
        document.company_id,
        document.ledger_id,
        "损益结转批量账套 %s" % document.company_id,
        document.currency,
    )
    first, last = ids.month_bounds(period_id)
    policy = AccountingPolicy(
        document.company_id,
        document.ledger_id,
        "batch",
        1,
        first,
        last,
        version["policy"]["scale"],
        version["policy"]["rounding"],
    )
    period = AccountingPeriod(
        document.company_id,
        document.ledger_id,
        period_id,
        first,
        last,
        document.period_status,
    )
    chart = ChartOfAccounts.from_mapping(
        {
            "schemaVersion": "efs/chart-of-accounts/v1",
            "companyId": document.company_id,
            "ledgerId": document.ledger_id,
            "chartId": "main",
            "revision": version["revision"],
            "periodId": period_id,
            "accounts": [
                {
                    "code": spec["code"],
                    "name": spec["name"],
                    "enabled": spec["enabled"],
                    "postable": spec["postable"],
                }
                for spec in accounts
            ],
        }
    )
    pc_balances = tuple(
        pc.Balance(row["accountCode"], row["side"], row["amountText"])
        for row in balances
    )
    source = BatchSource(
        source_system=pc.MODULE,
        source_id=pc.canonical_source_id(period_id),
        chart_id="main",
        chart_revision=version["revision"],
        trial_balance_sha256=trial_balance_digest,
        balances=pc_balances,
    )
    classification_id = "pcb-" + sha256_hex(version)[:24]
    classification = pc.ProfitCloseClassification.from_mapping(
        {
            "schemaVersion": pc.CLASSIFICATION_VERSION,
            "classificationId": classification_id,
            "companyId": document.company_id,
            "ledgerId": document.ledger_id,
            "chartId": "main",
            "chartRevision": version["revision"],
            "periodId": period_id,
            "profitAccountCode": version["profitAccountCode"],
            "accounts": [
                _classification_account(spec) for spec in accounts
            ],
        }
    )
    business = pc.business_of(binding, period, source)
    return binding, company, policy, chart, period, source, classification, business


def _classification_account(spec):
    data = {"code": spec["code"], "classification": spec["classification"]}
    if spec["normalDirection"] is not None:
        data["normalDirection"] = spec["normalDirection"]
    if spec["abnormalDirection"] is not None:
        data["abnormalDirection"] = spec["abnormalDirection"]
    return data


# ---------------------------------------------------------------------------
# Plan (validation before the shared computation)
# ---------------------------------------------------------------------------


def _normalise_balances(document, scale, rounding):
    rows = []
    issues = []
    for index, balance in enumerate(document.balances):
        path = "/document/balances/%d/amount" % index
        if fraction_digits(balance["amount"]) > scale:
            issues.append(
                _issue(
                    pc.ISSUE_ROUNDING_REQUIRED,
                    path,
                    (
                        "the balance has more fractional digits than the policy "
                        "scale; do not silently round it"
                    ),
                    account_code=balance["accountCode"],
                )
            )
            continue
        raw = parse_amount_text(balance["amount"], path)
        quantized = quantize_amount(raw, scale, rounding, path)
        if quantized != raw or rounding_delta(quantized, raw) != "0":
            issues.append(
                _issue(
                    pc.ISSUE_ROUNDING_REQUIRED,
                    path,
                    "the current-period balance is not exact at the policy scale",
                    account_code=balance["accountCode"],
                )
            )
            continue
        rows.append(
            {
                "accountCode": balance["accountCode"],
                "side": balance["side"],
                "amountText": format_amount(quantized, scale),
                "amount": quantized,
                "category": balance["category"],
                "index": index,
            }
        )
    return rows, issues


def _trial_balance_totals(rows):
    debits = [
        row["amount"]
        for row in rows
        if row["side"] == "debit" and row["amount"] != 0
    ]
    credits = [
        row["amount"]
        for row in rows
        if row["side"] == "credit" and row["amount"] != 0
    ]
    return sum_decimals(debits), sum_decimals(credits)


def _conflict_issues(document, accounts):
    issues = []
    unclassified = []
    for index, spec in enumerate(document.accounts):
        existing = accounts.get(spec["code"])
        if existing is None:
            continue
        path = "/document/accounts/%d" % index
        if (
            spec["classification"] is not None
            and spec["classification"] != existing["classification"]
        ):
            message = "the input category conflicts with the saved classification"
            issues.append(
                _issue(
                    pc.ISSUE_MAPPING_CONFLICT,
                    path,
                    message,
                    account_code=spec["code"],
                )
            )
            unclassified.append(
                {
                    "accountCode": spec["code"],
                    "issueCode": pc.ISSUE_MAPPING_CONFLICT,
                    "message": message,
                }
            )
        if existing["enabled"] and not spec["enabled"]:
            issues.append(
                _issue(
                    pc.ISSUE_ACCOUNT_DISABLED,
                    path + "/enabled",
                    "the account is declared disabled for this period",
                    account_code=spec["code"],
                )
            )
        if existing["postable"] and not spec["postable"]:
            issues.append(
                _issue(
                    pc.ISSUE_ACCOUNT_NOT_POSTABLE,
                    path + "/postable",
                    "the account is declared not directly postable for this period",
                    account_code=spec["code"],
                )
            )
    return issues, unclassified


def _nonzero_amount_text(text):
    cleaned = text.replace("-", "").replace(".", "").replace("+", "")
    return any(digit != "0" for digit in cleaned)


def _plan(document, version, rows, precision_issues, known_pl_accounts=None):
    accounts = _accounts_map(version)
    issues = list(precision_issues)
    unclassified = []
    warnings = []

    if document.period_status != "open":
        issues.append(
            _issue(
                E.E_PERIOD_CLOSED,
                "/document/periodStatus",
                "the accounting period is declared closed",
            )
        )

    conflict_issues, conflict_unclassified = _conflict_issues(document, accounts)
    issues.extend(conflict_issues)
    for item in conflict_unclassified:
        _note_unclassified(
            unclassified, item["accountCode"], item["issueCode"], item["message"]
        )

    # A category written on a balance row must agree with the classification
    # already determined for that account (saved mapping or explicit chart).
    for index, row in enumerate(document.balances):
        if row["category"] is None:
            continue
        spec = accounts.get(row["accountCode"])
        if (
            spec is not None
            and spec["classification"] is not None
            and spec["classification"] != row["category"]
        ):
            message = (
                "the balance-row category conflicts with the determined "
                "classification"
            )
            issues.append(
                _issue(
                    pc.ISSUE_MAPPING_CONFLICT,
                    "/document/balances/%d/category" % index,
                    message,
                    account_code=row["accountCode"],
                )
            )
            _note_unclassified(
                unclassified, row["accountCode"], pc.ISSUE_MAPPING_CONFLICT, message
            )

    listed = {balance["accountCode"] for balance in document.balances}
    valid_indices = {row["index"] for row in rows}
    for index, balance in enumerate(document.balances):
        if index in valid_indices:
            continue
        if not _nonzero_amount_text(balance["amount"]):
            continue
        spec = accounts.get(balance["accountCode"])
        if spec is None:
            message = "a non-zero account has no reliable classification"
            issues.append(
                _issue(
                    pc.ISSUE_CLASSIFICATION_MISSING,
                    "/document/balances/%d/accountCode" % index,
                    message,
                    account_code=balance["accountCode"],
                )
            )
            _note_unclassified(
                unclassified,
                balance["accountCode"],
                pc.ISSUE_CLASSIFICATION_MISSING,
                message,
            )
        elif spec["classification"] is None:
            message = "a non-zero account has no reliable classification"
            issues.append(
                _issue(
                    pc.ISSUE_CLASSIFICATION_INCOMPLETE,
                    "/document/balances/%d/accountCode" % index,
                    message,
                    account_code=balance["accountCode"],
                )
            )
            _note_unclassified(
                unclassified,
                balance["accountCode"],
                ISSUE_CLASSIFICATION_INCOMPLETE,
                message,
            )
    for row in rows:
        spec = accounts.get(row["accountCode"])
        path = "/document/balances/%d" % row["index"]
        nonzero = row["amount"] != 0
        if spec is None:
            if nonzero:
                message = "a non-zero account has no reliable classification"
                issues.append(
                    _issue(
                        pc.ISSUE_CLASSIFICATION_MISSING,
                        path + "/accountCode",
                        message,
                        account_code=row["accountCode"],
                    )
                )
                _note_unclassified(
                    unclassified,
                    row["accountCode"],
                    pc.ISSUE_CLASSIFICATION_MISSING,
                    message,
                )
            continue
        if spec["classification"] is None:
            if nonzero:
                message = "a non-zero account has no reliable classification"
                issues.append(
                    _issue(
                        pc.ISSUE_CLASSIFICATION_INCOMPLETE,
                        path + "/accountCode",
                        message,
                        account_code=row["accountCode"],
                    )
                )
                _note_unclassified(
                    unclassified,
                    row["accountCode"],
                    ISSUE_CLASSIFICATION_INCOMPLETE,
                    message,
                )
            continue
        # Even a balance-sheet account must not carry a real balance when it is
        # disabled or not directly postable; it is part of the current table.
        if nonzero and not spec["enabled"]:
            issues.append(
                _issue(
                    pc.ISSUE_ACCOUNT_DISABLED,
                    path + "/accountCode",
                    "the account is disabled in the saved chart",
                    account_code=row["accountCode"],
                )
            )
        if nonzero and not spec["postable"]:
            issues.append(
                _issue(
                    pc.ISSUE_ACCOUNT_NOT_POSTABLE,
                    path + "/accountCode",
                    "the account is not directly postable in the saved chart",
                    account_code=row["accountCode"],
                )
            )
        if spec["classification"] == "balanceSheet" or not nonzero:
            continue
        expected = _normal_side(spec["classification"])
        if row["side"] != expected:
            mode = spec["abnormalDirection"]
            if mode is None:
                issues.append(
                    _issue(
                        pc.ISSUE_ABNORMAL_UNDEFINED,
                        path + "/side",
                        "an abnormal balance direction has no explicit handling",
                        account_code=row["accountCode"],
                    )
                )
            elif mode == "block":
                issues.append(
                    _issue(
                        pc.ISSUE_ABNORMAL_BLOCKED,
                        path + "/side",
                        "an abnormal balance direction is explicitly blocked",
                        account_code=row["accountCode"],
                    )
                )
            else:
                warnings.append(
                    "科目 %s 余额方向异常（%s），按已保存规则镜像结转"
                    % (row["accountCode"], row["side"])
                )

    profit_code = version["profitAccountCode"]
    profit_spec = accounts.get(profit_code)
    if profit_spec is None:
        issues.append(
            _issue(
                pc.ISSUE_PROFIT_ACCOUNT_INVALID,
                "/document/profitAccountCode",
                "the current-year-profit account is not in the saved chart",
                account_code=profit_code,
            )
        )
    elif profit_spec["classification"] != "balanceSheet":
        issues.append(
            _issue(
                pc.ISSUE_MAPPING_CONFLICT,
                "/document/profitAccountCode",
                "the current-year-profit account is classified as a profit-and-loss account",
                account_code=profit_code,
            )
        )
    elif not profit_spec["enabled"] or not profit_spec["postable"]:
        issues.append(
            _issue(
                pc.ISSUE_PROFIT_ACCOUNT_INVALID,
                "/document/profitAccountCode",
                "the current-year-profit account is disabled or not directly postable",
                account_code=profit_code,
            )
        )

    # A saved profit-and-loss account that is completely absent from this
    # period's trial balance may be an omission; block rather than silently
    # shrinking the closed profit. A zero-amount row still counts as present.
    if known_pl_accounts:
        missing_saved = [
            spec for spec in known_pl_accounts if spec["code"] not in listed
        ]
        for spec in missing_saved:
            _note_unclassified(
                unclassified,
                spec["code"],
                ISSUE_CLASSIFICATION_INCOMPLETE,
                (
                    "the saved profit-and-loss account does not appear in this "
                    "period's trial balance; it may be omitted"
                ),
            )
        if missing_saved:
            issues.append(
                _issue(
                    ISSUE_CLASSIFICATION_INCOMPLETE,
                    "/document/balances",
                    (
                        "saved profit-and-loss accounts are absent from this "
                        "period's trial balance; the table may be incomplete"
                    ),
                )
            )

    if not document.accounts_complete:
        message = (
            "the document declares the account coverage incomplete; profit-and-loss "
            "accounts may be missing"
        )
        issues.append(
            _issue(ISSUE_CLASSIFICATION_INCOMPLETE, "/document/accountsComplete", message)
        )
        missing = [
            spec
            for spec in version["accounts"]
            if spec["classification"] in ("revenue", "expense")
            and spec["code"] not in listed
        ]
        for spec in missing:
            _note_unclassified(
                unclassified,
                spec["code"],
                ISSUE_CLASSIFICATION_INCOMPLETE,
                (
                    "the profit-and-loss account does not appear in this "
                    "period's trial balance; it may be omitted"
                ),
            )

    return issues, unclassified, warnings


# ---------------------------------------------------------------------------
# Result and outputs
# ---------------------------------------------------------------------------


def _voucher_status(issues, details):
    if issues:
        codes = {issue["code"] for issue in issues}
        if codes & _CLASSIFICATION_ISSUES:
            return "classification_incomplete"
        return "blocked"
    if not details:
        return "no_profit_accounts"
    return "candidate"


def _build_result(
    document,
    version,
    basis_info,
    execution_id,
    status,
    voucher_status,
    details,
    totals,
    unclassified,
    issues,
    warnings,
    vouchers,
    trial,
    counts,
):
    return {
        "schemaVersion": RESULT_VERSION,
        "module": MODULE,
        "moduleVersion": MODULE_VERSION,
        "companyId": document.company_id,
        "ledgerId": document.ledger_id,
        "currency": document.currency,
        "periodId": document.period_id,
        "executionId": execution_id,
        "basis": basis_info,
        "policy": dict(version["policy"]),
        "profitAccountCode": version["profitAccountCode"],
        "status": status,
        "voucherStatus": voucher_status,
        "posted": False,
        "trialBalance": trial,
        "details": details,
        "totals": totals,
        "unclassifiedAccounts": unclassified,
        "blockingIssues": issues,
        "warnings": warnings,
        "candidateVouchers": vouchers,
        "counts": counts,
    }


def _details_from_lines(lines, accounts):
    details = []
    for line in lines:
        spec = accounts.get(line.account_code)
        details.append(
            {
                "accountCode": line.account_code,
                "accountName": spec["name"] if spec is not None else line.account_code,
                "classification": line.classification,
                "normalDirection": line.normal_direction,
                "balanceSide": line.balance_side,
                "balanceAmount": line.balance_amount,
                "abnormal": line.abnormal,
                "abnormalDirection": line.abnormal_direction,
                "closingEntrySide": line.closing_entry_side,
                "profitEntrySide": line.profit_entry_side,
                "closingAmount": line.closing_amount,
                "resultingBalance": line.resulting_balance,
                "status": "closed",
            }
        )
    return details


def _aggregate_entries(lines, profit_code):
    buckets = {}
    for line in lines:
        amount = parse_amount_text(line.closing_amount, "/closingAmount")
        key = (line.account_code, line.closing_entry_side)
        buckets.setdefault(key, []).append(amount)
        key = (profit_code, line.profit_entry_side)
        buckets.setdefault(key, []).append(amount)
    ordered = []
    side_rank = {"debit": 0, "credit": 1}
    for (code, side) in sorted(
        buckets, key=lambda item: (item[0], side_rank[item[1]])
    ):
        # efs_core.sum_decimals derives an exact local precision; using the
        # process-wide Decimal context would round wide-scale amounts.
        amount = sum_decimals(buckets[(code, side)], "/closingAmount")
        if amount == 0:
            continue
        ordered.append((code, side, amount))
    return ordered


def _aggregate_vouchers(
    lines,
    version,
    document,
    binding,
    company,
    policy,
    chart,
    period,
    source,
    business,
    execution_id,
    voucher_date,
):
    scale = version["policy"]["scale"]
    profit_code = version["profitAccountCode"]
    vouchers = []
    for classification in ("revenue", "expense"):
        selected = [line for line in lines if line.classification == classification]
        if not selected:
            continue
        entries = [
            Entry(code, side, format_amount(amount, scale))
            for code, side, amount in _aggregate_entries(selected, profit_code)
        ]
        summary = "%s %s类损益结转" % (
            document.period_id,
            "收入" if classification == "revenue" else "费用",
        )
        voucher = build_candidate_voucher(
            binding.company_id,
            binding.ledger_id,
            period.period_id,
            voucher_date,
            company.currency,
            MODULE,
            source.source_system,
            source.source_id,
            business,
            execution_id,
            classification,
            summary,
            entries,
        )
        validate_voucher_against_context(
            voucher,
            binding,
            company,
            policy,
            chart,
            period,
            business,
            expected_execution_id=execution_id,
            require_open=True,
            expected_module=MODULE,
            expected_source_system=source.source_system,
            expected_source_id=source.source_id,
        )
        vouchers.append(voucher)
    return vouchers


def _voucher_payload(voucher):
    """Batch candidate object with its own contract version and posted=false.

    It is *not* an ``efs/voucher/v1`` object: it intentionally carries the
    batch-only ``posted`` field, so it uses the batch voucher schema identifier
    instead of claiming the frozen contract that would reject it.
    """
    data = voucher.to_dict()
    data["schemaVersion"] = BATCH_VOUCHER_VERSION
    data["posted"] = False
    return data


def _compute(document, version, basis_info, known_pl_accounts=None):
    scale = version["policy"]["scale"]
    rounding = version["policy"]["rounding"]
    rows, precision_issues = _normalise_balances(document, scale, rounding)
    trial_debit, trial_credit = _trial_balance_totals(rows)
    ordered_rows = sorted(rows, key=lambda row: row["accountCode"])
    trial = {
        "digest": sha256_hex(
            [
                {
                    "accountCode": row["accountCode"],
                    "side": row["side"],
                    "amount": row["amountText"],
                }
                for row in ordered_rows
            ]
        ),
        "suppliedRows": len(document.balances),
        "debitTotal": pc._format_signed(trial_debit, scale),
        "creditTotal": pc._format_signed(trial_credit, scale),
        "balanced": trial_debit == trial_credit,
    }
    issues, unclassified, warnings = _plan(
        document,
        version,
        rows,
        precision_issues,
        known_pl_accounts=known_pl_accounts,
    )
    if not any(row["amount"] != 0 for row in rows):
        warnings.append("本期余额表没有非零余额，不生成零额分录或空凭证")

    accounts = _accounts_map(version)
    execution_id = _deterministic_uuid(
        "profit-close-batch",
        document.company_id,
        document.ledger_id,
        document.currency,
        document.period_id,
        trial["digest"],
        sha256_hex(version),
    )

    if issues:
        voucher_status = _voucher_status(issues, [])
        totals = {
            "revenueTotal": _zero_text(scale),
            "expenseTotal": _zero_text(scale),
            "profitNetChange": _zero_text(scale),
            "totalDebit": _zero_text(scale),
            "totalCredit": _zero_text(scale),
            "balanced": False,
            "accountCount": 0,
        }
        counts = {
            "balanceRows": len(document.balances),
            "nonZeroRows": sum(1 for row in rows if row["amount"] != 0),
            "closedAccounts": 0,
            "revenueAccounts": 0,
            "expenseAccounts": 0,
            "vouchers": 0,
        }
        return _build_result(
            document,
            version,
            basis_info,
            execution_id,
            "blocked",
            voucher_status,
            [],
            totals,
            unclassified,
            issues,
            warnings,
            [],
            trial,
            counts,
        )

    non_zero = [row for row in ordered_rows if row["amount"] != 0]
    try:
        binding, company, policy, chart, period, source, classification, business = (
            _build_contexts(
                document, version, document.period_id, trial["digest"], non_zero
            )
        )
        voucher_date = period.end_date.isoformat()
        _details, _per_account, verification = pc.compute_closing(
            binding,
            company,
            policy,
            chart,
            period,
            source,
            classification,
            business,
            execution_id,
            MODULE_VERSION,
            voucher_date,
        )
    except EfsError as error:
        issues = [
            _issue(error.code, pc._mer._issue_path(error.path), error.message)
        ]
        voucher_status = _voucher_status(issues, [])
        totals = {
            "revenueTotal": _zero_text(scale),
            "expenseTotal": _zero_text(scale),
            "profitNetChange": _zero_text(scale),
            "totalDebit": _zero_text(scale),
            "totalCredit": _zero_text(scale),
            "balanced": False,
            "accountCount": 0,
        }
        counts = {
            "balanceRows": len(document.balances),
            "nonZeroRows": len(non_zero),
            "closedAccounts": 0,
            "revenueAccounts": 0,
            "expenseAccounts": 0,
            "vouchers": 0,
        }
        return _build_result(
            document,
            version,
            basis_info,
            execution_id,
            "blocked",
            voucher_status,
            [],
            totals,
            unclassified,
            issues,
            warnings,
            [],
            trial,
            counts,
        )

    lines = list(verification.lines)
    details = _details_from_lines(lines, accounts)
    vouchers = _aggregate_vouchers(
        lines,
        version,
        document,
        binding,
        company,
        policy,
        chart,
        period,
        source,
        business,
        execution_id,
        voucher_date,
    )
    revenue_total = sum_decimals(
        [
            parse_amount_text(line.balance_amount, "/balanceAmount")
            for line in lines
            if line.classification == "revenue"
        ]
    )
    expense_total = sum_decimals(
        [
            parse_amount_text(line.balance_amount, "/balanceAmount")
            for line in lines
            if line.classification == "expense"
        ]
    )
    totals = {
        "revenueTotal": pc._format_signed(revenue_total, scale),
        "expenseTotal": pc._format_signed(expense_total, scale),
        "profitNetChange": verification.profit_net_change,
        "totalDebit": verification.total_debit,
        "totalCredit": verification.total_credit,
        "balanced": verification.balanced,
        "accountCount": len(lines),
    }
    counts = {
        "balanceRows": len(document.balances),
        "nonZeroRows": len(non_zero),
        "closedAccounts": len(lines),
        "revenueAccounts": sum(
            1 for line in lines if line.classification == "revenue"
        ),
        "expenseAccounts": sum(
            1 for line in lines if line.classification == "expense"
        ),
        "vouchers": len(vouchers),
    }
    return _build_result(
        document,
        version,
        basis_info,
        execution_id,
        "computed",
        _voucher_status([], details),
        details,
        totals,
        [],
        [],
        warnings,
        [_voucher_payload(voucher) for voucher in vouchers],
        trial,
        counts,
    )


def _write_json(path, obj):
    text = json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
    # Atomic replace keeps a concurrent reader from seeing a partial result.
    _atomic_write(path, text.encode("utf-8"))


def _summary_markdown(result):
    lines = []
    lines.append("# 损益结转计算结果（建议凭证，未入账）")
    lines.append("")
    lines.append("| 项目 | 值 |")
    lines.append("|---|---|")
    lines.append(
        "| 账套 | %s / %s |" % (result["companyId"], result["ledgerId"])
    )
    lines.append("| 币种 | %s |" % result["currency"])
    lines.append("| 期间 | %s |" % result["periodId"])
    lines.append(
        "| 分类依据 | %s（生效期 %s，版本 %s） |"
        % (
            result["basis"]["source"],
            result["basis"]["effectivePeriod"],
            result["basis"]["revision"],
        )
    )
    lines.append("| 本年利润科目 | %s |" % result["profitAccountCode"])
    lines.append("| 状态 | %s |" % result["status"])
    lines.append("| 凭证状态 | %s |" % result["voucherStatus"])
    lines.append("| 是否入账 | 否（posted=false） |")
    lines.append("")
    totals = result["totals"]
    lines.append("## 汇总")
    lines.append("")
    lines.append("| 项目 | 金额 |")
    lines.append("|---|---|")
    lines.append("| 收入合计 | %s |" % totals["revenueTotal"])
    lines.append("| 费用合计 | %s |" % totals["expenseTotal"])
    lines.append("| 利润净变动（贷方为正） | %s |" % totals["profitNetChange"])
    lines.append("| 借方合计 | %s |" % totals["totalDebit"])
    lines.append("| 贷方合计 | %s |" % totals["totalCredit"])
    lines.append("| 借贷平衡 | %s |" % ("是" if totals["balanced"] else "否"))
    lines.append("")

    for classification, title in (("revenue", "收入类"), ("expense", "费用类")):
        selected = [
            detail
            for detail in result["details"]
            if detail["classification"] == classification
        ]
        lines.append("## %s结转明细" % title)
        lines.append("")
        if not selected:
            lines.append("本期无%s结转。" % title)
            lines.append("")
            continue
        lines.append(
            "| 科目 | 名称 | 余额方向 | 余额 | 结转分录方向 | 结转金额 | 异常 |"
        )
        lines.append("|---|---|---|---|---|---|---|")
        for detail in selected:
            lines.append(
                "| %s | %s | %s | %s | %s | %s | %s |"
                % (
                    detail["accountCode"],
                    detail["accountName"],
                    detail["balanceSide"],
                    detail["balanceAmount"],
                    detail["closingEntrySide"],
                    detail["closingAmount"],
                    "是" if detail["abnormal"] else "否",
                )
            )
        lines.append("")

    lines.append("## 建议凭证")
    lines.append("")
    if not result["candidateVouchers"]:
        lines.append("无建议凭证（candidateVouchers 为空）。")
    for voucher in result["candidateVouchers"]:
        lines.append("### %s（%s）" % (voucher["summary"], voucher["slot"]))
        lines.append("")
        lines.append("| 科目 | 方向 | 金额 |")
        lines.append("|---|---|---|")
        for entry in voucher["entries"]:
            lines.append(
                "| %s | %s | %s |"
                % (entry["accountCode"], entry["side"], entry["amount"])
            )
        lines.append("")
    if result["unclassifiedAccounts"]:
        lines.append("## 无法分类 / 需确认科目")
        lines.append("")
        for item in result["unclassifiedAccounts"]:
            lines.append(
                "- %s：%s（%s）"
                % (item["accountCode"], item["message"], item["issueCode"])
            )
        lines.append("")
    if result["blockingIssues"]:
        lines.append("## 阻断项")
        lines.append("")
        for issue in result["blockingIssues"]:
            account = (
                "（科目 %s）" % issue["accountCode"]
                if issue.get("accountCode")
                else ""
            )
            lines.append(
                "- %s at %s%s：%s"
                % (issue["code"], issue["path"], account, issue["message"])
            )
        lines.append("")
    if result["warnings"]:
        lines.append("## 提示")
        lines.append("")
        for warning in result["warnings"]:
            lines.append("- %s" % warning)
        lines.append("")
    lines.append("## 边界")
    lines.append("")
    lines.append(
        "- 本结果只包含建议凭证（status=candidate，posted=false）；不执行正式结账、"
        "不写入财务系统、不修改科目余额。"
    )
    lines.append(
        "- 每个期间的结转必须基于该期间自己的余额表；已保存的只有分类与本年利润科目映射。"
    )
    lines.append("")
    return "\n".join(lines)


def _details_csv(result):
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(
        [
            "accountCode",
            "accountName",
            "classification",
            "normalDirection",
            "balanceSide",
            "balanceAmount",
            "abnormal",
            "abnormalDirection",
            "closingEntrySide",
            "profitEntrySide",
            "closingAmount",
            "resultingBalance",
        ]
    )
    for detail in result["details"]:
        writer.writerow(
            [
                detail["accountCode"],
                detail["accountName"],
                detail["classification"],
                detail["normalDirection"],
                detail["balanceSide"],
                detail["balanceAmount"],
                "true" if detail["abnormal"] else "false",
                detail["abnormalDirection"] or "",
                detail["closingEntrySide"],
                detail["profitEntrySide"],
                detail["closingAmount"],
                detail["resultingBalance"],
            ]
        )
    return buffer.getvalue()


_VOUCHER_NAMES = ("voucher.json", "vouchers.json")


def _output_targets(result):
    names = [
        "profit-close-batch-result.json",
        "summary.md",
        "details.csv",
    ]
    vouchers = result["candidateVouchers"]
    if len(vouchers) == 1:
        names.append("voucher.json")
    elif len(vouchers) > 1:
        names.append("vouchers.json")
    return names


def _preflight_output(out_dir, result):
    """Read-only checks so an unsafe target fails before any write."""
    if os.path.exists(out_dir) and not os.path.isdir(out_dir):
        fail(E.E_IO, "/out", "the output path exists but is not a directory")
    for name in _OUTPUT_NAMES:
        _preflight_path(os.path.join(out_dir, name), "/out/" + name)


def write_outputs(out_dir, result, changed=None):
    """Publish the whole result set only after every temp file is written."""
    if not out_dir:
        fail(E.E_INPUT_REQUIRED, "/out", "an explicit output directory is required")
    _preflight_output(out_dir, result)
    payloads = {
        "profit-close-batch-result.json": (
            json.dumps(result, ensure_ascii=False, indent=2) + "\n"
        ).encode("utf-8"),
        "summary.md": _summary_markdown(result).encode("utf-8"),
        "details.csv": _details_csv(result).encode("utf-8"),
    }
    vouchers = result["candidateVouchers"]
    if len(vouchers) == 1:
        payloads["voucher.json"] = (
            json.dumps(vouchers[0], ensure_ascii=False, indent=2) + "\n"
        ).encode("utf-8")
    elif len(vouchers) > 1:
        payloads["vouchers.json"] = (
            json.dumps(vouchers, ensure_ascii=False, indent=2) + "\n"
        ).encode("utf-8")
    os.makedirs(out_dir, exist_ok=True)
    temps = []
    try:
        for name, data in payloads.items():
            temp = os.path.join(
                out_dir,
                ".%s.tmp.%d.%s" % (name, os.getpid(), uuid.uuid4().hex),
            )
            temps.append((temp, name))
            with open(temp, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
        for temp, name in temps:
            os.replace(temp, os.path.join(out_dir, name))
            if changed is not None:
                changed.append(name)
    except OSError:
        cleanup_failures = []
        for temp, _name in temps:
            try:
                os.unlink(temp)
            except FileNotFoundError:
                # The temp was already renamed into place.
                continue
            except OSError as cleanup_error:
                cleanup_failures.append(str(cleanup_error))
        if cleanup_failures:
            fail(
                E.E_IO,
                "/out",
                "output publication failed and temporary files remain: %s"
                % "; ".join(cleanup_failures),
            )
        fail(E.E_IO, "/out", "output publication failed")
    for name in _VOUCHER_NAMES:
        if name in payloads:
            continue
        path = os.path.join(out_dir, name)
        if os.path.isfile(path):
            try:
                os.unlink(path)
            except OSError:
                fail(
                    E.E_IO,
                    "/out/" + name,
                    "stale voucher file could not be removed",
                )
            if changed is not None:
                changed.append(name)


_OUTPUT_NAMES = (
    "profit-close-batch-result.json",
    "summary.md",
    "details.csv",
    "voucher.json",
    "vouchers.json",
)


def _xattr_supported():
    return hasattr(os, "listxattr") or sys.platform == "darwin"


def _xattr_libc():
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    libc.listxattr.restype = ctypes.c_ssize_t
    libc.listxattr.argtypes = [
        ctypes.c_char_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_int,
    ]
    libc.getxattr.restype = ctypes.c_ssize_t
    libc.getxattr.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_uint32,
        ctypes.c_int,
    ]
    libc.setxattr.restype = ctypes.c_int
    libc.setxattr.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_uint32,
        ctypes.c_int,
    ]
    return libc


def _read_xattrs(path):
    path = os.fspath(path)
    data = {}
    if hasattr(os, "listxattr"):
        try:
            names = os.listxattr(path, follow_symlinks=False)
        except (OSError, AttributeError, NotImplementedError):
            return data
        for name in names:
            try:
                data[name] = os.getxattr(path, name, follow_symlinks=False)
            except (OSError, NotImplementedError):
                continue
        return data
    if sys.platform != "darwin":
        return data
    import ctypes

    libc = _xattr_libc()
    encoded = path.encode("utf-8")
    size = libc.listxattr(encoded, None, 0, 0x0001)
    if size <= 0:
        return data
    buffer = ctypes.create_string_buffer(size)
    count = libc.listxattr(encoded, buffer, size, 0x0001)
    if count <= 0:
        return data
    for raw_name in bytes(buffer.raw[:count]).split(b"\x00"):
        if not raw_name:
            continue
        value_size = libc.getxattr(encoded, raw_name, None, 0, 0, 0x0001)
        if value_size < 0:
            continue
        value = ctypes.create_string_buffer(value_size)
        got = libc.getxattr(
            encoded, raw_name, value, value_size, 0, 0x0001
        )
        if got < 0:
            continue
        data[raw_name.decode("utf-8", "surrogateescape")] = bytes(
            value.raw[:got]
        )
    return data


def _apply_xattrs(path, xattrs):
    path = os.fspath(path)
    for name, value in xattrs.items():
        try:
            if hasattr(os, "setxattr"):
                os.setxattr(path, name, value, follow_symlinks=False)
            elif sys.platform == "darwin":
                import ctypes

                libc = _xattr_libc()
                encoded = path.encode("utf-8")
                raw_value = ctypes.create_string_buffer(value)
                result = libc.setxattr(
                    encoded,
                    name.encode("utf-8"),
                    raw_value,
                    len(value),
                    0,
                    0x0001,
                )
                if result != 0:
                    raise OSError("setxattr failed")
            else:
                raise OSError("extended attributes are not supported")
        except (OSError, NotImplementedError, AttributeError) as error:
            raise OSError("extended attribute restore failed: %s" % error)


def _acl_supported():
    return sys.platform == "darwin"


def _read_acl(path):
    if not _acl_supported():
        return None
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    libc.acl_get_file.restype = ctypes.c_void_p
    libc.acl_get_file.argtypes = [ctypes.c_char_p, ctypes.c_int]
    libc.acl_to_text.restype = ctypes.c_char_p
    libc.acl_to_text.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ssize_t)]
    libc.acl_free.argtypes = [ctypes.c_void_p]
    acl = libc.acl_get_file(os.fspath(path).encode("utf-8"), 0x100)
    if not acl:
        return None
    length = ctypes.c_ssize_t()
    try:
        text = libc.acl_to_text(acl, ctypes.byref(length))
        return None if not text else text.decode("utf-8", "surrogateescape")
    finally:
        libc.acl_free(acl)


def _apply_acl(path, text):
    if text is None:
        return
    if not _acl_supported():
        raise OSError("ACL restore is not supported on this platform")
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    libc.acl_from_text.restype = ctypes.c_void_p
    libc.acl_from_text.argtypes = [ctypes.c_char_p]
    libc.acl_set_file.restype = ctypes.c_int
    libc.acl_set_file.argtypes = [
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_void_p,
    ]
    libc.acl_free.argtypes = [ctypes.c_void_p]
    acl = libc.acl_from_text(text.encode("utf-8", "surrogateescape"))
    if not acl:
        raise OSError("ACL text could not be parsed")
    try:
        result = libc.acl_set_file(os.fspath(path).encode("utf-8"), 0x100, acl)
    finally:
        libc.acl_free(acl)
    if result != 0:
        raise OSError("ACL restore failed")


def _read_link_acl(path):
    if not _acl_supported():
        return None
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    libc.acl_get_link_np.restype = ctypes.c_void_p
    libc.acl_get_link_np.argtypes = [ctypes.c_char_p, ctypes.c_int]
    libc.acl_to_text.restype = ctypes.c_char_p
    libc.acl_to_text.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ssize_t)]
    libc.acl_free.argtypes = [ctypes.c_void_p]
    acl = libc.acl_get_link_np(os.fspath(path).encode("utf-8"), 0x100)
    if not acl:
        return None
    length = ctypes.c_ssize_t()
    try:
        text = libc.acl_to_text(acl, ctypes.byref(length))
        return None if not text else text.decode("utf-8", "surrogateescape")
    finally:
        libc.acl_free(acl)


def _apply_link_acl(path, text):
    if text is None:
        return
    if not _acl_supported():
        raise OSError("symlink ACL restore is not supported on this platform")
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    libc.acl_from_text.restype = ctypes.c_void_p
    libc.acl_from_text.argtypes = [ctypes.c_char_p]
    libc.acl_set_link_np.restype = ctypes.c_int
    libc.acl_set_link_np.argtypes = [
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_void_p,
    ]
    libc.acl_free.argtypes = [ctypes.c_void_p]
    acl = libc.acl_from_text(text.encode("utf-8", "surrogateescape"))
    if not acl:
        raise OSError("symlink ACL text could not be parsed")
    try:
        result = libc.acl_set_link_np(
            os.fspath(path).encode("utf-8"), 0x100, acl
        )
    finally:
        libc.acl_free(acl)
    if result != 0:
        _restore_link_acl_with_chmod(path, text)


def _restore_link_acl_with_chmod(path, text):
    if sys.platform != "darwin":
        raise OSError("symlink ACL restore is not supported on this platform")
    entries = []
    for line in text.splitlines():
        parts = line.split(":")
        if len(parts) >= 6 and parts[0] in ("user", "group") and parts[2]:
            actions = parts[4].split(",")
            action = actions[0]
            flags = actions[1:]
            permission = ",".join(parts[5].split(",") + flags)
            entries.append("%s %s %s" % (parts[2], action, permission))
    if not entries:
        raise OSError("symlink ACL text could not be translated")
    for index, entry in enumerate(entries):
        result = __import__("subprocess").run(
            ["/bin/chmod", "-h", "+a#", str(index), entry, os.fspath(path)],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            raise OSError("symlink ACL restore failed: %s" % result.stderr.strip())
    restored = _read_link_acl(path)
    if restored != text:
        raise OSError("symlink ACL entries were not restored in their original order")
    return entries


def _set_link_flags(path, flags):
    if not flags or not hasattr(os, "chflags"):
        return
    try:
        os.chflags(path, flags, follow_symlinks=False)
        return
    except (TypeError, NotImplementedError):
        pass
    except OSError as error:
        if sys.platform != "darwin":
            raise
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    libc.lchflags.restype = ctypes.c_int
    libc.lchflags.argtypes = [ctypes.c_char_p, ctypes.c_uint]
    if libc.lchflags(os.fspath(path).encode("utf-8"), flags) != 0:
        raise OSError("symlink flags could not be restored")


def _snapshot_path(path):
    """Capture content plus layout: mode, flags, symlink target and xattrs."""
    import stat as stat_module

    try:
        info = os.lstat(path)
    except OSError:
        return {"kind": "missing"}
    if stat_module.S_ISLNK(info.st_mode):
        return {
            "kind": "link",
            "target": os.readlink(path),
            "flags": getattr(info, "st_flags", 0),
            "xattrs": _read_xattrs(path),
            "acl": _read_link_acl(path),
        }
    if stat_module.S_ISREG(info.st_mode):
        try:
            with open(path, "rb") as handle:
                data = handle.read()
        except OSError as error:
            fail(E.E_IO, "/out", "could not snapshot an existing output: %s" % error)
        return {
            "kind": "file",
            "data": data,
            "mode": stat_module.S_IMODE(info.st_mode),
            "flags": getattr(info, "st_flags", 0),
            "xattrs": _read_xattrs(path),
            "acl": _read_acl(path),
        }
    return {"kind": "other"}


def _restore_path(path, snapshot):
    """Restore the exact prior layout; never delete a path it cannot rebuild."""
    import stat as stat_module

    kind = snapshot.get("kind")
    if kind == "other":
        raise OSError("cannot restore a special output path")
    if kind == "missing":
        if os.path.islink(path) or os.path.isfile(path):
            os.unlink(path)
        elif os.path.isdir(path):
            os.rmdir(path)
        return
    if kind == "link":
        temp = path + ".restore." + uuid.uuid4().hex
        os.symlink(snapshot["target"], temp)
        try:
            os.replace(temp, path)
        except BaseException:
            try:
                os.unlink(temp)
            except OSError:
                pass
            raise
        _apply_xattrs(path, snapshot.get("xattrs", {}))
        _set_link_flags(path, snapshot.get("flags", 0))
        _apply_link_acl(path, snapshot.get("acl"))
        return
    if kind != "file":
        raise OSError("cannot restore special output path")
    temp = path + ".restore." + uuid.uuid4().hex
    try:
        with open(temp, "wb") as handle:
            handle.write(snapshot["data"])
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
    os.chmod(path, snapshot["mode"])
    _apply_acl(path, snapshot.get("acl"))
    _apply_xattrs(path, snapshot.get("xattrs", {}))
    flags = snapshot.get("flags", 0)
    if flags and hasattr(os, "chflags"):
        os.chflags(path, flags)


def _write_protected_flags(stat_module):
    mask = 0
    for name, fallback in (
        ("UF_IMMUTABLE", 0x00000002),
        ("UF_APPEND", 0x00000004),
        ("SF_IMMUTABLE", 0x00020000),
        ("SF_APPEND", 0x00040000),
    ):
        mask |= getattr(stat_module, name, fallback)
    return mask


def _preflight_path(path, label):
    import stat as stat_module

    _assert_outside_install(path, label)
    if os.path.lexists(path):
        info = os.lstat(path)
        if stat_module.S_ISDIR(info.st_mode):
            fail(E.E_IO, label, "the target path is a directory")
        if not (
            stat_module.S_ISREG(info.st_mode)
            or stat_module.S_ISLNK(info.st_mode)
        ):
            fail(E.E_IO, label, "the target is not a regular file")
        if getattr(info, "st_flags", 0) & _write_protected_flags(stat_module):
            fail(
                E.E_IO,
                label,
                "the target is immutable or append-only and cannot be replaced",
            )
    parent = os.path.dirname(path) or "."
    while parent and not os.path.exists(parent):
        nxt = os.path.dirname(parent)
        if nxt == parent:
            break
        parent = nxt
    node = parent
    while node and os.path.exists(node):
        info = os.stat(node)
        if not stat_module.S_ISDIR(info.st_mode):
            fail(E.E_IO, label, "a parent path is not a directory")
        if getattr(info, "st_flags", 0) & _write_protected_flags(stat_module):
            fail(
                E.E_IO,
                label,
                "a parent directory is immutable or append-only",
            )
        nxt = os.path.dirname(node)
        if nxt == node:
            break
        node = nxt
    if os.path.exists(parent) and not os.access(parent, os.W_OK):
        fail(E.E_IO, label, "the target directory is not writable")


def _preflight_lock_path(path, label):
    import stat as stat_module

    _assert_outside_install(path, label)
    if os.path.lexists(path):
        info = os.lstat(path)
        if not stat_module.S_ISREG(info.st_mode):
            fail(
                E.E_IO,
                label,
                "the lock path must be a regular file (or absent)",
            )
        if getattr(info, "st_flags", 0) & _write_protected_flags(stat_module):
            fail(E.E_IO, label, "the lock file is immutable or append-only")
    parent = os.path.dirname(path) or "."
    while parent and not os.path.exists(parent):
        nxt = os.path.dirname(parent)
        if nxt == parent:
            break
        parent = nxt
    if os.path.exists(path):
        try:
            probe = open(path, "a+b")
        except OSError:
            fail(E.E_IO, label, "the existing lock file cannot be written")
        else:
            probe.close()
    node = parent
    while node and os.path.exists(node):
        info = os.stat(node)
        if not stat_module.S_ISDIR(info.st_mode):
            fail(E.E_IO, label, "a lock parent path is not a directory")
        if getattr(info, "st_flags", 0) & _write_protected_flags(stat_module):
            fail(E.E_IO, label, "a lock parent directory is append-only/immutable")
        nxt = os.path.dirname(node)
        if nxt == node:
            break
        node = nxt
    if os.path.exists(parent) and not os.access(parent, os.W_OK):
        fail(E.E_IO, label, "the lock parent directory is not writable")


def _preflight_state_targets(store, document, write_basis):
    if store is None:
        return
    if write_basis:
        _preflight_path(store.basis_path, "/basis")
    _preflight_path(store.run_path(document.period_id), "/runs")


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


_RAW_LOAD_PATH = load_path


def _safe_load_json(path, label="/json"):
    try:
        return _RAW_LOAD_PATH(path)
    except EfsError:
        raise
    except RecursionError:
        fail(
            E.E_IO,
            label,
            "the JSON is nested too deeply to parse safely",
        )
    except (OSError, ValueError):
        fail(E.E_IO, label, "the JSON could not be parsed")


def _validate_unicode(value, path="/document"):
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            fail(
                E.E_JSON_ENCODING,
                path,
                "the input contains an unpaired Unicode surrogate",
            )
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                try:
                    key.encode("utf-8")
                except UnicodeEncodeError:
                    fail(
                        E.E_JSON_ENCODING,
                        path,
                        "the input contains an unpaired Unicode surrogate key",
                    )
            _validate_unicode(item, path + "/" + str(key))
        return
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _validate_unicode(item, "%s/%d" % (path, index))


def _load_document(path, require_balances=False):
    if not path:
        fail(E.E_INPUT_REQUIRED, "/input", "an input document is required")
    if not os.path.isfile(path):
        fail(E.E_FILE_MISSING, "/input", "the input document is missing")
    document = _safe_load_json(path)
    _validate_unicode(document)
    return parse_document(document, require_balances=require_balances)


def _resolve_identity(args, document=None):
    company = getattr(args, "company", None)
    ledger = getattr(args, "ledger", None)
    currency = None
    if document is not None:
        if company is None:
            company = document.company_id
        elif company != document.company_id:
            fail(
                ISSUE_STATE_IDENTITY,
                "/companyId",
                "the input company differs from --company",
            )
        if ledger is None:
            ledger = document.ledger_id
        elif ledger != document.ledger_id:
            fail(
                ISSUE_STATE_IDENTITY,
                "/ledgerId",
                "the input ledger differs from --ledger",
            )
        currency = document.currency
    if company is None or ledger is None:
        fail(
            E.E_INPUT_REQUIRED,
            "/identity",
            "--company and --ledger are required without an input document",
        )
    ids.require_id(company, "/companyId")
    ids.require_id(ledger, "/ledgerId")
    return company, ledger, currency


def _merge_accounts(latest, document):
    table = {spec["code"]: dict(spec) for spec in latest["accounts"]}
    for index, spec in enumerate(document.accounts):
        path = "/document/accounts/%d" % index
        existing = table.get(spec["code"])
        if existing is None:
            if spec["classification"] is None:
                fail(
                    ISSUE_CLASSIFICATION_INCOMPLETE,
                    path + "/category",
                    "a new account needs an explicit category",
                )
            table[spec["code"]] = _clean_account(spec)
            continue
        provided = spec.get("_provided") or frozenset()
        if (
            spec["classification"] is not None
            and spec["classification"] != existing["classification"]
        ):
            existing["classification"] = spec["classification"]
            existing["normalDirection"] = spec["normalDirection"]
            existing["abnormalDirection"] = spec["abnormalDirection"]
            existing["source"] = "explicit"
        elif spec["classification"] is not None:
            existing["source"] = "explicit"
            if "normalDirection" in provided:
                existing["normalDirection"] = spec["normalDirection"]
            if "abnormalDirection" in provided:
                existing["abnormalDirection"] = spec["abnormalDirection"]
        else:
            # Rule-only update: the category is omitted, but an explicit
            # direction/abnormal rule must still be recorded for this version.
            if "normalDirection" in provided:
                expected = (
                    _normal_side(existing["classification"])
                    if existing["classification"] in ("revenue", "expense")
                    else None
                )
                value = spec["normalDirection"]
                if value is not None and value != expected:
                    fail(
                        pc.ISSUE_MAPPING_CONFLICT,
                        path + "/normalDirection",
                        "the normal direction conflicts with the saved category",
                    )
                existing["normalDirection"] = (
                    value if value is not None else expected
                )
            if "abnormalDirection" in provided:
                existing["abnormalDirection"] = spec["abnormalDirection"]
        for key in ("name", "enabled", "postable"):
            if key in provided:
                existing[key] = spec[key]
    profit = document.profit_account_code
    if profit is not None:
        if profit not in table:
            fail(
                pc.ISSUE_PROFIT_ACCOUNT_INVALID,
                "/profitAccountCode",
                (
                    "the current-year-profit account is not present in the saved "
                    "or updated chart; it is never synthesized"
                ),
            )
        if table[profit]["classification"] != "balanceSheet":
            fail(
                pc.ISSUE_MAPPING_CONFLICT,
                "/profitAccountCode",
                "the current-year-profit account cannot be a profit-and-loss account",
            )
        if not table[profit].get("enabled", True) or not table[profit].get(
            "postable", True
        ):
            fail(
                pc.ISSUE_PROFIT_ACCOUNT_INVALID,
                "/profitAccountCode",
                (
                    "the current-year-profit account must be enabled and directly "
                    "postable"
                ),
            )
        if table[profit].get("source", "legacy") != "explicit":
            fail(
                pc.ISSUE_PROFIT_ACCOUNT_INVALID,
                "/profitAccountCode",
                (
                    "the current-year-profit account must come from an explicit "
                    "chart configuration, not a balance-row category"
                ),
            )
    accounts = [_clean_account(table[code]) for code in sorted(table)]
    return accounts


def _check_fixed_consistency(document, version):
    """Reject a policy / profit-account change that needs an explicit update."""
    if document.policy is not None and dict(document.policy) != dict(version["policy"]):
        fail(
            ISSUE_BASIS_CONFLICT,
            "/policy",
            (
                "the policy differs from the saved basis; record the change with "
                "basis --action update and an explicit effectivePeriod"
            ),
        )
    if (
        document.profit_account_code is not None
        and document.profit_account_code != version["profitAccountCode"]
    ):
        fail(
            ISSUE_BASIS_CONFLICT,
            "/profitAccountCode",
            (
                "the current-year-profit account differs from the saved basis; "
                "record the change with basis --action update"
            ),
        )


def _save_consistency(document, version):
    """Reject a --save-basis replay that would silently change saved facts."""
    _check_fixed_consistency(document, version)
    accounts = _accounts_map(version)
    for index, spec in enumerate(document.accounts):
        if spec["classification"] is None:
            # A chart row without a reliable category is not a saved mapping;
            # allowing it keeps a legitimate first run idempotent on replay
            # (a real balance still blocks as unclassified later).
            continue
        existing = accounts.get(spec["code"])
        if existing is None:
            fail(
                ISSUE_BASIS_CONFLICT,
                "/document/accounts/%d" % index,
                (
                    "the account is not in the saved basis; add it with "
                    "basis --action update"
                ),
            )
        if (
            spec["classification"] is not None
            and spec["classification"] != existing["classification"]
        ):
            fail(
                ISSUE_BASIS_CONFLICT,
                "/document/accounts/%d/category" % index,
                (
                    "the category differs from the saved basis; record the change "
                    "with basis --action update and an explicit effectivePeriod"
                ),
            )


def _merge_document_accounts(version, document):
    """Use input categories for accounts the saved basis does not know yet.

    The saved mapping stays authoritative for every account it covers; a
    conflicting input category is left for the blocking plan. A category for a
    brand-new account is usable for this run (highest-priority fallback after
    the saved mapping) but is not persisted unless it is recorded explicitly
    with ``basis --action update``.
    """
    table = {spec["code"]: dict(spec) for spec in version["accounts"]}
    hints = _account_hints(document)
    added = []
    for spec in document.accounts:
        if spec["code"] in table or spec["classification"] is None:
            continue
        table[spec["code"]] = _clean_account(spec)
        added.append(spec["code"])
    for row in document.balances:
        if row["category"] is None or row["accountCode"] in table:
            continue
        table[row["accountCode"]] = _balance_row_spec(row, hints)
        added.append(row["accountCode"])
    if not added:
        return version, []
    merged = dict(version)
    merged["accounts"] = [table[code] for code in sorted(table)]
    warning = (
        "输入为未保存科目补充了分类（本次可用、未持久化）：%s；"
        "如需跨期复用请用 basis --action update 保存"
        % ",".join(sorted(set(added)))
    )
    return merged, [warning]


def _basis_info(version, source, persisted):
    return {
        "source": source,
        "persisted": persisted,
        "effectivePeriod": version["effectivePeriod"],
        "revision": version["revision"],
        "digest": sha256_hex(version),
    }


def _check_output_ownership(out_dir, document):
    """Refuse to overwrite another account set's or period's output files."""
    # Read-only: never create the directory or any marker here.
    claim_path = os.path.join(out_dir, OUTPUT_CLAIM_NAME)
    if os.path.exists(claim_path) and not os.path.isfile(claim_path):
        fail(
            ISSUE_OUTPUT_OWNERSHIP,
            "/out",
            (
                "the output directory ownership path is not a regular file; use "
                "a fresh --out directory"
            ),
        )
    claim_currency = None
    claim_exists = os.path.isfile(claim_path)
    if claim_exists:
        try:
            claim = _safe_load_json(claim_path)
        except EfsError:
            fail(
                ISSUE_OUTPUT_OWNERSHIP,
                "/out",
                (
                    "the output directory ownership marker is unreadable; use a "
                    "fresh --out directory"
                ),
            )
        if type(claim) is not dict:
            fail(
                ISSUE_OUTPUT_OWNERSHIP,
                "/out",
                (
                    "the output directory ownership marker is malformed; use a "
                    "fresh --out directory"
                ),
            )
        claim_currency = claim.get("currency")
        if (
            claim.get("companyId") != document.company_id
            or claim.get("ledgerId") != document.ledger_id
            or claim.get("periodId") != document.period_id
            or (
                claim_currency is not None
                and claim_currency != document.currency
            )
        ):
            fail(
                ISSUE_OUTPUT_OWNERSHIP,
                "/out",
                (
                    "the output directory is claimed by another company, ledger, "
                    "period or currency; use a fresh --out directory"
                ),
            )
    result_path = os.path.join(out_dir, "profit-close-batch-result.json")
    if os.path.exists(result_path) and not os.path.isfile(result_path):
        fail(
            ISSUE_OUTPUT_OWNERSHIP,
            "/out",
            (
                "the output directory result path is not a regular file; use a "
                "fresh --out directory"
            ),
        )
    if not os.path.isfile(result_path):
        # An owner without a verifiable currency cannot prove the existing
        # output belongs to this currency; refuse to overwrite artifacts.
        if claim_exists and claim_currency is None:
            artifacts = [
                name for name in _OUTPUT_NAMES
                if os.path.lexists(os.path.join(out_dir, name))
            ]
            if artifacts:
                fail(
                    ISSUE_OUTPUT_OWNERSHIP,
                    "/out",
                    (
                        "the output directory has a legacy ownership marker "
                        "without a verifiable currency and already holds outputs; "
                        "use a fresh --out directory"
                    ),
                )
        return
    try:
        existing = _safe_load_json(result_path)
    except EfsError:
        fail(
            ISSUE_OUTPUT_OWNERSHIP,
            "/out",
            (
                "the output directory already holds an unreadable result; use a "
                "fresh --out directory"
            ),
        )
    if type(existing) is not dict:
        fail(
            ISSUE_OUTPUT_OWNERSHIP,
            "/out",
            (
                "the output directory already holds a malformed result; use a "
                "fresh --out directory"
            ),
        )
    if (
        existing.get("companyId") != document.company_id
        or existing.get("ledgerId") != document.ledger_id
        or existing.get("periodId") != document.period_id
        or existing.get("currency") != document.currency
    ):
        fail(
            ISSUE_OUTPUT_OWNERSHIP,
            "/out",
            (
                "the output directory already holds a result for another company, "
                "ledger, period or currency; use a fresh --out directory"
            ),
        )


def _claim_output(out_dir, document):
    """Atomically reserve an output directory for one account set and period.

    Checking the existing result alone is a check-then-act race: two
    concurrent runs can both see an empty directory. A claim marker created
    with an atomic hard-link (or exclusive create) makes exactly one writer
    win; the loser is rejected before it can overwrite anything.
    """
    _check_output_ownership(out_dir, document)
    os.makedirs(out_dir, exist_ok=True)
    claim_path = os.path.join(out_dir, OUTPUT_CLAIM_NAME)
    token = uuid.uuid4().hex
    expected = {
        "schemaVersion": "efs/profit-close-output-claim/v1",
        "companyId": document.company_id,
        "ledgerId": document.ledger_id,
        "periodId": document.period_id,
        "currency": document.currency,
        "token": token,
    }
    payload = canonical_bytes(expected) + b"\n"
    if not os.path.isfile(claim_path):
        temp = os.path.join(
            out_dir, ".claim.tmp.%d.%s" % (os.getpid(), uuid.uuid4().hex)
        )
        try:
            with open(temp, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.link(temp, claim_path)
            except FileExistsError:
                pass
            except OSError:
                # Filesystems without hard links: exclusive create fallback.
                try:
                    descriptor = os.open(
                        claim_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600
                    )
                except FileExistsError:
                    pass
                else:
                    with os.fdopen(descriptor, "wb") as handle:
                        handle.write(payload)
                        handle.flush()
                        os.fsync(handle.fileno())
        finally:
            try:
                os.unlink(temp)
            except OSError:
                pass
    claim = None
    for _ in range(50):
        try:
            claim = _safe_load_json(claim_path)
            break
        except EfsError:
            _sleep()
    if claim is None:
        fail(
            ISSUE_OUTPUT_OWNERSHIP,
            "/out",
            (
                "the output directory ownership marker is unreadable; use a "
                "fresh --out directory"
            ),
        )
    if type(claim) is not dict:
        fail(
            ISSUE_OUTPUT_OWNERSHIP,
            "/out",
            (
                "the output directory ownership marker is malformed; use a "
                "fresh --out directory"
            ),
        )
    if (
        claim.get("companyId") != document.company_id
        or claim.get("ledgerId") != document.ledger_id
        or claim.get("periodId") != document.period_id
    ):
        fail(
            ISSUE_OUTPUT_OWNERSHIP,
            "/out",
            (
                "the output directory is claimed by another company, ledger or "
                "period; use a fresh --out directory"
            ),
        )
    # Re-check after claiming: a result may have appeared before the claim.
    _check_output_ownership(out_dir, document)
    return token


def _remove_owner_if_token(out_dir, token):
    """Remove only the claim this attempt created, never another writer's."""
    path = os.path.join(out_dir, OUTPUT_CLAIM_NAME)
    try:
        claim = _safe_load_json(path)
    except EfsError:
        return
    if type(claim) is dict and claim.get("token") == token:
        try:
            os.unlink(path)
        except OSError:
            pass


@contextlib.contextmanager
def _output_lock(out_dir, timeout=30.0):
    """Serialize every writer of one output directory (same owner included).

    The ownership claim prevents *different* account sets from sharing a
    directory, but two concurrent runs of the same account set/period would
    still interleave result and voucher publication. Holding this lock across
    the computation, persistence and publication keeps the final set
    consistent no matter which run finishes last.
    """
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, OUTPUT_LOCK_NAME)
    if fcntl is not None:
        try:
            handle = open(path, "a+b")
        except OSError:
            fail(E.E_IO, "/out", "the output lock file could not be opened")
        deadline = _now() + timeout
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if _now() >= deadline:
                    handle.close()
                    fail(
                        ISSUE_OUTPUT_LOCK,
                        "/out",
                        "another writer holds the output directory lock; retry later",
                    )
                _sleep()
        try:
            yield
        finally:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            finally:
                handle.close()
        return
    with _fallback_lock_file(path, ISSUE_OUTPUT_LOCK, "/out", timeout):
        yield


def run_close(args):
    if not args.input:
        fail(
            E.E_INPUT_REQUIRED,
            "/input",
            (
                "the current period's trial balance is required; a saved "
                "previous period's balances are never reused"
            ),
        )
    document = _load_document(args.input, require_balances=True)
    company, ledger, currency = _resolve_identity(args, document)
    if args.period is not None:
        ids.parse_period(args.period, "/period")
        if args.period != document.period_id:
            fail(
                E.E_CONTEXT_MISMATCH,
                "/period",
                "--period does not match the input document periodId",
            )
    if args.save_basis and not args.state:
        fail(
            E.E_INPUT_REQUIRED,
            "/state",
            "--save-basis requires an explicit state root",
        )
    # A first/stateless close must use a basis effective in *this* period; a
    # later effectivePeriod is only meaningful for the explicit basis command.
    # Rejecting here keeps the same input consistent on first run and replay.
    if (
        document.effective_period is not None
        and document.effective_period != document.period_id
    ):
        fail(
            ISSUE_BASIS_NOT_EFFECTIVE,
            "/effectivePeriod",
            (
                "close only accepts an effectivePeriod equal to the closing "
                "period; record a later effective period with basis --action "
                "init/update"
            ),
        )

    _assert_outside_install(args.out, "/out")
    # Read-only check: report a foreign output before state/basis validation,
    # but never create the directory or marker at this point (a rejected run
    # must leave --out untouched).
    _check_output_ownership(args.out, document)

    store = StateStore(args.state, company, ledger, currency) if args.state else None

    # Read-only basis view and the full computation happen before any state or
    # output lock/file is created, so a rejected run leaves nothing behind.
    basis = store.read_basis() if store is not None else None
    known_pl_accounts = None
    persist_candidate = False
    saved_version_digest = None
    merge_warnings = []
    if basis is not None:
        version = _select_version(basis, document.period_id)
        saved_version_digest = sha256_hex(version)
        _check_fixed_consistency(document, version)
        if args.save_basis:
            _save_consistency(document, version)
        known_pl_accounts = _known_pl_accounts(version, document)
        version, merge_warnings = _merge_document_accounts(version, document)
        basis_info = _basis_info(version, "state", True)
    else:
        if store is not None and not args.save_basis:
            fail(
                ISSUE_BASIS_MISSING,
                "/basis",
                (
                    "no saved classification basis exists for this company and "
                    "ledger; run close with --save-basis once or use basis "
                    "--action init"
                ),
            )
        version = _build_version(
            document, document.period_id, strict=False, tolerate_conflicts=True
        )
        known_pl_accounts = _known_pl_accounts(None, document)
        persist_candidate = store is not None and any(
            spec["classification"] is not None
            and spec["code"] != version["profitAccountCode"]
            for spec in version["accounts"]
        )
        basis_info = _basis_info(version, "input", False)
        if store is not None and not persist_candidate:
            merge_warnings.append(
                "分类依据不完整，本次未保存 basis；补齐科目类别后重试"
            )

    result = _compute(
        document,
        version,
        basis_info,
        known_pl_accounts=known_pl_accounts,
    )
    if merge_warnings:
        result["warnings"] = merge_warnings + result["warnings"]
    _preflight_output(args.out, result)
    will_write_basis = (
        store is not None
        and basis is None
        and result["status"] == "computed"
        and persist_candidate
    )
    _preflight_state_targets(store, document, will_write_basis)
    if store is not None:
        store.assert_run_identity(document.period_id)
    if store is not None:
        _preflight_lock_path(store.lock_path, "/state/.lock")
    _preflight_lock_path(
        os.path.join(args.out, OUTPUT_LOCK_NAME), "/out/" + OUTPUT_LOCK_NAME
    )

    state_context = store.lock() if store is not None else _null_context()
    with state_context:
        if store is not None:
            current = store.read_basis()
            if basis is None:
                if current is not None:
                    fail(
                        ISSUE_BASIS_CONFLICT,
                        "/basis",
                        (
                            "a classification basis was created concurrently; "
                            "retry the same command"
                        ),
                    )
            else:
                if current is None:
                    fail(
                        ISSUE_BASIS_CONFLICT,
                        "/basis",
                        "the saved classification basis disappeared; retry",
                    )
                if (
                    sha256_hex(_select_version(current, document.period_id))
                    != saved_version_digest
                ):
                    fail(
                        ISSUE_BASIS_CONFLICT,
                        "/basis",
                        (
                            "the saved classification basis changed concurrently; "
                            "retry the same command"
                        ),
                    )
        with _output_lock(args.out):
            token = None
            output_before = {}
            basis_before = {"kind": "missing"}
            run_path = (
                store.run_path(document.period_id) if store is not None else None
            )
            run_before = {"kind": "missing"}
            snapshotted = False
            changed = []
            basis_written = False
            run_written = False
            try:
                token = _claim_output(args.out, document)
                output_before = {
                    name: _snapshot_path(os.path.join(args.out, name))
                    for name in _OUTPUT_NAMES
                }
                if store is not None and basis is None:
                    basis_before = _snapshot_path(store.basis_path)
                if run_path is not None:
                    run_before = _snapshot_path(run_path)
                snapshotted = True
                if store is not None and basis is None:
                    if result["status"] == "computed" and persist_candidate:
                        result["basis"]["source"] = "state"
                        result["basis"]["persisted"] = True
                    elif result["status"] != "computed":
                        result["warnings"].insert(
                            0,
                            (
                                "本次为阻断结果，未保存分类依据；修正输入后可重新 "
                                "--save-basis"
                            ),
                        )
                # Outputs commit first; the first basis and the run archive are
                # committed afterwards and are rolled back with the outputs if
                # any later step fails.
                write_outputs(args.out, result, changed)
                if store is not None and will_write_basis:
                    store.write_basis(
                        _basis_from_version(version, company, ledger, currency)
                    )
                    basis_written = True
                if store is not None:
                    store.write_run(result)
                    run_written = True
            except (EfsError, OSError) as error:
                # Any failure after preflight rolls every changed file back to
                # the previous complete, consistent layout.
                failures = []
                if snapshotted:
                    for name in changed:
                        snapshot = output_before.get(name, {"kind": "missing"})
                        try:
                            _restore_path(os.path.join(args.out, name), snapshot)
                        except OSError:
                            failures.append(name)
                    if store is not None and basis is None and basis_written:
                        try:
                            _restore_path(store.basis_path, basis_before)
                        except OSError:
                            failures.append("basis")
                    if run_path is not None and run_written:
                        try:
                            _restore_path(run_path, run_before)
                        except OSError:
                            failures.append("runs")
                if token is not None:
                    _remove_owner_if_token(args.out, token)
                if failures:
                    fail(
                        E.E_IO,
                        "/out",
                        "output rollback failed for: %s" % ",".join(sorted(failures)),
                    )
                if isinstance(error, OSError):
                    fail(
                        E.E_IO,
                        "/out",
                        "output publication failed and was rolled back",
                    )
                raise

    print(
        "EFS-06 close: period=%s status=%s voucher=%s details=%d vouchers=%d"
        % (
            result["periodId"],
            result["status"],
            result["voucherStatus"],
            result["totals"]["accountCount"],
            result["counts"]["vouchers"],
        )
    )
    if result["unclassifiedAccounts"]:
        print(
            "unclassified=%s"
            % ",".join(item["accountCode"] for item in result["unclassifiedAccounts"])
        )
    print("outputs are candidate/not-posted; review %s/summary.md" % args.out)
    return 0


@contextlib.contextmanager
def _null_context():
    yield


def run_basis(args):
    action = args.action
    if action not in ("init", "update", "show"):
        fail(E.E_INPUT_REQUIRED, "/action", "unsupported basis action")
    if not args.state:
        fail(E.E_INPUT_REQUIRED, "/state", "an explicit state root is required")
    if action == "show":
        company, ledger, currency = _resolve_identity(args)
        store = StateStore(args.state, company, ledger, currency)
        summary = store.show()
        print(
            "EFS-06 basis show: company=%s ledger=%s versions=%d latest=%s"
            % (
                summary["companyId"],
                summary["ledgerId"],
                summary["versionCount"],
                summary["latestEffectivePeriod"],
            )
        )
        for item in summary["versions"]:
            print(
                "  effective=%s revision=%d accounts=%d profit=%s"
                % (
                    item["effectivePeriod"],
                    item["revision"],
                    item["accountCount"],
                    item["profitAccountCode"],
                )
            )
        if args.out:
            out_path = os.path.join(args.out, "basis-summary.json")
            _assert_outside_install(args.out, "/out")
            _preflight_path(out_path, "/out/basis-summary.json")
            try:
                _write_json(out_path, summary)
            except OSError:
                fail(E.E_IO, "/out", "basis summary publication failed")
        return 0

    document = _load_document(args.input)
    company, ledger, currency = _resolve_identity(args, document)
    effective = document.effective_period or document.period_id
    if action == "update" and document.effective_period is None:
        fail(
            E.E_INPUT_REQUIRED,
            "/effectivePeriod",
            "an explicit effectivePeriod is required for basis update",
        )

    store = StateStore(args.state, company, ledger, currency)
    out_result_path = (
        os.path.join(args.out, "basis-update-result.json") if args.out else None
    )
    if out_result_path is not None:
        _assert_outside_install(args.out, "/out")
        _preflight_path(out_result_path, "/out/basis-update-result.json")
    _preflight_path(store.basis_path, "/basis")
    _preflight_lock_path(store.lock_path, "/state/.lock")
    basis_snapshot = _snapshot_path(store.basis_path)
    # Build and validate the whole candidate before taking the state lock, so a
    # rejected init/update never creates a lock or state directory.
    existing = store.read_basis()
    skip_write = False
    candidate = None
    result = None
    if action == "init":
        candidate = _basis_from_version(
            _build_version(document, effective, strict=True),
            company,
            ledger,
            currency,
        )
        if existing is not None:
            match = None
            for version in existing["versions"]:
                if version["effectivePeriod"] == effective:
                    match = version
                    break
            if match is not None and canonical_bytes(match) == canonical_bytes(
                candidate["versions"][0]
            ):
                skip_write = True
            else:
                fail(
                    ISSUE_BASIS_CONFLICT,
                    "/basis",
                    (
                        "a different basis already exists for this company and "
                        "ledger; use action=update with an explicit effectivePeriod"
                    ),
                )
        result = candidate["versions"][0]
    else:
        if existing is None:
            fail(
                ISSUE_BASIS_MISSING,
                "/basis",
                "no saved basis exists; run action=init first",
            )
        latest = existing["versions"][-1]
        if effective < latest["effectivePeriod"]:
            fail(
                ISSUE_BASIS_CONFLICT,
                "/effectivePeriod",
                "a new effectivePeriod cannot precede the latest saved version",
            )
        accounts = _merge_accounts(latest, document)
        profit = document.profit_account_code or latest["profitAccountCode"]
        accounts_map = {spec["code"]: spec for spec in accounts}
        profit_spec = accounts_map.get(profit)
        if profit_spec is None:
            fail(
                pc.ISSUE_PROFIT_ACCOUNT_INVALID,
                "/profitAccountCode",
                "the current-year-profit account is missing from the saved chart",
            )
        if profit_spec["classification"] != "balanceSheet":
            fail(
                pc.ISSUE_MAPPING_CONFLICT,
                "/profitAccountCode",
                "the current-year-profit account cannot be a profit-and-loss account",
            )
        if not profit_spec["enabled"] or not profit_spec["postable"]:
            fail(
                pc.ISSUE_PROFIT_ACCOUNT_INVALID,
                "/profitAccountCode",
                "the current-year-profit account is disabled or not directly postable",
            )
        if (
            document.profit_account_code is not None
            and profit_spec.get("source", "legacy") != "explicit"
        ):
            fail(
                pc.ISSUE_PROFIT_ACCOUNT_INVALID,
                "/profitAccountCode",
                (
                    "a newly selected current-year-profit account must come from "
                    "an explicit chart configuration"
                ),
            )
        version = {
            "effectivePeriod": effective,
            "revision": latest["revision"],
            "profitAccountCode": profit,
            "policy": dict(document.policy or latest["policy"]),
            "accounts": accounts,
        }
        if effective == latest["effectivePeriod"] and canonical_bytes(
            version
        ) == canonical_bytes(latest):
            skip_write = True
        else:
            if store.has_run_since(effective):
                fail(
                    ISSUE_BASIS_CONFLICT,
                    "/effectivePeriod",
                    (
                        "an archived result at or after this effective period "
                        "already uses the applicable version; choose a later "
                        "effectivePeriod to keep history unchanged"
                    ),
                )
            if effective == latest["effectivePeriod"]:
                versions = existing["versions"][:-1] + [version]
            else:
                version["revision"] = latest["revision"] + 1
                versions = existing["versions"] + [version]
            candidate = {
                "schemaVersion": BASIS_VERSION,
                "moduleVersion": MODULE_VERSION,
                "companyId": company,
                "ledgerId": ledger,
                "currency": currency,
                "versions": versions,
            }
        result = version

    if candidate is not None:
        validate_basis(candidate)
    with store.lock():
        current = store.read_basis()
        same = (existing is None and current is None) or (
            existing is not None
            and current is not None
            and canonical_bytes(current) == canonical_bytes(existing)
        )
        if not same:
            fail(
                ISSUE_BASIS_CONFLICT,
                "/basis",
                "the saved basis changed concurrently; retry the same command",
            )
        if not skip_write and action == "update" and store.has_run_since(effective):
            fail(
                ISSUE_BASIS_CONFLICT,
                "/effectivePeriod",
                (
                    "an archived result at or after this effective period now "
                    "exists; choose a later effectivePeriod"
                ),
            )
        if skip_write:
            changed = False
        else:
            try:
                changed = store.write_basis(validate_basis(candidate))
            except OSError:
                fail(E.E_IO, "/basis", "basis publication failed")
        if out_result_path is not None:
            payload = {
                "schemaVersion": SUMMARY_VERSION,
                "action": action,
                "companyId": company,
                "ledgerId": ledger,
                "effectivePeriod": result["effectivePeriod"],
                "revision": result["revision"],
                "accountCount": len(result["accounts"]),
                "changed": changed,
            }
            try:
                _write_json(out_result_path, payload)
            except (OSError, EfsError):
                if changed:
                    try:
                        _restore_path(store.basis_path, basis_snapshot)
                    except OSError as rollback_error:
                        fail(
                            E.E_IO,
                            "/out",
                            "basis summary publication and rollback failed: %s"
                            % rollback_error,
                        )
                fail(E.E_IO, "/out", "basis summary publication failed")

    print(
        "EFS-06 basis %s: company=%s ledger=%s effective=%s revision=%s %s"
        % (
            action,
            company,
            ledger,
            result["effectivePeriod"],
            result["revision"],
            "written" if changed else "unchanged (idempotent)",
        )
    )
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _stale_output_warning(args):
    if getattr(args, "command", None) != "close":
        return
    out = getattr(args, "out", None)
    if not out or not os.path.isdir(out):
        return
    names = [
        name
        for name in (
            "profit-close-batch-result.json",
            "voucher.json",
            "vouchers.json",
            "summary.md",
            "details.csv",
        )
        if os.path.isfile(os.path.join(out, name))
    ]
    if not names:
        return
    sys.stderr.write(
        "EFS_PROFIT_CLOSE_STALE_OUTPUT path=%s files=%s "
        "message=the rejected run did not complete successfully; the listed "
        "files may belong to a previous run or a rolled-back attempt and must "
        "not be used as this period's result without verification\n"
        % (out, ",".join(sorted(names)))
    )


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    parser = argparse.ArgumentParser(
        prog="profit_close.py",
        description=(
            "Batch profit close: remember account classification, compute the "
            "period closing and emit aggregated candidate vouchers."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    basis = sub.add_parser("basis", help="save / update / show reusable basis")
    basis.add_argument("--action", required=True, choices=("init", "update", "show"))
    basis.add_argument("--state", required=True)
    basis.add_argument("--input")
    basis.add_argument("--company")
    basis.add_argument("--ledger")
    basis.add_argument("--out")

    close = sub.add_parser("close", help="close one period from its trial balance")
    close.add_argument("--period")
    close.add_argument("--state")
    close.add_argument("--company")
    close.add_argument("--ledger")
    close.add_argument("--input")
    close.add_argument("--save-basis", action="store_true")
    close.add_argument("--out", required=True)

    args = parser.parse_args(argv)
    try:
        if args.command == "basis":
            return run_basis(args)
        return run_close(args)
    except EfsError as error:
        _stale_output_warning(args)
        sys.stderr.write(
            "EFS_PROFIT_CLOSE_FAILED code=%s path=%s message=%s\n"
            % (error.code, error.path, error.message)
        )
        print(
            json.dumps(
                {"decision": "rejected", "error": error.as_dict()},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 2


if __name__ == "__main__":
    sys.exit(main())

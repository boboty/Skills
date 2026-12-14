"""EFS-07 lightweight periodic-expense batch entry and business memory.

The module is the only writer of the account set's periodic business memory
(``basis.json`` and ``runs/<periodId>.json``) and the only batch orchestrator
for periodic expense accruals. It never re-implements the schedule, the status
rules or the quantization: every month of every item is computed through the
pure helpers exposed by :mod:`periodic_accrual_engine`
(``schedule_periods`` / ``schedule_status`` / ``schedule_occurrences_through``)
and the shared amount layer (``efs_core.amounts``).

Design boundaries:

* The periodic basis is versioned per ``effectivePeriod``. A target period ``P``
  only uses the latest revision whose ``effectivePeriod`` is not later than
  ``P``; a recorded change can therefore never silently rewrite an earlier
  month.
* A revision applies from its own ``effectivePeriod`` onward. The first
  revision of an item loaded through ``init`` describes the whole history, so
  the walk starts at its ``startPeriod``; an item added later starts at its
  ``effectivePeriod``. Saved runs are query archives, never an accumulation
  base.
* Cumulative accrual is recomputed month by month from the versioned terms, so
  an amount change produces a cumulative that equals the sum of the amounts
  actually in force at each occurrence.
* Business data lives outside the installation directory and the state root is
  realpath-normalised, so upgrades and path aliases cannot split or overwrite
  the memory. Every account set is isolated by company and ledger.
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

import month_end_snapshot as snap
import periodic_accrual_engine as engine
from efs_core import errors as E
from efs_core import ids
from efs_core.amounts import (
    format_amount,
    parse_amount_text,
    quantize_amount,
    rounding_delta,
    sum_decimals,
)
from efs_core.canonical import canonical_bytes, sha256_hex
from efs_core.errors import (
    E_AMOUNT_RANGE,
    E_VOUCHER_ENTRIES,
    E_VOUCHER_UNBALANCED,
    EfsError,
    fail,
)
from efs_core.fields import (
    check_fields,
    require_array,
    require_bool,
    require_enum,
    require_int,
    require_object,
    require_text,
)
from efs_core.identity import business_id, voucher_id
from efs_core.jsonstrict import load_path
from efs_core.voucher import VERSION_VOUCHER, Entry, build_candidate_voucher

try:  # POSIX advisory locking; the runtime targets POSIX hosts.
    import fcntl
except ImportError:  # pragma: no cover - exercised only on exotic hosts
    fcntl = None

MODULE = engine.MODULE
MODULE_VERSION = "1.1.0"
VERSION_BASIS = "efs/periodic-accrual-basis/v1"
VERSION_RESULT = "efs/periodic-accrual-batch-result/v1"
VERSION_SUMMARY = "efs/periodic-accrual-basis-summary/v1"

SOURCE_SYSTEM = "periodic-accrual-batch"
SOURCE_ID = "periodic-batch"
STATE_DIRNAME = "periodic-expense-accrual"
BASIS_NAME = "basis.json"
RUNS_DIRNAME = "runs"
LOCK_NAME = ".basis.lock"

ROUNDING_MODES = ("HALF_UP", "HALF_EVEN")
ACTIONS = ("init", "add", "update", "show")

E_BATCH_INPUT = "EFS_PERIODIC_BATCH_INPUT_INVALID"
E_BATCH_CONFLICT = "EFS_PERIODIC_BATCH_CONFLICT"
E_BATCH_DUPLICATE = "EFS_PERIODIC_BATCH_DUPLICATE_ITEM"
E_BATCH_IDENTITY = "EFS_PERIODIC_BATCH_IDENTITY_MISMATCH"
E_BATCH_LAYOUT = "EFS_PERIODIC_BATCH_STATE_LAYOUT"
E_BATCH_STATE = "EFS_PERIODIC_BATCH_STATE_INVALID"
E_BATCH_LOCK = "EFS_PERIODIC_BATCH_LOCK_TIMEOUT"
E_BATCH_BASIS_MISSING = "EFS_PERIODIC_BATCH_BASIS_MISSING"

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
POLICY_FIELDS = ("scale", "rounding")
ITEM_FIELDS = (
    "itemId",
    "itemName",
    "version",
    "expenseScope",
    "nature",
    "startPeriod",
    "endPeriod",
    "frequency",
    "amountPerOccurrence",
    "expenseAccountCode",
    "accrualAccountCode",
    "reversalPolicy",
    "effectivePeriod",
)
ACCOUNT_FIELDS = ("code", "name")
BASIS_FIELDS = (
    "schemaVersion",
    "moduleVersion",
    "companyId",
    "ledgerId",
    "currency",
    "policy",
    "accounts",
    "items",
)
RECORD_FIELDS = (
    "itemId",
    "firstApplicablePeriod",
    "historyFromStart",
    "revisions",
)
REVISION_FIELDS = (
    "effectivePeriod",
    "itemName",
    "sourceVersion",
    "expenseScope",
    "nature",
    "startPeriod",
    "endPeriod",
    "frequency",
    "amountPerOccurrence",
    "expenseAccountCode",
    "accrualAccountCode",
    "reversalPolicy",
)
REVISION_REQUIRED_FIELDS = tuple(
    field for field in REVISION_FIELDS if field != "sourceVersion"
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


def _amount_text(value, path):
    """Parse a positive decimal amount string and keep its lexical form."""
    amount = parse_amount_text(value, path)
    if amount <= 0:
        fail(
            engine.E_PERIODIC_AMOUNT_INVALID,
            path,
            "the per-occurrence amount must be positive",
        )
    return value


def _parse_policy(obj, path):
    require_object(obj, path)
    check_fields(obj, POLICY_FIELDS, path)
    scale = require_int(obj["scale"], path + "/scale", minimum=0)
    rounding = require_enum(obj["rounding"], ROUNDING_MODES, path + "/rounding")
    return {"scale": scale, "rounding": rounding}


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


def _deterministic_uuid(*parts):
    digest = bytearray(hashlib.sha256(canonical_bytes(list(parts))).digest()[:16])
    digest[6] = (digest[6] & 0x0F) | 0x40
    digest[8] = (digest[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(digest)))


# ---------------------------------------------------------------------------
# Item row normalisation
# ---------------------------------------------------------------------------


def _parse_item_row(obj, path, require_full):
    """Parse one input row into a partial fact set (``_MISSING`` when absent)."""
    require_object(obj, path)
    required = (
        (
            "itemId",
            "expenseScope",
            "nature",
            "startPeriod",
            "endPeriod",
            "frequency",
            "amountPerOccurrence",
        )
        if require_full
        else ("itemId",)
    )
    check_fields(obj, required, path, allowed=ITEM_FIELDS)
    row = {
        "itemId": ids.require_id(obj["itemId"], path + "/itemId"),
        "path": path,
    }
    row["itemName"] = obj.get("itemName", _MISSING)
    if row["itemName"] is not _MISSING:
        row["itemName"] = _optional_text(row["itemName"], path + "/itemName")
    row["version"] = obj.get("version", _MISSING)
    if row["version"] is not _MISSING:
        row["version"] = require_text(row["version"], path + "/version")
    row["expenseScope"] = obj.get("expenseScope", _MISSING)
    if row["expenseScope"] is not _MISSING:
        row["expenseScope"] = require_text(
            row["expenseScope"], path + "/expenseScope"
        )
    row["nature"] = obj.get("nature", _MISSING)
    if row["nature"] is not _MISSING:
        row["nature"] = require_enum(row["nature"], engine.NATURES, path + "/nature")
    for key in ("startPeriod", "endPeriod", "effectivePeriod"):
        value = obj.get(key, _MISSING)
        row[key] = (
            _MISSING if value is _MISSING else _period(value, path + "/" + key)
        )
    row["frequency"] = obj.get("frequency", _MISSING)
    if row["frequency"] is not _MISSING:
        row["frequency"] = require_enum(
            row["frequency"], engine.FREQUENCIES, path + "/frequency"
        )
    row["amountPerOccurrence"] = obj.get("amountPerOccurrence", _MISSING)
    if row["amountPerOccurrence"] is not _MISSING:
        row["amountPerOccurrence"] = _amount_text(
            row["amountPerOccurrence"], path + "/amountPerOccurrence"
        )
    for key in ("expenseAccountCode", "accrualAccountCode"):
        value = obj.get(key, _MISSING)
        if value is _MISSING:
            row[key] = _MISSING
        elif value is None:
            row[key] = None
        else:
            row[key] = ids.require_id(value, path + "/" + key)
    row["reversalPolicy"] = obj.get("reversalPolicy", _MISSING)
    if row["reversalPolicy"] is not _MISSING:
        row["reversalPolicy"] = require_enum(
            row["reversalPolicy"], engine.REVERSAL_POLICIES, path + "/reversalPolicy"
        )
    return row


def _pick(row, base, key):
    value = row[key]
    if value is not _MISSING:
        return value
    if base is not None:
        return base[key]
    return _MISSING


def _resolve_revision(row, base, policy, document_effective):
    """Build the stored revision for one item row.

    ``base`` is the revision being amended/extended (``None`` for a new item).
    Every term that can change the numbers is validated here so a later
    computation can trust the stored revision without guessing.
    """
    path = row["path"]
    scope = _pick(row, base, "expenseScope")
    if scope is _MISSING:
        fail(E_BATCH_INPUT, path + "/expenseScope", "expenseScope is required")
    nature = _pick(row, base, "nature")
    if nature is _MISSING:
        fail(E_BATCH_INPUT, path + "/nature", "nature is required")
    if nature not in engine.SUPPORTED_NATURES:
        fail(
            engine.E_PERIODIC_NATURE_UNSUPPORTED,
            path + "/nature",
            "payment and amortization items are not periodic accruals",
        )
    start = _pick(row, base, "startPeriod")
    end = _pick(row, base, "endPeriod")
    if start is _MISSING:
        fail(E_BATCH_INPUT, path + "/startPeriod", "startPeriod is required")
    if end is _MISSING:
        fail(E_BATCH_INPUT, path + "/endPeriod", "endPeriod is required")
    if snap.month_index(end) < snap.month_index(start):
        fail(
            engine.E_PERIODIC_TERM_INVALID,
            path + "/endPeriod",
            "endPeriod precedes startPeriod",
        )
    frequency = _pick(row, base, "frequency")
    if frequency is _MISSING:
        fail(E_BATCH_INPUT, path + "/frequency", "frequency is required")
    amount = _pick(row, base, "amountPerOccurrence")
    if amount is _MISSING:
        fail(
            E_BATCH_INPUT,
            path + "/amountPerOccurrence",
            "amountPerOccurrence is required",
        )
    reversal = _pick(row, base, "reversalPolicy")
    if reversal is _MISSING:
        reversal = "NONE"
    if reversal not in engine.SUPPORTED_REVERSAL_POLICIES:
        fail(
            engine.E_PERIODIC_REVERSAL_UNSUPPORTED,
            path + "/reversalPolicy",
            "this module never posts an automatic reversal or offset",
        )
    accounts = {}
    for key in ("expenseAccountCode", "accrualAccountCode"):
        value = row[key]
        if value is _MISSING:
            value = base[key] if base is not None else None
        accounts[key] = value
    effective = row["effectivePeriod"]
    if effective is _MISSING:
        effective = document_effective
    if effective is None:
        effective = start
    name = _pick(row, base, "itemName")
    if row["version"] is not _MISSING:
        source_version = row["version"]
    elif base is not None:
        source_version = base["sourceVersion"]
    else:
        source_version = None
    return {
        "effectivePeriod": effective,
        "itemName": None if name is _MISSING else name,
        "sourceVersion": source_version,
        "expenseScope": scope,
        "nature": nature,
        "startPeriod": start,
        "endPeriod": end,
        "frequency": frequency,
        "amountPerOccurrence": amount,
        "expenseAccountCode": accounts["expenseAccountCode"],
        "accrualAccountCode": accounts["accrualAccountCode"],
        "reversalPolicy": reversal,
    }


def _row_effective(row, document, required=False):
    value = row["effectivePeriod"]
    if value is not _MISSING:
        return value
    value = document["effectivePeriod"]
    if value is None and required:
        fail(
            E_BATCH_INPUT,
            row["path"] + "/effectivePeriod",
            "effectivePeriod is required for add and update",
        )
    return value


# ---------------------------------------------------------------------------
# Document parsing
# ---------------------------------------------------------------------------


def parse_batch_document(obj, action):
    """Normalise one batch JSON document for ``init`` / ``add`` / ``update``."""
    path = "/"
    require_object(obj, path)
    require_full = action in ("init", "add")
    required = ["schemaVersion", "companyId", "ledgerId", "currency", "periodId", "items"]
    if action == "init":
        required.append("policy")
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
    effective = obj.get("effectivePeriod")
    document_effective = (
        None if effective is None else _period(effective, "/effectivePeriod")
    )
    policy = _parse_policy(obj["policy"], "/policy") if "policy" in obj else None
    accounts = _parse_accounts(obj.get("accounts"), "/accounts")
    items = require_array(obj["items"], "/items")
    if not items:
        fail(E_BATCH_INPUT, "/items", "at least one item is required")
    rows = []
    seen = set()
    for index, raw in enumerate(items):
        row = _parse_item_row(raw, "/items/%d" % index, require_full)
        if row["itemId"] in seen:
            fail(
                E_BATCH_DUPLICATE,
                "/items/%d/itemId" % index,
                "duplicate itemId",
            )
        seen.add(row["itemId"])
        rows.append(row)
    return {
        "companyId": company,
        "ledgerId": ledger,
        "currency": currency,
        "periodId": document_period,
        "effectivePeriod": document_effective,
        "policy": policy,
        "accounts": accounts,
        "rows": rows,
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
        if row["itemId"] in seen:  # pragma: no cover - guarded by the parser
            fail(E_BATCH_DUPLICATE, row["path"] + "/itemId", "duplicate itemId")
        seen.add(row["itemId"])
        revision = _resolve_revision(
            row,
            None,
            policy,
            doc["effectivePeriod"],
        )
        first_applicable = revision["startPeriod"]
        revisions = [revision]
        if snap.month_index(revision["effectivePeriod"]) > snap.month_index(
            first_applicable
        ):
            # The first version describes the item from ``startPeriod``. Keep
            # that history as its own version so a later amendment at the
            # explicit effective period cannot rewrite the earlier months.
            history = dict(revision)
            history["effectivePeriod"] = first_applicable
            revisions = [history, revision]
        records.append(
            {
                "itemId": row["itemId"],
                "firstApplicablePeriod": first_applicable,
                "historyFromStart": True,
                "revisions": revisions,
            }
        )
    records.sort(key=lambda item: item["itemId"])
    return {
        "schemaVersion": VERSION_BASIS,
        "moduleVersion": MODULE_VERSION,
        "companyId": doc["companyId"],
        "ledgerId": doc["ledgerId"],
        "currency": doc["currency"],
        "policy": policy,
        "accounts": doc["accounts"],
        "items": records,
    }


def _latest_revision(record):
    return record["revisions"][-1]


def _changed_fields(left, right):
    return sorted(key for key in REVISION_FIELDS if left.get(key) != right.get(key))


def _mode_add(basis, doc):
    if doc["policy"] is not None and doc["policy"] != basis["policy"]:
        fail(
            E_BATCH_CONFLICT,
            "/policy",
            "the account set policy is established by init and cannot change through add",
        )
    by_id = {record["itemId"]: record for record in basis["items"]}
    merged = list(basis["items"])
    changed = False
    for row in doc["rows"]:
        item_effective = _row_effective(row, doc, required=True)
        candidate = _resolve_revision(
            row,
            None,
            basis["policy"],
            item_effective,
        )
        if row["itemId"] in by_id:
            existing = by_id[row["itemId"]]
            # Replaying the original add is idempotent even after later
            # revisions were appended; the historical revision is still there.
            if any(candidate == revision for revision in existing["revisions"]):
                continue
            base_revision = next(
                (
                    revision
                    for revision in existing["revisions"]
                    if revision["effectivePeriod"] == candidate["effectivePeriod"]
                ),
                existing["revisions"][-1],
            )
            fail(
                E_BATCH_CONFLICT,
                row["path"] + "/itemId",
                (
                    "item %s already exists with different facts (%s); list it "
                    "under action=update to record a change"
                    % (
                        row["itemId"],
                        ", ".join(
                            _changed_fields(candidate, base_revision)
                        ),
                    )
                ),
            )
        record = {
            "itemId": row["itemId"],
            "firstApplicablePeriod": item_effective,
            "historyFromStart": False,
            "revisions": [candidate],
        }
        merged.append(record)
        by_id[record["itemId"]] = record
        changed = True
    merged.sort(key=lambda item: item["itemId"])
    # A pure replay must not write back the input's chart table over a newer
    # stored one; only a batch that actually adds items adopts its accounts.
    return _with_items(
        basis, merged, doc["accounts"] if changed else basis["accounts"]
    )


def _mode_update(basis, doc):
    if doc["policy"] is not None and doc["policy"] != basis["policy"]:
        fail(
            E_BATCH_CONFLICT,
            "/policy",
            "the account set policy cannot change through update",
        )
    by_id = {record["itemId"]: record for record in basis["items"]}
    merged = []
    changed = False
    for record in basis["items"]:
        row = next(
            (item for item in doc["rows"] if item["itemId"] == record["itemId"]),
            None,
        )
        if row is None:
            merged.append(record)
            continue
        effective = _row_effective(row, doc, required=True)
        latest = _latest_revision(record)
        if snap.month_index(effective) < snap.month_index(latest["effectivePeriod"]):
            fail(
                E_BATCH_CONFLICT,
                row["path"] + "/effectivePeriod",
                (
                    "effectivePeriod %s precedes the latest recorded revision %s for "
                    "item %s"
                    % (effective, latest["effectivePeriod"], record["itemId"])
                ),
            )
        revision = _resolve_revision(
            row,
            latest,
            basis["policy"],
            effective,
        )
        revisions = list(record["revisions"])
        same_calc = {
            key: value for key, value in revision.items() if key != "effectivePeriod"
        } == {
            key: value for key, value in latest.items() if key != "effectivePeriod"
        }
        if revision == latest:
            # Only the currently effective revision makes this an idempotent
            # replay. Matching an older, superseded revision is an explicit
            # instruction (for example restoring the original amount) and must
            # be appended so it becomes effective.
            revisions = list(record["revisions"])
        elif (
            snap.month_index(effective)
            > snap.month_index(latest["effectivePeriod"])
            and same_calc
        ):
            # A pure effective-period bump without a fact change is not a new
            # revision; keep the memory minimal.
            revisions = list(record["revisions"])
        else:
            # A same-effective amendment appends a newer revision at the same
            # period. The later revision is the one in force, while the older
            # facts stay available so the original ``add`` replays unchanged.
            revisions.append(revision)
        merged.append(
            {
                "itemId": record["itemId"],
                "firstApplicablePeriod": record["firstApplicablePeriod"],
                "historyFromStart": record["historyFromStart"],
                "revisions": revisions,
            }
        )
        if revisions != record["revisions"]:
            changed = True
    unknown = [row for row in doc["rows"] if row["itemId"] not in by_id]
    if unknown:
        fail(
            E_BATCH_CONFLICT,
            unknown[0]["path"] + "/itemId",
            "item %s is not recorded; use action=add" % unknown[0]["itemId"],
        )
    merged.sort(key=lambda item: item["itemId"])
    return _with_items(
        basis, merged, doc["accounts"] if changed else basis["accounts"]
    )


def _with_items(basis, items, accounts):
    return {
        "schemaVersion": VERSION_BASIS,
        "moduleVersion": MODULE_VERSION,
        "companyId": basis["companyId"],
        "ledgerId": basis["ledgerId"],
        "currency": basis["currency"],
        "policy": basis["policy"],
        "accounts": accounts or basis["accounts"],
        "items": items,
    }


def _validate_stored_revision(raw, path, policy):
    revision = dict(raw)
    revision["effectivePeriod"] = _period(
        raw["effectivePeriod"], path + "/effectivePeriod"
    )
    revision["itemName"] = _optional_text(raw["itemName"], path + "/itemName")
    revision["sourceVersion"] = _optional_text(
        raw.get("sourceVersion"), path + "/sourceVersion"
    )
    revision["expenseScope"] = require_text(
        raw["expenseScope"], path + "/expenseScope"
    )
    revision["nature"] = require_enum(
        raw["nature"], engine.NATURES, path + "/nature"
    )
    if revision["nature"] not in engine.SUPPORTED_NATURES:
        fail(
            E_BATCH_STATE,
            path + "/nature",
            "the stored basis contains an unsupported nature",
        )
    revision["startPeriod"] = _period(raw["startPeriod"], path + "/startPeriod")
    revision["endPeriod"] = _period(raw["endPeriod"], path + "/endPeriod")
    if snap.month_index(revision["endPeriod"]) < snap.month_index(
        revision["startPeriod"]
    ):
        fail(
            E_BATCH_STATE,
            path + "/endPeriod",
            "the stored endPeriod precedes startPeriod",
        )
    revision["frequency"] = require_enum(
        raw["frequency"], engine.FREQUENCIES, path + "/frequency"
    )
    revision["amountPerOccurrence"] = _amount_text(
        raw["amountPerOccurrence"], path + "/amountPerOccurrence"
    )
    for key in ("expenseAccountCode", "accrualAccountCode"):
        value = raw[key]
        revision[key] = (
            None if value is None else ids.require_id(value, path + "/" + key)
        )
    revision["reversalPolicy"] = require_enum(
        raw["reversalPolicy"], engine.REVERSAL_POLICIES, path + "/reversalPolicy"
    )
    if revision["reversalPolicy"] not in engine.SUPPORTED_REVERSAL_POLICIES:
        fail(
            E_BATCH_STATE,
            path + "/reversalPolicy",
            "the stored basis contains an unsupported reversal policy",
        )
    return revision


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
    accounts = _parse_accounts(obj.get("accounts"), path + "/accounts")
    items = []
    seen = set()
    for index, raw in enumerate(require_array(obj["items"], path + "/items")):
        item_path = "%s/items/%d" % (path, index)
        require_object(raw, item_path)
        check_fields(raw, RECORD_FIELDS, item_path)
        item_id = ids.require_id(raw["itemId"], item_path + "/itemId")
        if item_id in seen:
            fail(E_BATCH_STATE, item_path + "/itemId", "duplicate stored itemId")
        seen.add(item_id)
        first_applicable = _period(
            raw["firstApplicablePeriod"], item_path + "/firstApplicablePeriod"
        )
        history_from_start = require_bool(
            raw["historyFromStart"], item_path + "/historyFromStart"
        )
        revisions = []
        last_index = None
        for rindex, raw_revision in enumerate(
            require_array(raw["revisions"], item_path + "/revisions")
        ):
            rpath = "%s/revisions/%d" % (item_path, rindex)
            require_object(raw_revision, rpath)
            check_fields(
                raw_revision,
                REVISION_REQUIRED_FIELDS,
                rpath,
                allowed=REVISION_FIELDS,
            )
            revision = _validate_stored_revision(raw_revision, rpath, policy)
            index_value = snap.month_index(revision["effectivePeriod"])
            if last_index is not None and index_value < last_index:
                fail(
                    E_BATCH_STATE,
                    rpath + "/effectivePeriod",
                    "item revisions must be in non-decreasing effective order",
                )
            last_index = index_value
            revisions.append(revision)
        if not revisions:
            fail(E_BATCH_STATE, item_path + "/revisions", "an item needs a revision")
        items.append(
            {
                "itemId": item_id,
                "firstApplicablePeriod": first_applicable,
                "historyFromStart": history_from_start,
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
        "accounts": accounts,
        "items": items,
    }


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


def resolve_state_root(value):
    """Resolve a state root, refusing anything inside the installation tree."""
    if not value:
        fail(E.E_INPUT_REQUIRED, "/state", "an explicit state root is required")
    resolved = os.path.realpath(os.path.abspath(value))
    install = _installation_root()
    current = os.sep
    for part in resolved.split(os.sep):
        if not part:
            continue
        current = os.path.join(current, part)
        if os.path.exists(current) and not os.path.isdir(current):
            fail(
                E_BATCH_LAYOUT,
                "/state",
                "the state root or one of its existing ancestors is not a directory",
            )
    if (
        resolved == install
        or resolved.startswith(install + os.sep)
        or _physically_inside(resolved, install)
    ):
        fail(
            E_BATCH_LAYOUT,
            "/state",
            (
                "the state root must live outside the skill installation directory; "
                "business memory inside the package would be lost on upgrade"
            ),
        )
    return resolved


def _within(path, root):
    return path == root or path.startswith(root + os.sep)


def _physically_inside(path, ancestor):
    """Whether ``path`` is ``ancestor`` or below it by inode, not by spelling.

    ``realpath`` preserves the caller's case spelling on a case-insensitive
    volume, so a same-inode alias of the installation can pass a string prefix
    check. This walks the existing prefix of ``path`` and compares every
    ancestor with ``os.path.samefile``.
    """
    if not os.path.isdir(ancestor):
        return False
    probe = os.path.realpath(path)
    while not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    while True:
        try:
            if os.path.samefile(probe, ancestor):
                return True
        except OSError:
            pass
        parent = os.path.dirname(probe)
        if parent == probe:
            return False
        probe = parent


def _encode_identity(value, force=False):
    """Encode one account-set identifier as a collision-free directory name.

    ``demo-acme`` and ``DEMO-ACME`` are different identities that the same
    case-insensitive volume maps to one directory. All-lowercase identifiers
    keep their historical path; an identifier containing uppercase letters is
    stored as ``~<lower-length-hex>-<lower>-<case-mask-hex>`` (``~`` is not a
    legal identifier character, so the two namespaces cannot collide).
    """
    safe = (
        value == value.lower()
        and value not in (".", "..")
        and os.sep not in value
        and (os.altsep is None or os.altsep not in value)
    )
    if safe and not force:
        return value
    lower = value.lower()
    mask = 0
    for index, char in enumerate(value):
        if char.isupper():
            mask |= 1 << index
    return "~%x-%s-%x" % (len(lower), lower, mask)


def _basis_identity(path):
    """Return ``(companyId, ledgerId)`` from a valid stored basis, else ``None``.

    Auto-discovery must not count a neighbouring file that merely carries two
    identity-looking strings; the complete stored basis is validated first.
    """
    try:
        raw = load_path(path)
    except EfsError:
        return None
    if type(raw) is not dict:
        return None
    try:
        validated = validate_basis(raw)
    except EfsError:
        return None
    return validated["companyId"], validated["ledgerId"]


def _company_identity_under(path):
    if not os.path.isdir(path):
        return None
    try:
        entries = os.listdir(path)
    except OSError:
        return None
    for entry in entries:
        basis = os.path.join(path, entry, STATE_DIRNAME, BASIS_NAME)
        if os.path.isfile(basis):
            identity = _basis_identity(basis)
            if identity is not None:
                return identity
    collapsed = os.path.join(path, STATE_DIRNAME, BASIS_NAME)
    if os.path.isfile(collapsed):
        return _basis_identity(collapsed)
    return None


def _ledger_identity_under(path):
    basis = os.path.join(path, STATE_DIRNAME, BASIS_NAME)
    if os.path.isfile(basis):
        return _basis_identity(basis)
    return None


def _company_valid(path, company_id):
    occupied = _company_identity_under(path)
    return occupied is not None and occupied[0] == company_id


def _ledger_valid(path, company_id, ledger_id):
    occupied = _ledger_identity_under(path)
    return occupied is not None and occupied == (company_id, ledger_id)


def _legacy_literal(parent, identity):
    try:
        names = os.listdir(parent)
    except OSError:
        return None
    path = os.path.join(parent, identity)
    if identity in names and os.path.isdir(path):
        return identity
    return None


def _unique(names):
    seen = []
    for name in names:
        if name not in seen:
            seen.append(name)
    return seen


def _company_candidates(root, company_id):
    primary = _encode_identity(company_id)
    names = [primary]
    if primary == company_id:
        forced = _encode_identity(company_id, force=True)
        if forced != primary:
            names.append(forced)
    else:
        legacy = _legacy_literal(root, company_id)
        if legacy is not None:
            names.append(legacy)
    return _unique(names)


def _ledger_candidates(company_path, company_id, ledger_id):
    primary = _encode_identity(ledger_id)
    names = [primary]
    if primary == ledger_id:
        forced = _encode_identity(ledger_id, force=True)
        if forced != primary:
            names.append(forced)
    else:
        legacy = _legacy_literal(company_path, ledger_id)
        if legacy is not None:
            names.append(legacy)
    names = _unique(names)
    if _ledger_identity_under(company_path) == (company_id, ledger_id):
        names.append(None)
    return names


def _pick_existing_component(parent, names, company_id, ledger_id=None):
    """First candidate that exists and is not owned by another identity."""
    for name in names:
        if name is None:
            if os.path.isdir(parent):
                return None
            continue
        path = os.path.join(parent, name)
        if not os.path.exists(path):
            return name
        if not os.path.isdir(path):
            continue
        occupied = (
            _company_identity_under(path)
            if ledger_id is None
            else _ledger_identity_under(path)
        )
        if occupied is None:
            return name
        if ledger_id is None:
            if occupied[0] == company_id:
                return name
        elif occupied == (company_id, ledger_id):
            return name
    return names[0]


def _resolve_account_path(root, company_id, ledger_id):
    """Resolve the full ``(companyId, ledgerId)`` identity to its actual path.

    Company and ledger are chosen together: a company directory that holds a
    valid basis for one ledger must not shadow another ledger that lives under
    a different encoded company directory. Valid bases are preferred by a
    deterministic candidate order; a new account set is then created in the
    first non-conflicting candidate.
    """
    company_names = _company_candidates(root, company_id)
    for company_name in company_names:
        company_path = os.path.join(root, company_name)
        if not os.path.isdir(company_path):
            continue
        for ledger_name in _ledger_candidates(
            company_path, company_id, ledger_id
        ):
            if ledger_name is None:
                if _ledger_identity_under(company_path) == (
                    company_id,
                    ledger_id,
                ):
                    return company_name, None
            elif _ledger_valid(
                os.path.join(company_path, ledger_name),
                company_id,
                ledger_id,
            ):
                return company_name, ledger_name
    company_name = _pick_existing_component(
        root, company_names, company_id
    )
    company_path = os.path.join(root, company_name)
    ledger_name = _pick_existing_component(
        company_path,
        _ledger_candidates(company_path, company_id, ledger_id),
        company_id,
        ledger_id,
    )
    return company_name, ledger_name


def _resolved_basis_path(root, company_id, ledger_id):
    """Physical basis path a supported request would actually use."""
    company_name, ledger_name = _resolve_account_path(
        root, company_id, ledger_id
    )
    if ledger_name is None:
        return os.path.join(root, company_name, STATE_DIRNAME, BASIS_NAME)
    return os.path.join(
        root, company_name, ledger_name, STATE_DIRNAME, BASIS_NAME
    )


def _guard_basis_chain(root, basis, install):
    """Apply the same managed-path guard the explicit entry uses."""
    relative = os.path.relpath(basis, root)
    if relative == os.pardir or relative.startswith(os.pardir + os.sep):
        fail(E_BATCH_LAYOUT, "/basis", "basis is outside the state root")
    parts = relative.split(os.sep)
    current = root
    for part in parts[:-1]:
        current = os.path.join(current, part)
        _guard_state_path(current, root, install, "/state", kind="dir")
    _guard_state_path(basis, root, install, "/basis", kind="file")
    directory = os.path.dirname(basis)
    _guard_state_path(
        os.path.join(directory, LOCK_NAME),
        root,
        install,
        "/state",
        kind="file",
    )
    runs = os.path.join(directory, RUNS_DIRNAME)
    _guard_state_path(runs, root, install, "/runs", kind="dir")


def _is_resolvable_basis(root, basis, identity):
    install = _installation_root()
    try:
        _guard_basis_chain(root, basis, install)
    except EfsError:
        return False
    resolved = _resolved_basis_path(root, identity[0], identity[1])
    try:
        _guard_basis_chain(root, resolved, install)
        return os.path.samefile(resolved, basis)
    except (EfsError, OSError):
        return False


def _guard_state_path(path, root, install, label="/state", kind=None):
    """Reject a managed state path that could write into the installation.

    ``realpath`` alone is not enough: a symbolic link in any derived ledger
    component (or a linked ``runs`` directory, basis file or lock file) could
    redirect a write back into the installed Skill. Every managed path is
    therefore resolved, required to stay under the authorised state root and
    rejected when it is a symbolic link or resolves inside the installation.
    """
    if os.path.islink(path):
        fail(
            E_BATCH_LAYOUT,
            label,
            "managed state directories and files must not be symbolic links",
        )
    if kind == "dir" and os.path.exists(path) and not os.path.isdir(path):
        fail(
            E_BATCH_LAYOUT,
            label,
            "the managed state path is not a directory",
        )
    if kind == "file" and os.path.exists(path) and not os.path.isfile(path):
        fail(
            E_BATCH_LAYOUT,
            label,
            "the managed state path is not a regular file",
        )
    real = os.path.realpath(path)
    if real == install or _within(real, install):
        fail(
            E_BATCH_LAYOUT,
            label,
            "the managed state path resolves inside the skill installation directory",
        )
    if not _within(real, root):
        fail(
            E_BATCH_LAYOUT,
            label,
            "the managed state path resolves outside the state root",
        )
    if _physically_inside(path, install):
        fail(
            E_BATCH_LAYOUT,
            label,
            "the managed state path resolves inside the skill installation directory",
        )
    return real


def _atomic_write(path, data):
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    temp = os.path.join(
        directory,
        ".%s.tmp.%d.%s" % (os.path.basename(path), os.getpid(), uuid.uuid4().hex),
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
    """One account set's periodic business memory under an explicit root."""

    def __init__(self, root, company_id, ledger_id, currency=None):
        self.root = resolve_state_root(root)
        self.install = _installation_root()
        self.company_id = ids.require_id(company_id, "/companyId")
        self.ledger_id = ids.require_id(ledger_id, "/ledgerId")
        self.currency = (
            None if currency is None else ids.require_currency(currency, "/currency")
        )
        self.company_dir, self.ledger_dir = _resolve_account_path(
            self.root, self.company_id, self.ledger_id
        )
        company_path = os.path.join(self.root, self.company_dir)
        directory = self.root
        components = [self.company_dir]
        if self.ledger_dir is not None:
            components.append(self.ledger_dir)
        components.append(STATE_DIRNAME)
        for name in components:
            directory = os.path.join(directory, name)
            _guard_state_path(directory, self.root, self.install, kind="dir")
        self.directory = directory
        self.basis_path = os.path.join(self.directory, BASIS_NAME)
        self.lock_path = os.path.join(self.directory, LOCK_NAME)
        # Reject escaped/linked managed paths before any read or write.
        _guard_state_path(
            self.basis_path, self.root, self.install, "/basis", kind="file"
        )
        _guard_state_path(
            self.lock_path, self.root, self.install, "/state", kind="file"
        )
        _guard_state_path(
            os.path.join(self.directory, RUNS_DIRNAME),
            self.root,
            self.install,
            "/runs",
            kind="dir",
        )

    @contextlib.contextmanager
    def lock(self, timeout=30.0):
        os.makedirs(self.directory, exist_ok=True)
        _guard_state_path(
            self.directory, self.root, self.install, kind="dir"
        )
        if fcntl is not None:
            _guard_state_path(
                self.lock_path, self.root, self.install, kind="file"
            )
            flags = os.O_RDWR | os.O_CREAT
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            try:
                descriptor = os.open(self.lock_path, flags, 0o600)
            except OSError:
                fail(
                    E_BATCH_LAYOUT,
                    "/state",
                    "the state lock path is not a regular file",
                )
            handle = os.fdopen(descriptor, "a+b")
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
        _guard_state_path(marker, self.root, self.install, kind="file")
        deadline = time.time() + timeout
        while True:
            try:
                descriptor = os.open(
                    marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600
                )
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
        _guard_state_path(
            self.basis_path, self.root, self.install, "/basis", kind="file"
        )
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
        _guard_state_path(
            self.basis_path, self.root, self.install, "/basis", kind="file"
        )
        data = canonical_bytes(basis) + b"\n"
        if os.path.isfile(self.basis_path):
            with open(self.basis_path, "rb") as handle:
                if handle.read() == data:
                    return False
        _atomic_write(self.basis_path, data)
        return True

    def run_path(self, period_id):
        runs = os.path.join(self.directory, RUNS_DIRNAME)
        _guard_state_path(runs, self.root, self.install, "/runs", kind="dir")
        path = os.path.join(runs, period_id + ".json")
        _guard_state_path(path, self.root, self.install, "/runs", kind="file")
        return path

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
        items = []
        for record in basis["items"]:
            revision = _latest_revision(record)
            items.append(
                {
                    "itemId": record["itemId"],
                    "itemName": revision["itemName"],
                    "sourceVersion": revision["sourceVersion"],
                    "firstApplicablePeriod": record["firstApplicablePeriod"],
                    "historyFromStart": record["historyFromStart"],
                    "effectivePeriod": revision["effectivePeriod"],
                    "expenseScope": revision["expenseScope"],
                    "nature": revision["nature"],
                    "startPeriod": revision["startPeriod"],
                    "endPeriod": revision["endPeriod"],
                    "frequency": revision["frequency"],
                    "amountPerOccurrence": revision["amountPerOccurrence"],
                    "expenseAccountCode": revision["expenseAccountCode"],
                    "accrualAccountCode": revision["accrualAccountCode"],
                    "reversalPolicy": revision["reversalPolicy"],
                    "revisionCount": len(record["revisions"]),
                    "accountsComplete": bool(
                        revision["expenseAccountCode"]
                        and revision["accrualAccountCode"]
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
            "itemCount": len(items),
            "items": items,
        }


# ---------------------------------------------------------------------------
# Batch computation
# ---------------------------------------------------------------------------


def _select_revision(record, period_id):
    target = snap.month_index(period_id)
    selected = None
    for revision in record["revisions"]:
        if snap.month_index(revision["effectivePeriod"]) <= target:
            selected = revision
    if selected is None and (
        record["historyFromStart"]
        or target >= snap.month_index(record["firstApplicablePeriod"])
    ):
        # The first revision describes the item's whole history for ``init``.
        selected = record["revisions"][0]
    return selected


def _revision_for_month(record, period_id):
    return _select_revision(record, period_id)


def _per_amount(revision, policy, path, require_positive=True):
    amount = quantize_amount(
        parse_amount_text(revision["amountPerOccurrence"], path),
        policy["scale"],
        policy["rounding"],
        path,
    )
    if require_positive and amount <= 0:
        fail(
            engine.E_PERIODIC_AMOUNT_INVALID,
            path,
            "the per-occurrence amount quantizes to zero at the policy scale",
        )
    return amount


def _walk_cumulative(record, period_id, policy):
    """Sum the quantized amount actually in force at every occurrence <= P."""
    query = snap.month_index(period_id)
    candidates = [
        max(snap.month_index(revision["startPeriod"]),
            snap.month_index(revision["effectivePeriod"]))
        for revision in record["revisions"]
        if snap.month_index(revision["effectivePeriod"]) <= query
    ]
    first = (
        min(candidates)
        if candidates
        else snap.month_index(record["firstApplicablePeriod"])
    )
    if query < first:
        return quantize_amount(
            decimal.Decimal(0), policy["scale"], policy["rounding"]
        ), 0, None, []
    amounts = []
    excluded = []
    last = None
    for index in range(first, query + 1):
        month = snap.period_from_index(index)
        revision = _revision_for_month(record, month)
        if revision is None:
            continue
        status = engine.schedule_status(
            revision["startPeriod"],
            revision["endPeriod"],
            revision["frequency"],
            month,
        )
        if status != engine.STATUS_ACCRUED:
            continue
        per_occurrence = _per_amount(
            revision,
            policy,
            "/items/" + record["itemId"] + "/revisions",
            require_positive=False,
        )
        invalid_accounts = bool(
            revision["expenseAccountCode"]
            and revision["expenseAccountCode"] == revision["accrualAccountCode"]
        )
        if invalid_accounts or per_occurrence <= 0:
            # This month never produced a valid accrual; it must not become an
            # "actual completion" in a later period's cumulative totals.
            excluded.append(month)
            continue
        amounts.append(per_occurrence)
        last = month
    total = sum_decimals(amounts)
    return (
        quantize_amount(total, policy["scale"], policy["rounding"]),
        len(amounts),
        last,
        excluded,
    )


def _plan(record, revision, period_id):
    query = snap.month_index(period_id)
    plan_start = max(
        snap.month_index(revision["startPeriod"]),
        snap.month_index(revision["effectivePeriod"]),
    )
    periods = [
        item
        for item in engine.schedule_periods(
            revision["startPeriod"],
            revision["endPeriod"],
            revision["frequency"],
        )
        if snap.month_index(item) >= plan_start
    ]
    future = [item for item in periods if snap.month_index(item) > query]
    return {
        "future": len(future),
        "next": future[0] if future else None,
    }


def _detail(record, revision, policy, period_id):
    scale = policy["scale"]
    rounding = policy["rounding"]
    path = "/items/" + record["itemId"] + "/revisions/" + revision["effectivePeriod"]
    status = engine.schedule_status(
        revision["startPeriod"],
        revision["endPeriod"],
        revision["frequency"],
        period_id,
    )
    if status == engine.STATUS_ACCRUED and (
        revision["expenseAccountCode"]
        and revision["expenseAccountCode"] == revision["accrualAccountCode"]
    ):
        fail(
            engine.E_PERIODIC_ACCOUNT_INVALID,
            path + "/accrualAccountCode",
            "the expense and accrual accounts must differ",
        )
    per_occurrence = _per_amount(
        revision,
        policy,
        path + "/amountPerOccurrence",
        require_positive=(status == engine.STATUS_ACCRUED),
    )
    zero = quantize_amount(decimal.Decimal(0), scale, rounding, path)
    if status == engine.STATUS_ACCRUED:
        amount = per_occurrence
        raw_text = revision["amountPerOccurrence"]
        delta_text = rounding_delta(
            amount, parse_amount_text(raw_text, path + "/amountPerOccurrence")
        )
    else:
        amount = zero
        raw_text = "0"
        delta_text = "0"
    cumulative, accrued_count, last_actual, excluded = _walk_cumulative(
        record, period_id, policy
    )
    plan = _plan(record, revision, period_id)
    # ``occurrencesDone`` counts the accruals that really happened under every
    # version in force; ``remainingOccurrences`` is the future part of the
    # currently effective schedule. ``totalOccurrences`` is their sum.
    occurrences_done = accrued_count
    remaining = plan["future"]
    return {
        "itemId": record["itemId"],
        "itemName": revision["itemName"],
        "sourceVersion": revision["sourceVersion"],
        "expenseScope": revision["expenseScope"],
        "status": status,
        "effectivePeriod": revision["effectivePeriod"],
        "startPeriod": revision["startPeriod"],
        "endPeriod": revision["endPeriod"],
        "frequency": revision["frequency"],
        "intervalMonths": engine.FREQUENCY_MONTHS[revision["frequency"]],
        "totalOccurrences": occurrences_done + remaining,
        "occurrencesDone": occurrences_done,
        "remainingOccurrences": remaining,
        "lastOccurrencePeriod": last_actual,
        "nextOccurrencePeriod": plan["next"],
        "accruedOccurrences": accrued_count,
        "excludedOccurrences": len(excluded),
        "excludedOccurrencePeriods": list(excluded),
        "rawAmount": raw_text,
        "amount": format_amount(amount, scale),
        "periodAccrual": format_amount(amount, scale),
        "roundingDelta": delta_text,
        "perOccurrenceAmount": format_amount(per_occurrence, scale),
        "cumulativeAccrued": format_amount(cumulative, scale),
        "expenseAccountCode": revision["expenseAccountCode"],
        "accrualAccountCode": revision["accrualAccountCode"],
        "reversalPolicy": revision["reversalPolicy"],
        "reversalApplied": False,
    }


def compute_batch(basis, period_id):
    """Compute one period for every applicable item of a stored basis."""
    period_id = _period(period_id, "/periodId")
    policy = basis["policy"]
    scale = policy["scale"]
    details = []
    blocked = []
    not_effective = []
    for record in basis["items"]:
        if snap.month_index(period_id) < snap.month_index(
            record["firstApplicablePeriod"]
        ) and not record["historyFromStart"]:
            not_effective.append(record["itemId"])
            continue
        revision = _select_revision(record, period_id)
        if revision is None:
            not_effective.append(record["itemId"])
            continue
        try:
            details.append(_detail(record, revision, policy, period_id))
        except EfsError as error:
            blocked.append(
                {
                    "itemId": record["itemId"],
                    "itemName": revision["itemName"],
                    "effectivePeriod": revision["effectivePeriod"],
                    "error": {
                        "code": error.code,
                        "path": error.path,
                        "message": error.message,
                    },
                }
            )
    details.sort(key=lambda item: item["itemId"])
    blocked.sort(key=lambda item: item["itemId"])
    not_effective.sort()
    totals = _totals(details, blocked, not_effective, scale)
    status, voucher_status, missing = _status(details, blocked, totals, scale)
    candidates = []
    trace = []
    groups = []
    if voucher_status == "candidate":
        voucher = _voucher(basis, period_id, policy, details)
        candidates.append(voucher)
        groups = _voucher_groups(details, scale)
        for item in details:
            amount = _decimal(item["periodAccrual"])
            if amount == 0:
                continue
            trace.append(
                {
                    "itemId": item["itemId"],
                    "expenseAccountCode": item["expenseAccountCode"],
                    "accrualAccountCode": item["accrualAccountCode"],
                    "amount": item["periodAccrual"],
                }
            )
    result = {
        "schemaVersion": VERSION_RESULT,
        "module": MODULE,
        "moduleVersion": MODULE_VERSION,
        "companyId": basis["companyId"],
        "ledgerId": basis["ledgerId"],
        "currency": basis["currency"],
        "periodId": period_id,
        "status": status,
        "voucherStatus": voucher_status,
        "posted": False,
        "basisDigest": _applied_basis_digest(basis, period_id),
        "details": details,
        "blockedItems": blocked,
        "notEffectiveItemIds": not_effective,
        "totals": totals,
        "candidateVouchers": candidates,
        "voucherTrace": trace,
        "voucherGroups": groups,
        "missingAccounts": missing,
        "warnings": _warnings(details, blocked, not_effective),
    }
    return result


def _money(value, scale):
    return format_amount(quantize_amount(value, scale, "HALF_UP"), scale)


def _decimal(text):
    """Parse a value this module formatted itself, without the input cap.

    The public input parser deliberately refuses amounts above its supported
    lexical range. Derived batch totals may legitimately carry one more digit
    than any accepted input (for example two 2048-digit values), so derived
    strings are read with a plain ``Decimal`` and kept exact.
    """
    return decimal.Decimal(text)


def _totals(details, blocked, not_effective, scale):
    period_amounts = []
    cumulative_amounts = []
    accrued = 0
    zero = 0
    expense = {}
    accrual = {}
    for item in details:
        amount = _decimal(item["periodAccrual"])
        period_amounts.append(amount)
        cumulative_amounts.append(_decimal(item["cumulativeAccrued"]))
        if amount == 0:
            zero += 1
            continue
        accrued += 1
        if item["expenseAccountCode"]:
            expense.setdefault(item["expenseAccountCode"], []).append(amount)
        if item["accrualAccountCode"]:
            accrual.setdefault(item["accrualAccountCode"], []).append(amount)
    period_total = sum_decimals(period_amounts)
    cumulative_total = sum_decimals(cumulative_amounts)
    return {
        "itemCount": len(details),
        "accruedCount": accrued,
        "zeroCount": zero,
        "blockedCount": len(blocked),
        "notEffectiveCount": len(not_effective),
        "totalPeriodAccrual": _money(period_total, scale),
        "totalCumulativeAccrued": _money(cumulative_total, scale),
        "byExpenseAccount": _group_rows(expense, scale),
        "byAccrualAccount": _group_rows(accrual, scale),
    }


def _group_rows(grouped, scale):
    return [
        {
            "accountCode": code,
            "amount": _money(sum_decimals(grouped[code]), scale),
        }
        for code in sorted(grouped)
    ]


def _status(details, blocked, totals, scale):
    if blocked and not details:
        return "blocked", "blocked", []
    if blocked:
        return "partial_blocked", "blocked", []
    if _decimal(totals["totalPeriodAccrual"]) == 0:
        return "computed", "no_accrual", []
    missing = []
    for item in details:
        if _decimal(item["periodAccrual"]) == 0:
            continue
        absent = [
            key
            for key in ("expenseAccountCode", "accrualAccountCode")
            if not item[key]
        ]
        if absent:
            missing.append({"itemId": item["itemId"], "missing": absent})
    if missing:
        return "computed", "accounts_incomplete", missing
    return "computed", "candidate", []


def _voucher(basis, period_id, policy, details):
    """Aggregate a balanced candidate voucher from the computed details."""
    expense = {}
    accrual = {}
    for item in details:
        amount = _decimal(item["periodAccrual"])
        if amount == 0:
            continue
        expense.setdefault(item["expenseAccountCode"], []).append(amount)
        accrual.setdefault(item["accrualAccountCode"], []).append(amount)
    scale = policy["scale"]
    entries = []
    for code in sorted(expense):
        entries.append(
            Entry(code, "debit", format_amount(sum_decimals(expense[code]), scale))
        )
    for code in sorted(accrual):
        entries.append(
            Entry(code, "credit", format_amount(sum_decimals(accrual[code]), scale))
        )
    execution_id = _deterministic_uuid(
        basis["companyId"],
        basis["ledgerId"],
        period_id,
        MODULE,
        MODULE_VERSION,
        "periodic-batch-voucher",
    )
    business = business_id(
        basis["companyId"],
        basis["ledgerId"],
        period_id,
        MODULE,
        SOURCE_SYSTEM,
        SOURCE_ID,
    )
    date = ids.month_bounds(period_id)[1].isoformat()
    if all(_voucher_amount_supported(entry.amount) for entry in entries):
        return build_candidate_voucher(
            basis["companyId"],
            basis["ledgerId"],
            period_id,
            date,
            basis["currency"],
            MODULE,
            SOURCE_SYSTEM,
            SOURCE_ID,
            business,
            execution_id,
            "periodic-batch",
            "%s 周期费用计提" % period_id,
            entries,
        ).to_dict()
    return _derived_voucher(
        basis,
        period_id,
        date,
        business,
        execution_id,
        entries,
    )


def _voucher_amount_supported(text):
    """Whether the frozen public voucher parser can represent this amount."""
    try:
        parse_amount_text(text, "/voucher/entries")
    except EfsError as error:
        if error.code == E_AMOUNT_RANGE:
            return False
        raise
    return True


def _derived_voucher(basis, period_id, date, business, execution_id, entries):
    """Build an exact ``efs/voucher/v1`` object beyond the input lexical cap.

    The frozen runtime parser limits a single amount to the shared input range,
    but a derived batch total may legitimately need one more digit. The object
    is still the same frozen schema and is validated locally (structure,
    positivity, exact balance) before it is emitted.
    """
    if len(entries) < 2:
        fail(E_VOUCHER_ENTRIES, "/voucher/entries", "a voucher needs two entries")
    debit = [_decimal(entry.amount) for entry in entries if entry.side == "debit"]
    credit = [
        _decimal(entry.amount) for entry in entries if entry.side == "credit"
    ]
    if not debit or not credit:
        fail(
            E_VOUCHER_ENTRIES,
            "/voucher/entries",
            "a voucher needs at least one debit and one credit",
        )
    if any(value <= 0 for value in debit + credit):
        fail(
            E_VOUCHER_ENTRIES,
            "/voucher/entries",
            "entry amounts must be positive",
        )
    if sum_decimals(debit) != sum_decimals(credit):
        fail(
            E_VOUCHER_UNBALANCED,
            "/voucher/entries",
            "debit and credit totals are not exactly equal",
        )
    return {
        "schemaVersion": VERSION_VOUCHER,
        "status": "candidate",
        "companyId": basis["companyId"],
        "ledgerId": basis["ledgerId"],
        "periodId": period_id,
        "date": date,
        "currency": basis["currency"],
        "module": MODULE,
        "sourceSystem": SOURCE_SYSTEM,
        "sourceId": SOURCE_ID,
        "businessId": business,
        "executionId": execution_id,
        "slot": "periodic-batch",
        "voucherId": voucher_id(execution_id, "periodic-batch"),
        "summary": "%s 周期费用计提" % period_id,
        "entries": [
            {
                "accountCode": entry.account_code,
                "side": entry.side,
                "amount": entry.amount,
            }
            for entry in entries
        ],
    }


def _voucher_groups(details, scale):
    """Aggregate the applied details by (expense, accrual) account pair."""
    grouped = {}
    for item in details:
        amount = _decimal(item["periodAccrual"])
        if amount == 0:
            continue
        key = (item["expenseAccountCode"], item["accrualAccountCode"])
        entry = grouped.setdefault(
            key, {"amounts": [], "itemIds": []}
        )
        entry["amounts"].append(amount)
        entry["itemIds"].append(item["itemId"])
    groups = []
    for key in sorted(grouped):
        entry = grouped[key]
        groups.append(
            {
                "expenseAccountCode": key[0],
                "accrualAccountCode": key[1],
                "amount": _money(sum_decimals(entry["amounts"]), scale),
                "itemIds": sorted(entry["itemIds"]),
            }
        )
    return groups


def _applied_basis_digest(basis, period_id):
    """Digest the revisions actually applied to ``period_id``."""
    applied = []
    for record in basis["items"]:
        revision = _select_revision(record, period_id)
        if revision is None:
            continue
        applied.append(
            {
                "itemId": record["itemId"],
                "firstApplicablePeriod": record["firstApplicablePeriod"],
                "historyFromStart": record["historyFromStart"],
                "revision": revision,
            }
        )
    return sha256_hex({"policy": basis["policy"], "items": applied})


def _warnings(details, blocked, not_effective):
    warnings = []
    if blocked:
        warnings.append(
            {
                "code": "EFS_PERIODIC_BATCH_BLOCKED",
                "message": (
                    "存在阻断事项，覆盖金额仅含未阻断事项，且不生成批次建议凭证：%s"
                    % "、".join(item["itemId"] for item in blocked)
                ),
            }
        )
    if not_effective:
        warnings.append(
            {
                "code": "EFS_PERIODIC_NOT_EFFECTIVE",
                "message": "以下事项在该期间尚无已生效依据，未纳入计算：%s"
                % "、".join(not_effective),
            }
        )
    excluded = [
        "%s(%s)" % (item["itemId"], "、".join(item["excludedOccurrencePeriods"]))
        for item in details
        if item["excludedOccurrences"]
    ]
    if excluded:
        warnings.append(
            {
                "code": "EFS_PERIODIC_EXCLUDED_OCCURRENCES",
                "message": (
                    "以下事项在历史期间因科目冲突或金额量化到零未实际计提，"
                    "未计入累计与完成次数：%s" % "；".join(excluded)
                ),
            }
        )
    return warnings


# ---------------------------------------------------------------------------
# Output rendering
# ---------------------------------------------------------------------------


def _summary_markdown(result):
    lines = []
    lines.append("# %s 周期费用计提批量计算" % result["periodId"])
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
    lines.append("| 本期计提合计 | %s |" % totals["totalPeriodAccrual"])
    lines.append("| 累计已计提合计 | %s |" % totals["totalCumulativeAccrued"])
    lines.append(
        "| 事项数（计提/零计提/阻断/未生效） | %d / %d / %d / %d |"
        % (
            totals["accruedCount"],
            totals["zeroCount"],
            totals["blockedCount"],
            totals["notEffectiveCount"],
        )
    )
    lines.append("")
    lines.append("## 明细")
    lines.append("")
    lines.append(
        "| 事项编码 | 名称 | 状态 | 本期计提 | 累计已计提 | 已完成/剩余 | 下次发生期间 |"
    )
    lines.append("|---|---|---|---|---|---|---|")
    for item in result["details"]:
        lines.append(
            "| %s | %s | %s | %s | %s | %d/%d | %s |"
            % (
                item["itemId"],
                item["itemName"] or "",
                item["status"],
                item["periodAccrual"],
                item["cumulativeAccrued"],
                item["occurrencesDone"],
                item["remainingOccurrences"],
                item["nextOccurrencePeriod"] or "",
            )
        )
    lines.append("")
    if result["blockedItems"]:
        lines.append("## 阻断事项")
        lines.append("")
        for item in result["blockedItems"]:
            lines.append(
                "- `%s`：%s（%s）"
                % (item["itemId"], item["error"]["message"], item["error"]["code"])
            )
        lines.append("")
    if result["missingAccounts"]:
        lines.append("## 待补科目")
        lines.append("")
        for item in result["missingAccounts"]:
            lines.append(
                "- `%s`：缺少 %s" % (item["itemId"], "、".join(item["missing"]))
            )
        lines.append("")
    if result["notEffectiveItemIds"]:
        lines.append("## 未生效事项")
        lines.append("")
        lines.append("- 未生效：%s" % "、".join(result["notEffectiveItemIds"]))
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
        lines.append("科目不完整，未生成建议凭证；补齐费用科目与计提负债科目后重算即可输出。")
        lines.append("")
    elif result["voucherStatus"] == "no_accrual":
        lines.append("本期无应计提费用，未生成建议凭证。")
        lines.append("")
    else:
        lines.append("存在阻断事项，按规则不生成批次建议凭证。")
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
            "itemId",
            "itemName",
            "expenseScope",
            "status",
            "effectivePeriod",
            "startPeriod",
            "endPeriod",
            "frequency",
            "intervalMonths",
            "totalOccurrences",
            "occurrencesDone",
            "remainingOccurrences",
            "lastOccurrencePeriod",
            "nextOccurrencePeriod",
            "accruedOccurrences",
            "rawAmount",
            "amount",
            "periodAccrual",
            "roundingDelta",
            "cumulativeAccrued",
            "expenseAccountCode",
            "accrualAccountCode",
            "reversalPolicy",
        )
    )
    for item in result["details"]:
        writer.writerow(
            (
                item["itemId"],
                item["itemName"] or "",
                item["expenseScope"],
                item["status"],
                item["effectivePeriod"],
                item["startPeriod"],
                item["endPeriod"],
                item["frequency"],
                item["intervalMonths"],
                item["totalOccurrences"],
                item["occurrencesDone"],
                item["remainingOccurrences"],
                item["lastOccurrencePeriod"] or "",
                item["nextOccurrencePeriod"] or "",
                item["accruedOccurrences"],
                item["rawAmount"],
                item["amount"],
                item["periodAccrual"],
                item["roundingDelta"],
                item["cumulativeAccrued"],
                item["expenseAccountCode"] or "",
                item["accrualAccountCode"] or "",
                item["reversalPolicy"],
            )
        )
    return buffer.getvalue()


def _write_json(path, obj):
    _atomic_write(path, canonical_bytes(obj) + b"\n")


def write_outputs(out_dir, result):
    os.makedirs(out_dir, exist_ok=True)
    _write_json(os.path.join(out_dir, "periodic-batch-result.json"), result)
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
# Command entry points (called from periodic_accrual.py)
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
            fail(
                E_BATCH_IDENTITY,
                "/companyId",
                "the input company differs from --company",
            )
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


def _discover_identity(state_root):
    """Locate the unique saved account set under an explicit state root.

    A later month only needs ``--period --state``; the state root is where the
    memory lives, so exactly one account set is unambiguous. Several account
    sets require the host to name ``--company`` and ``--ledger`` again.
    """
    root = resolve_state_root(state_root)
    found = set()
    try:
        companies = sorted(os.listdir(root))
    except OSError:
        companies = []
    for company in companies:
        company_dir = os.path.join(root, company)
        if not os.path.isdir(company_dir):
            continue
        try:
            ledgers = sorted(os.listdir(company_dir))
        except OSError:
            continue
        for ledger in ledgers:
            ledger_dir = os.path.join(company_dir, ledger)
            if not os.path.isdir(ledger_dir):
                continue
            basis = os.path.join(ledger_dir, STATE_DIRNAME, BASIS_NAME)
            if os.path.isfile(basis):
                identity = _basis_identity(basis)
                # The directory spelling is not authoritative: a reused
                # case-insensitive alias can be listed with another spelling.
                # The stored basis identity is compared literally instead.
                if identity is not None and _is_resolvable_basis(
                    root, basis, identity
                ):
                    found.add(identity)
        collapsed = os.path.join(company_dir, STATE_DIRNAME, BASIS_NAME)
        if os.path.isfile(collapsed):
            identity = _basis_identity(collapsed)
            if identity is not None and _is_resolvable_basis(
                root, collapsed, identity
            ):
                found.add(identity)
    found = sorted(found)
    if len(found) == 1:
        return found[0]
    if not found:
        fail(
            E_BATCH_BASIS_MISSING,
            "/basis",
            "no saved basis exists under the state root",
        )
    fail(
        E.E_INPUT_REQUIRED,
        "/identity",
        "several account sets live under the state root; pass --company and --ledger",
    )


def run_basis(args):
    action = args.action
    if action not in ACTIONS:
        fail(E.E_INPUT_REQUIRED, "/action", "unsupported basis action")
    if not args.state:
        fail(E.E_INPUT_REQUIRED, "/state", "an explicit state root is required")
    if action == "show":
        if getattr(args, "company", None) or getattr(args, "ledger", None):
            company, ledger, currency = _resolve_identity(args)
        else:
            company, ledger = _discover_identity(args.state)
            currency = None
    else:
        document = parse_batch_document(_load_batch_input(args.input), action)
        company, ledger, currency = _resolve_identity(args, document)
        if currency is None:
            currency = document["currency"]
    store = StateStore(args.state, company, ledger, currency)
    if action == "show":
        summary = store.show()
        print(
            "EFS-07 basis show: company=%s ledger=%s items=%d"
            % (summary["companyId"], summary["ledgerId"], summary["itemCount"])
        )
        for item in summary["items"]:
            print(
                "  %s %s effective=%s start=%s end=%s %s amount=%s accounts=%s"
                % (
                    item["itemId"],
                    item["itemName"] or "",
                    item["effectivePeriod"],
                    item["startPeriod"],
                    item["endPeriod"],
                    item["frequency"],
                    item["amountPerOccurrence"],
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
                old_ids = {item["itemId"] for item in existing["items"]}
                new_ids = {item["itemId"] for item in basis["items"]}
                changed = []
                for item in basis["items"]:
                    if item["itemId"] not in old_ids:
                        continue
                    before = next(
                        candidate
                        for candidate in existing["items"]
                        if candidate["itemId"] == item["itemId"]
                    )
                    if canonical_bytes(before) != canonical_bytes(item):
                        changed.append(item["itemId"])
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
        "EFS-07 basis %s: company=%s ledger=%s items=%d %s"
        % (
            action,
            basis["companyId"],
            basis["ledgerId"],
            len(basis["items"]),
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
                "itemCount": len(basis["items"]),
                "changed": changed,
            },
        )
    return 0


def run_accrue(args):
    period = _period(args.period, "/periodId")
    document = (
        parse_batch_document(_load_batch_input(args.input), "init")
        if args.input
        else None
    )
    if document is not None:
        company, ledger, currency = _resolve_identity(args, document)
        if currency is None:
            currency = document["currency"]
    elif (
        not getattr(args, "company", None)
        and not getattr(args, "ledger", None)
        and getattr(args, "state", None)
    ):
        company, ledger = _discover_identity(args.state)
        currency = None
    else:
        company, ledger, currency = _resolve_identity(args)

    if args.save_basis and not args.state:
        fail(
            E.E_INPUT_REQUIRED,
            "/state",
            "--save-basis requires an explicit state root",
        )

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
            result = compute_batch(existing, period)
            store.write_run(result)
    else:
        if document is None:
            fail(
                E.E_INPUT_REQUIRED,
                "/input",
                "a stateless run requires an input document",
            )
        basis = _build_basis(document)
        result = compute_batch(basis, period)

    write_outputs(args.out, result)
    print(
        "EFS-07 accrue: period=%s status=%s voucher=%s items=%d total=%s"
        % (
            period,
            result["status"],
            result["voucherStatus"],
            result["totals"]["itemCount"],
            result["totals"]["totalPeriodAccrual"],
        )
    )
    if result["blockedItems"]:
        print(
            "blocked=%s"
            % ",".join(item["itemId"] for item in result["blockedItems"])
        )
    print("outputs are candidate/not-posted; review %s/summary.md" % args.out)
    return 0

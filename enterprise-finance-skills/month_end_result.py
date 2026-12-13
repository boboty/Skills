#!/usr/bin/env python3
"""EFS-01 month-end bundle validator.

The module validates one explicit, fictional month-end attempt. It does not
scan user directories, read a ledger, persist state, or post anything. The
command-line entry point verifies a material directory and never writes to it:

    python3 -I -B -S month_end_result.py --verify examples/v1

The verification checks internal consistency of the supplied materials only;
success does not confirm a business status.
"""

import argparse
import decimal
import os
import sys
import uuid
from dataclasses import dataclass

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from efs_core import errors as E  # noqa: E402
from efs_core import ids  # noqa: E402
from efs_core.amounts import (  # noqa: E402
    format_amount,
    fraction_digits,
    parse_amount_text,
    parse_delta_text,
    quantize_amount,
    rounding_delta,
    sum_decimals,
)
from efs_core.canonical import sha256_hex  # noqa: E402
from efs_core.contexts import (  # noqa: E402
    AccountingPeriod,
    AccountingPolicy,
    ChartOfAccounts,
    Company,
    SourceDocument,
    WorkspaceBinding,
    check_contexts,
    require_date_in_period,
    resolve_account,
)
from efs_core.errors import EfsError, fail  # noqa: E402
from efs_core.execution import ExecutionRecord, parse_evidence  # noqa: E402
from efs_core.fields import (  # noqa: E402
    check_fields,
    pointer,
    require_array,
    require_bool,
    require_enum,
    require_object,
    require_text,
    require_uuid4,
)
from efs_core.identity import (  # noqa: E402
    build_evidence,
    business_id,
    input_sha256,
    output_sha256,
    voucher_id,
)
from efs_core.jsonstrict import load_path  # noqa: E402
from efs_core.voucher import (  # noqa: E402
    Entry,
    build_candidate_voucher,
    parse_voucher,
    validate_voucher_against_context,
)

VERSION_RESULT = "efs/month-end-result/v1"
SEVERITIES = ("warning", "blocking")
FINANCIAL_STATUSES = ("unknown", "unposted", "posted", "notRequired")
EVIDENCE_KINDS = ("basis", "withdrawal", "replacement", "posting")

REQUIRED_FILES = (
    "company.json",
    "accounting-policy.json",
    "chart-of-accounts.json",
    "accounting-period.json",
    "voucher.json",
    "execution-record.json",
    "month-end-result.json",
    "workspace-binding.json",
    "source.json",
    "review.json",
    "review-evidence.json",
    "history.json",
)


# ---------------------------------------------------------------------------
# Small models local to the month-end side
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Ref:
    id: str
    sha256: str


def parse_ref(obj, path):
    require_object(obj, path)
    check_fields(obj, ("id", "sha256"), path)
    return Ref(
        id=ids.require_id(obj["id"], path + "/id"),
        sha256=ids.require_hash(obj["sha256"], path + "/sha256"),
    )


@dataclass(frozen=True)
class Withdrawal:
    execution_id: str
    ref: Ref


@dataclass(frozen=True)
class Review:
    raw: dict
    company_id: str
    ledger_id: str
    business_id: str
    as_of: str
    valid_until: str
    basis_ref: Ref
    history_complete: bool
    history_executions: tuple
    financial_status: str
    withdrawals: tuple
    current_execution_id: str
    replacement_ref: Ref

    def to_dict(self):
        return self.raw


def _parse_history_execution_list(value, path):
    items = []
    previous = None
    seen = set()
    for index, raw in enumerate(require_array(value, path)):
        item_path = "%s/%d" % (path, index)
        require_object(raw, item_path)
        check_fields(raw, ("executionId", "sha256"), item_path)
        execution_id = require_uuid4(raw["executionId"], item_path + "/executionId")
        digest = ids.require_hash(raw["sha256"], item_path + "/sha256")
        if execution_id in seen:
            fail(E.E_STRUCT_DUPLICATE, item_path + "/executionId", "duplicate execution")
        if previous is not None and execution_id < previous:
            fail(
                E.E_STRUCT_ORDER,
                item_path + "/executionId",
                "history executions must be sorted by executionId",
            )
        seen.add(execution_id)
        previous = execution_id
        items.append({"executionId": execution_id, "sha256": digest})
    return tuple(items)


def _parse_withdrawals(value, path):
    items = []
    previous = None
    seen = set()
    for index, raw in enumerate(require_array(value, path)):
        item_path = "%s/%d" % (path, index)
        require_object(raw, item_path)
        check_fields(raw, ("executionId", "ref"), item_path)
        execution_id = require_uuid4(raw["executionId"], item_path + "/executionId")
        if execution_id in seen:
            fail(E.E_STRUCT_DUPLICATE, item_path + "/executionId", "duplicate withdrawal")
        if previous is not None and execution_id < previous:
            fail(
                E.E_STRUCT_ORDER,
                item_path + "/executionId",
                "withdrawals must be sorted by executionId",
            )
        seen.add(execution_id)
        previous = execution_id
        items.append(Withdrawal(execution_id, parse_ref(raw["ref"], item_path + "/ref")))
    return tuple(items)


def parse_review(obj, path="/review"):
    require_object(obj, path)
    allowed = (
        "companyId",
        "ledgerId",
        "businessId",
        "asOf",
        "validUntil",
        "basisRef",
        "historyComplete",
        "historyExecutions",
        "financialStatus",
        "withdrawals",
        "currentExecutionId",
        "replacementRef",
    )
    required = tuple(name for name in allowed if name not in ("currentExecutionId", "replacementRef"))
    check_fields(obj, required, path, allowed=allowed)
    as_of = ids.parse_timestamp(obj["asOf"], path + "/asOf").strftime("%Y-%m-%dT%H:%M:%SZ")
    valid_until = ids.parse_timestamp(
        obj["validUntil"], path + "/validUntil"
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    if ids.parse_timestamp(as_of, path + "/asOf") > ids.parse_timestamp(
        valid_until, path + "/validUntil"
    ):
        fail(E.E_EVIDENCE_EXPIRED, path + "/validUntil", "validUntil precedes asOf")
    current = obj.get("currentExecutionId")
    if current is not None:
        current = require_uuid4(current, path + "/currentExecutionId")
    replacement = obj.get("replacementRef")
    if replacement is not None:
        replacement = parse_ref(replacement, path + "/replacementRef")
    return Review(
        raw=obj,
        company_id=ids.require_id(obj["companyId"], path + "/companyId"),
        ledger_id=ids.require_id(obj["ledgerId"], path + "/ledgerId"),
        business_id=ids.require_hash(obj["businessId"], path + "/businessId"),
        as_of=as_of,
        valid_until=valid_until,
        basis_ref=parse_ref(obj["basisRef"], path + "/basisRef"),
        history_complete=require_bool(obj["historyComplete"], path + "/historyComplete"),
        history_executions=_parse_history_execution_list(
            obj["historyExecutions"], path + "/historyExecutions"
        ),
        financial_status=require_enum(
            obj["financialStatus"], FINANCIAL_STATUSES, path + "/financialStatus"
        ),
        withdrawals=_parse_withdrawals(obj["withdrawals"], path + "/withdrawals"),
        current_execution_id=current,
        replacement_ref=replacement,
    )


def _parse_basis(raw, path):
    status = raw.get("financialStatus")
    if status not in FINANCIAL_STATUSES:
        fail(E.E_VALUE_ENUM, path + "/financialStatus", "unsupported financialStatus")
    common = (
        "kind",
        "companyId",
        "ledgerId",
        "businessId",
        "asOf",
        "validUntil",
        "historyComplete",
        "historyExecutions",
        "financialStatus",
    )
    if status == "unknown":
        check_fields(raw, common, path, allowed=common)
    elif status == "unposted":
        allowed = common + ("inTransit",)
        check_fields(raw, allowed, path, allowed=allowed)
        require_bool(raw["inTransit"], path + "/inTransit")
    elif status == "posted":
        allowed = common + ("postingRef",)
        check_fields(raw, allowed, path, allowed=allowed)
        parse_ref(raw["postingRef"], path + "/postingRef")
    else:
        allowed = common + ("reason",)
        check_fields(raw, allowed, path, allowed=allowed)
        require_text(raw["reason"], path + "/reason")
    ids.parse_timestamp(raw["asOf"], path + "/asOf")
    ids.parse_timestamp(raw["validUntil"], path + "/validUntil")
    require_bool(raw["historyComplete"], path + "/historyComplete")
    _parse_history_execution_list(raw["historyExecutions"], path + "/historyExecutions")


def _parse_withdrawal_evidence(raw, path):
    check_fields(
        raw,
        ("kind", "companyId", "ledgerId", "businessId", "executionId", "withdrawnAt"),
        path,
    )
    require_uuid4(raw["executionId"], path + "/executionId")
    ids.parse_timestamp(raw["withdrawnAt"], path + "/withdrawnAt")


def _parse_replacement_evidence(raw, path):
    check_fields(
        raw,
        (
            "kind",
            "companyId",
            "ledgerId",
            "businessId",
            "previousExecutionId",
            "newInputSha256",
            "withdrawalRef",
            "authorizedAt",
        ),
        path,
    )
    require_uuid4(raw["previousExecutionId"], path + "/previousExecutionId")
    ids.require_hash(raw["newInputSha256"], path + "/newInputSha256")
    parse_ref(raw["withdrawalRef"], path + "/withdrawalRef")
    ids.parse_timestamp(raw["authorizedAt"], path + "/authorizedAt")


def _parse_posting(raw, path):
    check_fields(
        raw,
        (
            "kind",
            "companyId",
            "ledgerId",
            "businessId",
            "executionId",
            "postedAt",
            "periodId",
            "currency",
            "voucherNumbers",
            "entries",
        ),
        path,
    )
    require_uuid4(raw["executionId"], path + "/executionId")
    ids.parse_timestamp(raw["postedAt"], path + "/postedAt")
    ids.require_id(raw["periodId"], path + "/periodId")
    ids.require_currency(raw["currency"], path + "/currency")
    numbers = []
    for index, number in enumerate(require_array(raw["voucherNumbers"], path + "/voucherNumbers")):
        numbers.append(require_text(number, "%s/voucherNumbers/%d" % (path, index)))
    if not numbers or len(set(numbers)) != len(numbers):
        fail(E.E_EVIDENCE_MISMATCH, path + "/voucherNumbers", "voucher numbers must be non-empty and unique")
    entries = require_array(raw["entries"], path + "/entries")
    if not entries:
        fail(E.E_EVIDENCE_MISMATCH, path + "/entries", "posting projection must not be empty")
    for index, entry in enumerate(entries):
        item_path = "%s/entries/%d" % (path, index)
        require_object(entry, item_path)
        check_fields(entry, ("slot", "accountCode", "side", "amount"), item_path)
        ids.require_id(entry["slot"], item_path + "/slot")
        ids.require_id(entry["accountCode"], item_path + "/accountCode")
        require_enum(entry["side"], ("debit", "credit"), item_path + "/side")
        amount = parse_amount_text(entry["amount"], item_path + "/amount")
        if amount <= 0:
            fail(E.E_AMOUNT_NEGATIVE, item_path + "/amount", "posting amount must be positive")


def parse_review_evidence(obj, path="/reviewEvidence"):
    """Validate the explicit reference table and return ``id -> raw object``."""
    require_object(obj, path)
    table = {}
    for key in obj:
        item_path = pointer(path, key)
        entry = require_object(obj[key], item_path)
        kind = entry.get("kind")
        if kind not in EVIDENCE_KINDS:
            fail(E.E_EVIDENCE_KIND, item_path + "/kind", "unsupported evidence kind")
        ids.require_id(key, item_path)
        ids.require_id(entry.get("companyId"), item_path + "/companyId")
        ids.require_id(entry.get("ledgerId"), item_path + "/ledgerId")
        ids.require_hash(entry.get("businessId"), item_path + "/businessId")
        if kind == "basis":
            _parse_basis(entry, item_path)
        elif kind == "withdrawal":
            _parse_withdrawal_evidence(entry, item_path)
        elif kind == "replacement":
            _parse_replacement_evidence(entry, item_path)
        else:
            _parse_posting(entry, item_path)
        table[key] = entry
    return table


@dataclass(frozen=True)
class Detail:
    detail_id: str
    raw_amount: str
    amount: str
    rounding_delta: str
    slot: str = None

    def to_dict(self):
        data = {
            "detailId": self.detail_id,
            "rawAmount": self.raw_amount,
            "amount": self.amount,
            "roundingDelta": self.rounding_delta,
        }
        if self.slot is not None:
            data["slot"] = self.slot
        return data


@dataclass(frozen=True)
class Issue:
    code: str
    severity: str
    path: str
    message: str
    detail_id: str = None

    def to_dict(self):
        data = {
            "code": self.code,
            "severity": self.severity,
            "path": self.path,
            "message": self.message,
        }
        if self.detail_id is not None:
            data["detailId"] = self.detail_id
        return data


@dataclass(frozen=True)
class MonthEndResult:
    details: tuple
    candidate_vouchers: tuple
    issues: tuple
    execution_record: ExecutionRecord

    def to_dict(self):
        return {
            "schemaVersion": VERSION_RESULT,
            "details": [detail.to_dict() for detail in self.details],
            "candidateVouchers": [voucher.to_dict() for voucher in self.candidate_vouchers],
            "issues": [issue.to_dict() for issue in self.issues],
            "executionRecord": self.execution_record.to_dict(),
        }


@dataclass(frozen=True)
class ComputeContext:
    """Inputs handed to an optional professional compute hook.

    The hook is an extension point for a module such as depreciation. It
    receives only already-validated contexts and must return
    ``(details, candidates, issues, status)``. It is never called for the
    ``duplicate``/``conflict``/``rejected`` decisions, mirroring how those
    decisions produce no new candidates.
    """

    binding: object
    company: object
    policy: object
    chart: object
    period: object
    source: object
    review: object
    module: str
    module_version: str
    business_id: str
    execution_id: str
    voucher_date: str


def _valid_pointer(text):
    if text == "":
        return True
    if not text.startswith("/"):
        return False
    for token in text.split("/")[1:]:
        index = 0
        while index < len(token):
            char = token[index]
            if char == "~":
                if index + 1 >= len(token) or token[index + 1] not in "01":
                    return False
                index += 2
            else:
                index += 1
    return True


def _expected_status(issues):
    if any(issue.severity == "blocking" for issue in issues):
        return "blocked"
    if issues:
        return "warning"
    return "success"


def parse_month_end_result(obj, path="/monthEndResult"):
    require_object(obj, path)
    check_fields(
        obj,
        ("schemaVersion", "details", "candidateVouchers", "issues", "executionRecord"),
        path,
    )
    if obj["schemaVersion"] != VERSION_RESULT:
        fail(E.E_VERSION_UNSUPPORTED, path + "/schemaVersion", "unsupported schemaVersion")
    details = []
    detail_ids = set()
    for index, raw in enumerate(require_array(obj["details"], path + "/details")):
        item_path = "%s/details/%d" % (path, index)
        require_object(raw, item_path)
        check_fields(
            raw,
            ("detailId", "rawAmount", "amount", "roundingDelta"),
            item_path,
            allowed=("detailId", "rawAmount", "amount", "roundingDelta", "slot"),
        )
        detail_id = require_text(raw["detailId"], item_path + "/detailId")
        if detail_id in detail_ids:
            fail(E.E_STRUCT_DUPLICATE, item_path + "/detailId", "duplicate detailId")
        detail_ids.add(detail_id)
        raw_amount = raw["rawAmount"]
        amount = raw["amount"]
        raw_value = parse_amount_text(raw_amount, item_path + "/rawAmount")
        amount_value = parse_amount_text(amount, item_path + "/amount")
        delta_text = raw["roundingDelta"]
        delta_value = parse_delta_text(delta_text, item_path + "/roundingDelta")
        if delta_value != parse_delta_text(
            rounding_delta(amount_value, raw_value), item_path + "/roundingDelta"
        ):
            fail(
                E.E_RESULT_INCONSISTENT,
                item_path + "/roundingDelta",
                "roundingDelta is not amount minus rawAmount",
            )
        slot = None
        if "slot" in raw:
            slot = ids.require_id(raw["slot"], item_path + "/slot")
        details.append(Detail(detail_id, raw_amount, amount, delta_text, slot))
    candidates = []
    slots = set()
    voucher_ids = set()
    for index, raw in enumerate(
        require_array(obj["candidateVouchers"], path + "/candidateVouchers")
    ):
        item_path = "%s/candidateVouchers/%d" % (path, index)
        voucher = parse_voucher(raw, item_path)
        if voucher.slot in slots:
            fail(E.E_STRUCT_DUPLICATE, item_path + "/slot", "duplicate candidate slot")
        if voucher.voucher_id in voucher_ids:
            fail(E.E_STRUCT_DUPLICATE, item_path + "/voucherId", "duplicate voucherId")
        slots.add(voucher.slot)
        voucher_ids.add(voucher.voucher_id)
        candidates.append(voucher)
    issues = []
    for index, raw in enumerate(require_array(obj["issues"], path + "/issues")):
        item_path = "%s/issues/%d" % (path, index)
        require_object(raw, item_path)
        check_fields(
            raw,
            ("code", "severity", "path", "message"),
            item_path,
            allowed=("code", "severity", "path", "message", "detailId"),
        )
        code = require_text(raw["code"], item_path + "/code")
        if not _stable_code(code):
            fail(E.E_VALUE_ID, item_path + "/code", "issue code must be a stable uppercase code")
        severity = require_enum(raw["severity"], SEVERITIES, item_path + "/severity")
        issue_path = raw["path"]
        if type(issue_path) is not str or not _valid_pointer(issue_path):
            fail(E.E_VALUE_ID, item_path + "/path", "issue path must be a JSON Pointer")
        message = require_text(raw["message"], item_path + "/message")
        detail_id = None
        if "detailId" in raw:
            detail_id = require_text(raw["detailId"], item_path + "/detailId")
            if detail_id not in detail_ids:
                fail(
                    E.E_RESULT_INCONSISTENT,
                    item_path + "/detailId",
                    "issue detailId does not resolve",
                )
        issues.append(Issue(code, severity, issue_path, message, detail_id))
    record = ExecutionRecord.from_mapping(obj["executionRecord"], path + "/executionRecord")
    _check_result_links(details, candidates, issues, record, path)
    return MonthEndResult(tuple(details), tuple(candidates), tuple(issues), record)


def _stable_code(text):
    if not text or not ("A" <= text[0] <= "Z"):
        return False
    for char in text:
        if not ("A" <= char <= "Z" or "0" <= char <= "9" or char == "_"):
            return False
    return True


def _check_result_links(details, candidates, issues, record, path):
    for index, voucher in enumerate(candidates):
        item_path = "%s/candidateVouchers/%d" % (path, index)
        if voucher.execution_id != record.execution_id:
            fail(
                E.E_RESULT_INCONSISTENT,
                item_path + "/executionId",
                "candidate does not belong to the execution record",
            )
        expected = (
            ("companyId", record.company_id),
            ("ledgerId", record.ledger_id),
            ("periodId", record.period_id),
            ("businessId", record.business_id),
            ("module", record.module),
            ("sourceSystem", record.source_system),
            ("sourceId", record.source_id),
        )
        for field, value in expected:
            if getattr(voucher, _snake(field)) != value:
                fail(
                    E.E_RESULT_INCONSISTENT,
                    item_path + "/" + field,
                    "candidate identity does not match the execution record",
                )
    expected_status = _expected_status(issues)
    if expected_status != record.status:
        fail(
            E.E_STATUS_INCONSISTENT,
            path + "/executionRecord/status",
            "record status does not match issue severities",
        )
    if record.status == "blocked" and candidates:
        fail(
            E.E_STATUS_INCONSISTENT,
            path + "/candidateVouchers",
            "a blocked result must not publish candidate vouchers",
        )
    candidate_slots = {voucher.slot for voucher in candidates}
    detail_slots = set()
    for index, detail in enumerate(details):
        if detail.slot is None:
            continue
        detail_slots.add(detail.slot)
        if detail.slot not in candidate_slots:
            fail(
                E.E_RESULT_INCONSISTENT,
                "%s/details/%d/slot" % (path, index),
                "detail slot does not resolve to a candidate",
            )
    missing = candidate_slots - detail_slots
    if missing:
        fail(
            E.E_RESULT_INCONSISTENT,
            path + "/candidateVouchers",
            "a candidate has no corresponding detail",
        )


def _snake(field):
    return {
        "companyId": "company_id",
        "ledgerId": "ledger_id",
        "periodId": "period_id",
        "businessId": "business_id",
        "module": "module",
        "sourceSystem": "source_system",
        "sourceId": "source_id",
    }[field]


def _result_evidence_materials(company, policy, chart, period, source, review, opening, previous):
    materials = {
        "chart": chart.to_dict(),
        "company": company.to_dict(),
        "period": period.to_dict(),
        "policy": policy.to_dict(),
        "review": review.raw,
        "source": source.to_dict(),
    }
    if opening is not None:
        materials["opening"] = opening
    if previous is not None:
        materials["previous"] = previous
    return materials


def _check_digests(record, evidence, currency, details, candidates, issues, path):
    expected_input = input_sha256(
        record.business_id, currency, record.module_version, list(evidence)
    )
    if expected_input != record.input_sha256:
        fail(E.E_DIGEST_MISMATCH, path + "/executionRecord/inputSha256", "inputSha256 does not match")
    expected_output = output_sha256(
        [detail.to_dict() for detail in details],
        [voucher.to_dict() for voucher in candidates],
        [issue.to_dict() for issue in issues],
    )
    if expected_output != record.output_sha256:
        fail(E.E_DIGEST_MISMATCH, path + "/executionRecord/outputSha256", "outputSha256 does not match")


def _validate_details_against_policy(details, policy, path):
    for index, detail in enumerate(details):
        item_path = "%s/details/%d" % (path, index)
        raw_value = parse_amount_text(detail.raw_amount, item_path + "/rawAmount")
        expected_amount = quantize_amount(raw_value, policy.scale, policy.rounding, item_path + "/amount")
        expected_text = format_amount(expected_amount, policy.scale)
        if detail.amount != expected_text:
            fail(
                E.E_RESULT_INCONSISTENT,
                item_path + "/amount",
                "amount is not the policy-quantized rawAmount",
            )
        if fraction_digits(detail.amount) != policy.scale:
            fail(E.E_AMOUNT_SCALE, item_path + "/amount", "amount does not use the policy scale")


def validate_result_against_context(
    result,
    binding,
    company,
    policy,
    chart,
    period,
    source,
    expected_business,
    require_open=False,
):
    record = result.execution_record
    checks = (
        ("companyId", record.company_id, binding.company_id),
        ("ledgerId", record.ledger_id, binding.ledger_id),
        ("periodId", record.period_id, period.period_id),
        ("businessId", record.business_id, expected_business),
        ("sourceSystem", record.source_system, source.source_system),
        ("sourceId", record.source_id, source.source_id),
    )
    for field, actual, expected in checks:
        if actual != expected:
            fail(
                E.E_CONTEXT_MISMATCH,
                "/executionRecord/" + field,
                "execution record does not match the validated context",
            )
    _validate_details_against_policy(result.details, policy, "/monthEndResult")
    for index, voucher in enumerate(result.candidate_vouchers):
        validate_voucher_against_context(
            voucher,
            binding,
            company,
            policy,
            chart,
            period,
            expected_business,
            expected_execution_id=record.execution_id,
            require_open=require_open,
            expected_module=record.module,
            expected_source_system=record.source_system,
            expected_source_id=record.source_id,
        )


# ---------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ModuleSource:
    """An opaque, module-owned source projection kept by a history item.

    EFS-02 and later modules project their professional input into their own
    versioned source document (for example ``efs/asset-source/v1``). The common
    layer cannot depend on that schema, so history keeps the raw mapping and
    only validates the identity fields needed to bind the record. Evidence is
    still recomputed from exactly this mapping, so a supplied history entry
    whose source differs from the recorded one still fails the digest check.
    """

    raw: dict
    company_id: str
    ledger_id: str
    period_id: str
    source_system: str
    source_id: str

    def to_dict(self):
        return self.raw


def _parse_module_source(obj, path):
    require_object(obj, path)
    return ModuleSource(
        raw=obj,
        company_id=ids.require_id(obj.get("companyId"), path + "/companyId"),
        ledger_id=ids.require_id(obj.get("ledgerId"), path + "/ledgerId"),
        period_id=ids.require_id(obj.get("periodId"), path + "/periodId"),
        source_system=ids.require_id(obj.get("sourceSystem"), path + "/sourceSystem"),
        source_id=ids.require_id(obj.get("sourceId"), path + "/sourceId"),
    )


@dataclass(frozen=True)
class HistoryItem:
    raw: dict
    result: MonthEndResult
    materials: dict
    review: Review
    review_evidence: dict


def _parse_snapshot_identity(obj, path):
    require_object(obj, path)
    return {
        "companyId": ids.require_id(obj.get("companyId"), path + "/companyId"),
        "ledgerId": ids.require_id(obj.get("ledgerId"), path + "/ledgerId"),
        "currency": ids.require_currency(obj.get("currency"), path + "/currency"),
        "module": ids.require_id(obj.get("module"), path + "/module"),
    }


def parse_history(obj, path="/history"):
    if type(obj) is not list:
        fail(E.E_STRUCT_TYPE, path, "history must be an explicit array")
    items = []
    for index, raw in enumerate(obj):
        item_path = "%s/%d" % (path, index)
        require_object(raw, item_path)
        check_fields(raw, ("result", "materials"), item_path)
        materials_raw = require_object(raw["materials"], item_path + "/materials")
        required = ("chart", "company", "period", "policy", "review", "source", "reviewEvidence")
        check_fields(
            materials_raw,
            required,
            item_path + "/materials",
            allowed=required + ("opening", "previous"),
        )
        materials = {
            "chart": ChartOfAccounts.from_mapping(
                materials_raw["chart"], item_path + "/materials/chart"
            ),
            "company": Company.from_mapping(
                materials_raw["company"], item_path + "/materials/company"
            ),
            "period": AccountingPeriod.from_mapping(
                materials_raw["period"], item_path + "/materials/period"
            ),
            "policy": AccountingPolicy.from_mapping(
                materials_raw["policy"], item_path + "/materials/policy"
            ),
            "review": parse_review(
                materials_raw["review"], item_path + "/materials/review"
            ),
            "source": (
                _parse_module_source(
                    materials_raw["source"], item_path + "/materials/source"
                )
                if isinstance(materials_raw["source"], dict)
                and "schemaVersion" in materials_raw["source"]
                else SourceDocument.from_mapping(
                    materials_raw["source"], item_path + "/materials/source"
                )
            ),
            "reviewEvidence": parse_review_evidence(
                materials_raw["reviewEvidence"], item_path + "/materials/reviewEvidence"
            ),
        }
        for role in ("opening", "previous"):
            if role in materials_raw:
                _parse_snapshot_identity(
                    materials_raw[role], item_path + "/materials/" + role
                )
                materials[role] = materials_raw[role]
        result = parse_month_end_result(raw["result"], item_path + "/result")
        items.append(
            HistoryItem(
                raw=raw,
                result=result,
                materials=materials,
                review=materials["review"],
                review_evidence=materials["reviewEvidence"],
            )
        )
    return tuple(items)


def _history_evidence(item, path):
    materials = item.materials
    objects = {
        "chart": materials["chart"].to_dict(),
        "company": materials["company"].to_dict(),
        "period": materials["period"].to_dict(),
        "policy": materials["policy"].to_dict(),
        "review": materials["review"].raw,
        "source": materials["source"].to_dict(),
    }
    for role in ("opening", "previous"):
        if role in materials:
            objects[role] = materials[role]
    return build_evidence(objects)


def _validate_history_item(item, binding, expected_business, path):
    result = item.result
    record = result.execution_record
    expected_fields = (
        ("companyId", record.company_id, binding.company_id),
        ("ledgerId", record.ledger_id, binding.ledger_id),
        ("businessId", record.business_id, expected_business),
    )
    for field, actual, expected in expected_fields:
        if actual != expected:
            fail(
                E.E_HISTORY_MISMATCH,
                path + "/result/executionRecord/" + field,
                "history record does not belong to this business",
            )
    materials = item.materials
    source = materials["source"]
    chart = materials["chart"]
    period = materials["period"]
    policy = materials["policy"]
    company = materials["company"]
    if (
        source.company_id != record.company_id
        or source.ledger_id != record.ledger_id
        or source.period_id != record.period_id
        or source.source_system != record.source_system
        or source.source_id != record.source_id
    ):
        fail(
            E.E_HISTORY_MISMATCH,
            path + "/materials/source",
            "history source does not match its execution record",
        )
    for name, obj in (("chart", chart), ("period", period), ("policy", policy)):
        if obj.company_id != record.company_id or obj.ledger_id != record.ledger_id:
            fail(
                E.E_HISTORY_MISMATCH,
                path + "/materials/" + name,
                "history context belongs to another company or ledger",
            )
    if company.company_id != record.company_id or company.ledger_id != record.ledger_id:
        fail(
            E.E_HISTORY_MISMATCH,
            path + "/materials/company",
            "history company does not match its execution record",
        )
    if item.review.business_id != record.business_id:
        fail(
            E.E_HISTORY_MISMATCH,
            path + "/materials/review/businessId",
            "history review belongs to another business",
        )
    if (
        item.review.company_id != record.company_id
        or item.review.ledger_id != record.ledger_id
    ):
        fail(
            E.E_HISTORY_MISMATCH,
            path + "/materials/review",
            "history review company or ledger does not match its execution record",
        )
    history_basis = _resolve_ref(
        item.review_evidence,
        item.review.basis_ref,
        "basis",
        binding,
        record.business_id,
        path + "/materials/review/basisRef",
    )
    _check_review_mirror(item.review, history_basis, path + "/materials/review")
    expected_evidence = _history_evidence(item, path)
    if list(expected_evidence) != [dict(entry) for entry in record.evidence]:
        fail(
            E.E_EVIDENCE_MISMATCH,
            path + "/result/executionRecord/evidence",
            "history evidence does not match the supplied materials",
        )
    computed_business = business_id(
        record.company_id,
        record.ledger_id,
        record.period_id,
        record.module,
        record.source_system,
        record.source_id,
    )
    if computed_business != record.business_id:
        fail(
            E.E_DIGEST_MISMATCH,
            path + "/result/executionRecord/businessId",
            "history businessId is not derivable from its identity",
        )
    _check_digests(
        record,
        expected_evidence,
        company.currency,
        result.details,
        result.candidate_vouchers,
        result.issues,
        path,
    )
    validate_result_against_context(
        result,
        binding,
        company,
        policy,
        chart,
        period,
        source,
        expected_business,
        require_open=False,
    )


def _check_review_mirror(review, basis, path):
    pairs = (
        ("asOf", review.as_of, basis["asOf"]),
        ("validUntil", review.valid_until, basis["validUntil"]),
        ("historyComplete", review.history_complete, basis["historyComplete"]),
        (
            "historyExecutions",
            list(review.history_executions),
            list(basis["historyExecutions"]),
        ),
        ("financialStatus", review.financial_status, basis["financialStatus"]),
    )
    for field, left, right in pairs:
        if left != right:
            fail(
                E.E_EVIDENCE_MISMATCH,
                path + "/" + field,
                "basis reference does not mirror the review",
            )


def _resolve_ref(table, ref, expected_kind, binding, business, path):
    entry = table.get(ref.id)
    if entry is None:
        fail(E.E_EVIDENCE_MISSING, path, "referenced evidence object is missing")
    if sha256_hex(entry) != ref.sha256:
        fail(E.E_EVIDENCE_MISMATCH, path, "referenced evidence digest does not match")
    if entry.get("kind") != expected_kind:
        fail(E.E_EVIDENCE_KIND, path, "referenced evidence has the wrong kind")
    if (
        entry.get("companyId") != binding.company_id
        or entry.get("ledgerId") != binding.ledger_id
        or entry.get("businessId") != business
    ):
        fail(E.E_EVIDENCE_IDENTITY, path, "referenced evidence belongs to another context")
    return entry


@dataclass(frozen=True)
class _Plan:
    decision: str
    previous: str = None
    last: HistoryItem = None


def _parse_ts(text):
    return ids.parse_timestamp(text, "/")


def _node_chain(history):
    nodes = [
        item
        for item in history
        if item.result.execution_record.decision in ("new", "replace")
        and item.result.execution_record.status in ("success", "warning")
    ]
    by_id = {}
    for item in nodes:
        execution_id = item.result.execution_record.execution_id
        if execution_id in by_id:
            fail(E.E_CHAIN_INVALID, "/history", "duplicate version node")
        by_id[execution_id] = item
    roots = []
    predecessor_of = {}
    for item in nodes:
        record = item.result.execution_record
        if record.decision == "new":
            if record.previous_execution_id is not None:
                fail(E.E_CHAIN_INVALID, "/history", "a first version must not name a predecessor")
            roots.append(item)
            continue
        previous = record.previous_execution_id
        predecessor = by_id.get(previous)
        if predecessor is None:
            fail(E.E_CHAIN_INVALID, "/history", "a replacement does not point to a version node")
        if previous in predecessor_of:
            fail(E.E_CHAIN_INVALID, "/history", "a version node has more than one successor")
        if _parse_ts(predecessor.result.execution_record.finished_at) > _parse_ts(
            record.started_at
        ):
            fail(E.E_CHAIN_INVALID, "/history", "replacement precedes its predecessor")
        predecessor_of[previous] = item
    if not nodes:
        return []
    if len(roots) != 1:
        fail(E.E_CHAIN_INVALID, "/history", "the version chain must have exactly one first version")
    ordered = []
    current = roots[0]
    seen = set()
    while current is not None:
        execution_id = current.result.execution_record.execution_id
        if execution_id in seen:
            fail(E.E_CHAIN_INVALID, "/history", "the version chain contains a cycle")
        seen.add(execution_id)
        ordered.append(current)
        current = predecessor_of.get(execution_id)
    if len(seen) != len(nodes):
        fail(E.E_CHAIN_INVALID, "/history", "the version chain is not a single line")
    return ordered


def _validate_history_declaration(node, history, by_execution, path):
    """Cross-check a version node's own declared history against the chain.

    This re-reads only material the node itself recorded (its review and
    historyExecutions) and compares it with the supplied explicit history. It
    never recomputes the original financial facts.
    """
    review = node.review
    record = node.result.execution_record
    if not review.history_complete:
        fail(
            E.E_HISTORY_INCOMPLETE,
            path + "/materials/review/historyComplete",
            "a valid version must declare complete history",
        )
    as_of = _parse_ts(review.as_of)
    started = _parse_ts(record.started_at)
    if started < as_of or started > _parse_ts(review.valid_until):
        fail(
            E.E_HISTORY_MISMATCH,
            path + "/materials/review",
            "historical asOf and validUntil do not cover the recorded execution",
        )
    declared = {
        entry["executionId"]: entry["sha256"]
        for entry in review.history_executions
    }
    expected = {}
    for item in history:
        other = item.result.execution_record
        if other.execution_id == record.execution_id:
            continue
        if _parse_ts(other.finished_at) <= as_of:
            expected[other.execution_id] = sha256_hex(item.result.to_dict())
    if set(declared) != set(expected):
        fail(
            E.E_HISTORY_MISMATCH,
            path + "/materials/review/historyExecutions",
            "declared history does not match the supplied history up to asOf",
        )
    for execution_id, digest in declared.items():
        if expected[execution_id] != digest:
            fail(
                E.E_HISTORY_MISMATCH,
                path + "/materials/review/historyExecutions",
                "declared history digest does not match the supplied result",
            )
    if record.decision == "new":
        for execution_id in declared:
            item = by_execution[execution_id]
            other = item.result.execution_record
            if (
                other.previous_execution_id is not None
                or other.status != "blocked"
                or item.result.candidate_vouchers
                or other.decision not in ("new", "rejected")
            ):
                fail(
                    E.E_HISTORY_MISMATCH,
                    path + "/materials/review/historyExecutions",
                    "a first version may only follow blocked attempts without candidates",
                )
    elif record.previous_execution_id not in declared:
        fail(
            E.E_HISTORY_MISMATCH,
            path + "/materials/review/historyExecutions",
            "a replacement must declare its predecessor",
        )


def _validate_historical_replacement(node, previous, binding, business, path):
    """Validate a history replace node against its own review materials.

    The verification must use the node's original review and evidence table,
    never the current run's review or evidence.
    """
    review = node.review
    table = node.review_evidence
    record = node.result.execution_record
    previous_record = previous.result.execution_record
    if review.financial_status != "unposted":
        fail(
            E.E_HISTORY_MISMATCH,
            path + "/materials/review/financialStatus",
            "a replacement node must retain a confirmed unposted review",
        )
    if review.current_execution_id is not None:
        fail(
            E.E_HISTORY_MISMATCH,
            path + "/materials/review/currentExecutionId",
            "a replacement node was created while its predecessor was withdrawn",
        )
    basis = _resolve_ref(
        table,
        review.basis_ref,
        "basis",
        binding,
        business,
        path + "/materials/review/basisRef",
    )
    _check_review_mirror(review, basis, path + "/materials/review")
    if basis["inTransit"] is not False:
        fail(
            E.E_HISTORY_MISMATCH,
            path + "/materials/review/basisRef",
            "a replacement node requires inTransit false",
        )
    if record.previous_execution_id != previous_record.execution_id:
        fail(
            E.E_CHAIN_INVALID,
            path,
            "replacement does not point to the previous version node",
        )
    if record.input_sha256 == previous_record.input_sha256:
        fail(
            E.E_REPLACEMENT_INVALID,
            path,
            "replacement requires a changed input fingerprint",
        )
    withdrawal_entry = next(
        (
            item
            for item in review.withdrawals
            if item.execution_id == previous_record.execution_id
        ),
        None,
    )
    if withdrawal_entry is None:
        fail(
            E.E_HISTORY_MISMATCH,
            path + "/materials/review/withdrawals",
            "a replacement node must retain the withdrawal of its predecessor",
        )
    withdrawal = _resolve_ref(
        table,
        withdrawal_entry.ref,
        "withdrawal",
        binding,
        business,
        path + "/materials/review/withdrawals",
    )
    if withdrawal["executionId"] != previous_record.execution_id:
        fail(
            E.E_HISTORY_MISMATCH,
            path + "/materials/review/withdrawals",
            "withdrawal references another execution",
        )
    withdrawn_at = _parse_ts(withdrawal["withdrawnAt"])
    if withdrawn_at < _parse_ts(previous_record.finished_at):
        fail(
            E.E_HISTORY_MISMATCH,
            path + "/materials/review/withdrawals",
            "withdrawal precedes the predecessor execution end",
        )
    if withdrawn_at > _parse_ts(review.as_of):
        fail(
            E.E_HISTORY_MISMATCH,
            path + "/materials/review/withdrawals",
            "withdrawal is after the historical asOf",
        )
    if review.replacement_ref is None:
        fail(
            E.E_REPLACEMENT_INVALID,
            path + "/materials/review/replacementRef",
            "a replacement node must retain its authorization reference",
        )
    replacement = _resolve_ref(
        table,
        review.replacement_ref,
        "replacement",
        binding,
        business,
        path + "/materials/review/replacementRef",
    )
    if replacement["previousExecutionId"] != previous_record.execution_id:
        fail(
            E.E_REPLACEMENT_INVALID,
            path + "/materials/review/replacementRef",
            "replacement authorization names another version",
        )
    if replacement["newInputSha256"] != record.input_sha256:
        fail(
            E.E_REPLACEMENT_INVALID,
            path + "/materials/review/replacementRef",
            "replacement authorization names another fingerprint",
        )
    referenced = replacement["withdrawalRef"]
    if (
        referenced["id"] != withdrawal_entry.ref.id
        or referenced["sha256"] != withdrawal_entry.ref.sha256
    ):
        fail(
            E.E_REPLACEMENT_INVALID,
            path + "/materials/review/replacementRef",
            "replacement authorization references another withdrawal",
        )
    authorized_at = _parse_ts(replacement["authorizedAt"])
    if authorized_at < withdrawn_at:
        fail(
            E.E_REPLACEMENT_INVALID,
            path + "/materials/review/replacementRef",
            "authorization precedes withdrawal",
        )
    if authorized_at > _parse_ts(review.as_of):
        fail(
            E.E_REPLACEMENT_INVALID,
            path + "/materials/review/replacementRef",
            "authorization is after the historical asOf",
        )


def _sum_projection(rows, path):
    totals = {}
    for index, row in enumerate(rows):
        key = (row["slot"], row["accountCode"], row["side"])
        value = parse_amount_text(row["amount"], "%s/%d/amount" % (path, index))
        totals[key] = sum_decimals(
            [totals.get(key, decimal.Decimal(0)), value], path
        )
    return totals


def _candidate_projection(candidates):
    totals = {}
    for voucher in candidates:
        for entry in voucher.entries:
            key = (voucher.slot, entry.account_code, entry.side)
            value = parse_amount_text(entry.amount, "/")
            totals[key] = sum_decimals(
                [totals.get(key, decimal.Decimal(0)), value], "/"
            )
    return totals


def parse_posting_projection(obj, path="/posting"):
    """Validate an EFS-01 formal posting projection and return it unchanged."""
    _parse_posting(obj, path)
    return obj


def posting_totals(obj, path="/posting"):
    """Return ``(slot, accountCode, side) -> Decimal`` for a projection."""
    _parse_posting(obj, path)
    return _sum_projection(obj["entries"], path)


def check_posting_projection(result, obj, currency, as_of=None, path="/posting"):
    """Check a posted projection against the immutable original result.

    Reuses the EFS-01 rules: identity, execution, period, currency, the
    ``postedAt`` window and exact per-``(slot, accountCode, side)`` totals.
    """
    _parse_posting(obj, path)
    record = result.execution_record
    if obj["companyId"] != record.company_id or obj["ledgerId"] != record.ledger_id:
        fail(E.E_POSTING_MISMATCH, path, "posting belongs to another company or ledger")
    if obj["businessId"] != record.business_id:
        fail(E.E_POSTING_MISMATCH, path + "/businessId", "posting belongs to another business")
    if obj["executionId"] != record.execution_id:
        fail(E.E_POSTING_MISMATCH, path + "/executionId", "posting references another execution")
    if obj["periodId"] != record.period_id:
        fail(E.E_POSTING_MISMATCH, path + "/periodId", "posting period differs")
    if obj["currency"] != currency:
        fail(E.E_POSTING_MISMATCH, path + "/currency", "posting currency differs")
    if as_of is not None:
        posted_at = _parse_ts(obj["postedAt"])
        if posted_at < _parse_ts(record.finished_at):
            fail(E.E_EVIDENCE_EXPIRED, path + "/postedAt", "postedAt precedes the execution end")
        if posted_at > _parse_ts(as_of):
            fail(E.E_EVIDENCE_EXPIRED, path + "/postedAt", "postedAt is after asOf")
    if _sum_projection(obj["entries"], path) != _candidate_projection(result.candidate_vouchers):
        fail(
            E.E_POSTING_MISMATCH,
            path + "/entries",
            "posting projection does not match the original candidates",
        )
    return obj


def _analyze(
    binding,
    company,
    policy,
    chart,
    period,
    source,
    review,
    review_evidence,
    history,
    module,
    module_version,
    current_input,
    started_at,
    execution_id,
):
    if (
        review.company_id != binding.company_id
        or review.ledger_id != binding.ledger_id
    ):
        fail(
            E.E_EVIDENCE_IDENTITY,
            "/review",
            "review belongs to another company or ledger",
        )
    business = business_id(
        binding.company_id,
        binding.ledger_id,
        period.period_id,
        module,
        source.source_system,
        source.source_id,
    )
    if review.business_id != business:
        fail(
            E.E_EVIDENCE_IDENTITY,
            "/review/businessId",
            "review business identity does not match the current business",
        )
    started = _parse_ts(started_at)
    basis = _resolve_ref(
        review_evidence, review.basis_ref, "basis", binding, business, "/review/basisRef"
    )
    _check_review_mirror(review, basis, "/review")
    if started < _parse_ts(review.as_of):
        fail(E.E_EVIDENCE_EXPIRED, "/executionRecord/startedAt", "startedAt precedes asOf")
    if started > _parse_ts(review.valid_until):
        fail(E.E_EVIDENCE_EXPIRED, "/executionRecord/startedAt", "startedAt is past validUntil")
    if not review.history_complete:
        fail(E.E_HISTORY_INCOMPLETE, "/review/historyComplete", "history is declared incomplete")
    if review.financial_status == "unknown":
        fail(E.E_REVIEW_INVALID, "/review/financialStatus", "financial status is unknown")

    withdrawal_objects = {}
    for index, withdrawal in enumerate(review.withdrawals):
        item_path = "/review/withdrawals/%d" % index
        entry = _resolve_ref(
            review_evidence,
            withdrawal.ref,
            "withdrawal",
            binding,
            business,
            item_path + "/ref",
        )
        if entry["executionId"] != withdrawal.execution_id:
            fail(E.E_EVIDENCE_MISMATCH, item_path, "withdrawal references another execution")
        withdrawal_objects[withdrawal.execution_id] = entry

    replacement = None
    if review.replacement_ref is not None:
        replacement = _resolve_ref(
            review_evidence,
            review.replacement_ref,
            "replacement",
            binding,
            business,
            "/review/replacementRef",
        )

    for index, item in enumerate(history):
        item_path = "/history/%d" % index
        _validate_history_item(item, binding, business, item_path)
        record = item.result.execution_record
        if record.execution_id == execution_id:
            fail(E.E_HISTORY_MISMATCH, item_path, "history contains the current execution")
        if _parse_ts(record.finished_at) > _parse_ts(review.as_of):
            fail(
                E.E_EVIDENCE_EXPIRED,
                item_path + "/result/executionRecord/finishedAt",
                "history ends after asOf",
            )
        if record.decision in ("duplicate", "conflict"):
            previous = record.previous_execution_id
            if not any(
                other.result.execution_record.execution_id == previous
                and other.result.execution_record.decision in ("new", "replace")
                and other.result.execution_record.status in ("success", "warning")
                for other in history
            ):
                fail(E.E_CHAIN_INVALID, item_path, "a non-version record points to no version node")

    history_ids = [item.result.execution_record.execution_id for item in history]
    if len(set(history_ids)) != len(history_ids):
        fail(E.E_HISTORY_MISMATCH, "/history", "history contains duplicate execution ids")
    declared = [
        {"executionId": item.result.execution_record.execution_id, "sha256": sha256_hex(item.result.to_dict())}
        for item in history
    ]
    declared.sort(key=lambda entry: entry["executionId"])
    if [dict(entry) for entry in review.history_executions] != declared:
        fail(
            E.E_HISTORY_MISMATCH,
            "/review/historyExecutions",
            "review history does not list exactly the supplied history entries",
        )

    ordered = _node_chain(history) if history else []
    last = ordered[-1] if ordered else None
    for index, node in enumerate(ordered):
        if node.result.execution_record.decision == "replace":
            previous = node.result.execution_record.previous_execution_id
            if previous not in withdrawal_objects:
                fail(
                    E.E_CHAIN_INVALID,
                    "/history",
                    "a replacement was accepted without a withdrawal for its predecessor",
                )
    indexes = {
        item.result.execution_record.execution_id: index
        for index, item in enumerate(history)
    }
    by_execution = {
        item.result.execution_record.execution_id: item for item in history
    }
    for node in ordered:
        node_path = "/history/%d" % indexes[node.result.execution_record.execution_id]
        _validate_history_declaration(node, history, by_execution, node_path)
        if node.result.execution_record.decision == "replace":
            previous_item = by_execution[
                node.result.execution_record.previous_execution_id
            ]
            _validate_historical_replacement(
                node,
                previous_item,
                binding,
                business,
                node_path,
            )
    if last is None:
        if review.current_execution_id is not None:
            fail(E.E_REVIEW_INVALID, "/review/currentExecutionId", "no version exists to be current")
        if review.withdrawals:
            fail(E.E_REVIEW_INVALID, "/review/withdrawals", "withdrawals reference no version")
        if replacement is not None:
            fail(E.E_REPLACEMENT_INVALID, "/review/replacementRef", "no version can be replaced")
    else:
        last_id = last.result.execution_record.execution_id
        withdrawn = last_id in withdrawal_objects
        if withdrawn:
            if review.current_execution_id is not None:
                fail(
                    E.E_REVIEW_INVALID,
                    "/review/currentExecutionId",
                    "a withdrawn version must not be reported as current",
                )
        elif review.current_execution_id != last_id:
            fail(
                E.E_REVIEW_INVALID,
                "/review/currentExecutionId",
                "currentExecutionId must name the chain tail",
            )
        for execution_id, entry in withdrawal_objects.items():
            item = next(
                (
                    candidate
                    for candidate in history
                    if candidate.result.execution_record.execution_id == execution_id
                ),
                None,
            )
            if item is None:
                fail(E.E_REVIEW_INVALID, "/review/withdrawals", "withdrawal references no history record")
            item_record = item.result.execution_record
            if (
                item_record.decision not in ("new", "replace")
                or item_record.status not in ("success", "warning")
                or not item.result.candidate_vouchers
            ):
                fail(
                    E.E_REVIEW_INVALID,
                    "/review/withdrawals",
                    "withdrawal references no candidate-producing version",
                )
            withdrawn_at = _parse_ts(entry["withdrawnAt"])
            if withdrawn_at < _parse_ts(item.result.execution_record.finished_at):
                fail(E.E_EVIDENCE_EXPIRED, "/review/withdrawals", "withdrawal precedes execution end")
            if withdrawn_at > _parse_ts(review.as_of):
                fail(E.E_EVIDENCE_EXPIRED, "/review/withdrawals", "withdrawal is after asOf")

    posting = None
    if review.financial_status == "posted":
        if last is None or last.result.execution_record.execution_id in withdrawal_objects:
            fail(E.E_REVIEW_INVALID, "/review/financialStatus", "no current version is posted")
        posting_ref = parse_ref(basis["postingRef"], "/review")
        posting = _resolve_ref(
            review_evidence,
            posting_ref,
            "posting",
            binding,
            business,
            "/review/basisRef",
        )
        record = last.result.execution_record
        if posting["executionId"] != record.execution_id:
            fail(E.E_POSTING_MISMATCH, "/review", "posting references another execution")
        if posting["periodId"] != period.period_id or posting["currency"] != company.currency:
            fail(E.E_POSTING_MISMATCH, "/review", "posting period or currency does not match")
        posted_at = _parse_ts(posting["postedAt"])
        if posted_at < _parse_ts(record.finished_at) or posted_at > _parse_ts(review.as_of):
            fail(E.E_POSTING_MISMATCH, "/review", "postedAt is outside the allowed window")
        if _sum_projection(posting["entries"], "/review") != _candidate_projection(
            last.result.candidate_vouchers
        ):
            fail(
                E.E_POSTING_MISMATCH,
                "/review",
                "posting projection does not match the original candidates",
            )
    elif review.financial_status == "unposted":
        if basis["inTransit"] is not False:
            fail(E.E_REVIEW_INVALID, "/review", "unposted requires inTransit false")
    elif review.financial_status == "notRequired":
        if last is not None and last.result.candidate_vouchers:
            fail(
                E.E_REVIEW_INVALID,
                "/review/financialStatus",
                "notRequired cannot repeat a version that already has candidates",
            )

    if last is None:
        return _Plan("new")
    last_id = last.result.execution_record.execution_id
    same_input = current_input == last.result.execution_record.input_sha256
    withdrawn = last_id in withdrawal_objects
    if withdrawn:
        if same_input:
            fail(E.E_REVIEW_INVALID, "/review", "the tail version is withdrawn for the same input")
        if replacement is None:
            return _Plan("conflict", previous=last_id, last=last)
        if review.financial_status != "unposted":
            fail(
                E.E_REPLACEMENT_INVALID,
                "/review/replacementRef",
                "replacement requires a confirmed unposted version",
            )
        if replacement["previousExecutionId"] != last_id:
            fail(E.E_REPLACEMENT_INVALID, "/review/replacementRef", "replacement names another version")
        if replacement["newInputSha256"] != current_input:
            fail(E.E_REPLACEMENT_INVALID, "/review/replacementRef", "replacement names another fingerprint")
        withdrawal_ref = withdrawal_objects[last_id]
        expected_ref = next(
            (withdrawal.ref for withdrawal in review.withdrawals if withdrawal.execution_id == last_id),
            None,
        )
        referenced = replacement["withdrawalRef"]
        if (
            expected_ref is None
            or referenced["id"] != expected_ref.id
            or referenced["sha256"] != expected_ref.sha256
        ):
            fail(E.E_REPLACEMENT_INVALID, "/review/replacementRef", "replacement references another withdrawal")
        authorized_at = _parse_ts(replacement["authorizedAt"])
        if authorized_at < _parse_ts(withdrawal_ref["withdrawnAt"]):
            fail(E.E_REPLACEMENT_INVALID, "/review/replacementRef", "authorization precedes withdrawal")
        if authorized_at > _parse_ts(review.as_of):
            fail(E.E_REPLACEMENT_INVALID, "/review/replacementRef", "authorization is after asOf")
        return _Plan("replace", previous=last_id, last=last)
    if same_input:
        return _Plan("duplicate", previous=last_id, last=last)
    if replacement is not None:
        fail(E.E_REPLACEMENT_INVALID, "/review/replacementRef", "replacement requires a withdrawn tail")
    return _Plan("conflict", previous=last_id, last=last)


# ---------------------------------------------------------------------------
# Result construction and the evaluation entry point
# ---------------------------------------------------------------------------


def _issue_path(path):
    if type(path) is str and (path == "" or path.startswith("/")):
        return path
    return "/"


def _build_result(
    binding,
    company,
    policy,
    chart,
    period,
    source,
    review,
    evidence,
    module,
    module_version,
    execution_id,
    started_at,
    decision,
    previous,
    status,
    details,
    candidates,
    issues,
):
    business = business_id(
        binding.company_id,
        binding.ledger_id,
        period.period_id,
        module,
        source.source_system,
        source.source_id,
    )
    details_dicts = [detail.to_dict() for detail in details]
    candidate_dicts = [voucher.to_dict() for voucher in candidates]
    issue_dicts = [issue.to_dict() for issue in issues]
    record = ExecutionRecord(
        execution_id=execution_id,
        company_id=binding.company_id,
        ledger_id=binding.ledger_id,
        period_id=period.period_id,
        module=module,
        module_version=module_version,
        source_system=source.source_system,
        source_id=source.source_id,
        business_id=business,
        input_sha256=input_sha256(business, company.currency, module_version, list(evidence)),
        output_sha256=output_sha256(details_dicts, candidate_dicts, issue_dicts),
        started_at=started_at,
        finished_at=started_at,
        status=status,
        decision=decision,
        evidence=tuple(evidence),
        previous_execution_id=previous,
    )
    result = MonthEndResult(tuple(details), tuple(candidates), tuple(issues), record)
    # Round-trip: the constructed object must pass the same strict parser.
    result = parse_month_end_result(result.to_dict())
    _check_digests(
        result.execution_record,
        evidence,
        company.currency,
        result.details,
        result.candidate_vouchers,
        result.issues,
        "/monthEndResult",
    )
    return result


def evaluate(
    binding,
    company,
    policy,
    chart,
    period,
    source,
    review,
    review_evidence,
    history,
    module,
    module_version,
    execution_id,
    started_at,
    voucher_date=None,
    opening=None,
    previous_material=None,
    compute=None,
):
    """Evaluate one explicit attempt and return a complete MonthEndResult.

    Entry failures (binding/context/required material/raw parsing) raise
    EfsError. Once identity and evidence can be established, an inconsistent
    history or business validation failure is reported as a ``blocked`` result.

    ``compute`` is an optional professional hook (see :class:`ComputeContext`).
    When it is omitted the EFS-01 fictional single-amount computation runs, so
    existing callers and fixtures keep their exact behaviour.
    """
    require_uuid4(execution_id, "/executionId")
    ids.parse_timestamp(started_at, "/startedAt")
    if history is None:
        fail(E.E_INPUT_REQUIRED, "/history", "history must be supplied explicitly")
    if review is None:
        fail(E.E_INPUT_REQUIRED, "/review", "review must be supplied explicitly")
    check_contexts(binding, company, policy, chart, period, source)
    materials = _result_evidence_materials(
        company, policy, chart, period, source, review, opening, previous_material
    )
    evidence = build_evidence(materials)
    business = business_id(
        binding.company_id,
        binding.ledger_id,
        period.period_id,
        module,
        source.source_system,
        source.source_id,
    )
    current_input = input_sha256(business, company.currency, module_version, evidence)
    if voucher_date is None:
        voucher_date = period.end_date.isoformat()
    ids.parse_date(voucher_date, "/voucher/date")

    try:
        plan = _analyze(
            binding,
            company,
            policy,
            chart,
            period,
            source,
            review,
            review_evidence,
            history,
            module,
            module_version,
            current_input,
            started_at,
            execution_id,
        )
    except EfsError as error:
        return _build_result(
            binding,
            company,
            policy,
            chart,
            period,
            source,
            review,
            evidence,
            module,
            module_version,
            execution_id,
            started_at,
            "rejected",
            None,
            "blocked",
            (),
            (),
            (Issue(error.code, "blocking", _issue_path(error.path), error.message),),
        )

    if plan.decision in ("conflict", "rejected"):
        code = "CONFLICT" if plan.decision == "conflict" else "REJECTED"
        return _build_result(
            binding,
            company,
            policy,
            chart,
            period,
            source,
            review,
            evidence,
            module,
            module_version,
            execution_id,
            started_at,
            plan.decision,
            plan.previous,
            "blocked",
            (),
            (),
            (Issue(code, "blocking", "/review", "the attempt cannot produce candidates"),),
        )

    if plan.decision == "duplicate":
        original = plan.last.result
        if original.execution_record.status == "warning":
            issues = (
                Issue(
                    "REVIEW_REQUIRED",
                    "warning",
                    "/executionRecord/previousExecutionId",
                    "the original warning still requires review",
                ),
            )
            status = "warning"
        else:
            issues = ()
            status = "success"
        return _build_result(
            binding,
            company,
            policy,
            chart,
            period,
            source,
            review,
            evidence,
            module,
            module_version,
            execution_id,
            started_at,
            "duplicate",
            plan.previous,
            status,
            (),
            (),
            issues,
        )

    if compute is not None:
        context = ComputeContext(
            binding=binding,
            company=company,
            policy=policy,
            chart=chart,
            period=period,
            source=source,
            review=review,
            module=module,
            module_version=module_version,
            business_id=business,
            execution_id=execution_id,
            voucher_date=voucher_date,
        )
        try:
            if period.status != "open":
                fail(
                    E.E_PERIOD_CLOSED,
                    "/period/status",
                    "the accounting period is closed",
                )
            details_out, candidates_out, issues_out, status_out = compute(context)
        except EfsError as error:
            status_out = "blocked"
            details_out = ()
            candidates_out = ()
            issues_out = (
                Issue(error.code, "blocking", _issue_path(error.path), error.message),
            )
        else:
            details_out = tuple(details_out)
            candidates_out = tuple(candidates_out)
            issues_out = tuple(issues_out)
            try:
                if status_out != _expected_status(issues_out):
                    fail(
                        E.E_STATUS_INCONSISTENT,
                        "/monthEndResult/issues",
                        "computed status does not match issue severities",
                    )
                if status_out == "blocked" and candidates_out:
                    fail(
                        E.E_STATUS_INCONSISTENT,
                        "/monthEndResult/candidateVouchers",
                        "a blocked result must not carry candidates",
                    )
            except EfsError as error:
                status_out = "blocked"
                details_out = ()
                candidates_out = ()
                issues_out = (
                    Issue(error.code, "blocking", _issue_path(error.path), error.message),
                )
        return _build_result(
            binding,
            company,
            policy,
            chart,
            period,
            source,
            review,
            evidence,
            module,
            module_version,
            execution_id,
            started_at,
            plan.decision,
            plan.previous,
            status_out,
            details_out,
            candidates_out,
            issues_out,
        )

    # new or replace: run the fixed fictional computation, not a business policy.
    details = []
    candidates = []
    issues = []
    status = "success"
    try:
        if period.status != "open":
            fail(E.E_PERIOD_CLOSED, "/period/status", "the accounting period is closed")
        raw_value = parse_amount_text(source.amount_text, "/source/amount")
        amount_value = quantize_amount(
            raw_value, policy.scale, policy.rounding, "/source/amount"
        )
        amount_text = format_amount(amount_value, policy.scale)
        delta_text = rounding_delta(amount_value, raw_value)
        slot = "main" if amount_value > 0 and review.financial_status != "notRequired" else None
        details.append(
            Detail("d1", source.amount_text, amount_text, delta_text, slot)
        )
        if slot is not None:
            entries = (
                Entry(source.debit_code, "debit", amount_text),
                Entry(source.credit_code, "credit", amount_text),
            )
            voucher = build_candidate_voucher(
                binding.company_id,
                binding.ledger_id,
                period.period_id,
                voucher_date,
                company.currency,
                module,
                source.source_system,
                source.source_id,
                business,
                execution_id,
                slot,
                "虚构校验样例",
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
                expected_module=module,
                expected_source_system=source.source_system,
                expected_source_id=source.source_id,
            )
            candidates.append(voucher)
    except EfsError as error:
        status = "blocked"
        issues.append(
            Issue(error.code, "blocking", _issue_path(error.path), error.message)
        )
        candidates = []
        details = [
            Detail(
                detail.detail_id,
                detail.raw_amount,
                detail.amount,
                detail.rounding_delta,
                None,
            )
            for detail in details
        ]
    return _build_result(
        binding,
        company,
        policy,
        chart,
        period,
        source,
        review,
        evidence,
        module,
        module_version,
        execution_id,
        started_at,
        plan.decision,
        plan.previous,
        status,
        tuple(details),
        tuple(candidates),
        tuple(issues),
    )


# ---------------------------------------------------------------------------
# Offline bundle verification
# ---------------------------------------------------------------------------


def _read(directory, name):
    path = os.path.join(directory, name)
    if not os.path.isfile(path):
        fail(E.E_FILE_MISSING, "/" + name, "required material file is missing")
    return load_path(path)


def _load_snapshot(directory, role, record):
    if role not in {entry["role"] for entry in record.evidence}:
        return None
    obj = _read(directory, role + ".json")
    _parse_snapshot_identity(obj, "/" + role)
    return obj


def verify_bundle_dir(directory):
    """Verify one explicit material directory; return a small summary mapping."""
    if not os.path.isdir(directory):
        fail(E.E_FILE_MISSING, "/", "material directory is missing")
    binding = WorkspaceBinding.from_mapping(_read(directory, "workspace-binding.json"))
    company = Company.from_mapping(_read(directory, "company.json"))
    policy = AccountingPolicy.from_mapping(_read(directory, "accounting-policy.json"))
    chart = ChartOfAccounts.from_mapping(_read(directory, "chart-of-accounts.json"))
    period = AccountingPeriod.from_mapping(_read(directory, "accounting-period.json"))
    source = SourceDocument.from_mapping(_read(directory, "source.json"))
    record = ExecutionRecord.from_mapping(_read(directory, "execution-record.json"))
    result = parse_month_end_result(_read(directory, "month-end-result.json"))
    review = parse_review(_read(directory, "review.json"))
    review_evidence = parse_review_evidence(_read(directory, "review-evidence.json"))
    history = parse_history(_read(directory, "history.json"))

    check_contexts(binding, company, policy, chart, period, source)
    if result.execution_record != record:
        fail(
            E.E_RESULT_INCONSISTENT,
            "/execution-record.json",
            "standalone and embedded execution records differ",
        )
    voucher = None
    if result.candidate_vouchers:
        voucher = parse_voucher(_read(directory, "voucher.json"))
        if result.candidate_vouchers[0] != voucher:
            fail(
                E.E_RESULT_INCONSISTENT,
                "/voucher.json",
                "standalone and embedded voucher differ",
            )

    business = business_id(
        binding.company_id,
        binding.ledger_id,
        period.period_id,
        record.module,
        source.source_system,
        source.source_id,
    )
    for name, value in (
        ("/execution-record.json/businessId", record.business_id),
        ("/review.json/businessId", review.business_id),
    ):
        if value != business:
            fail(E.E_DIGEST_MISMATCH, name, "businessId is not derivable from the identity")
    if voucher is not None and voucher.business_id != business:
        fail(
            E.E_DIGEST_MISMATCH,
            "/voucher.json/businessId",
            "businessId is not derivable from the identity",
        )

    opening = _load_snapshot(directory, "opening", record)
    previous_material = _load_snapshot(directory, "previous", record)
    materials = _result_evidence_materials(
        company, policy, chart, period, source, review, opening, previous_material
    )
    evidence = build_evidence(materials)
    if [dict(entry) for entry in record.evidence] != evidence:
        fail(
            E.E_EVIDENCE_MISMATCH,
            "/execution-record.json/evidence",
            "evidence does not match the supplied materials",
        )
    current_input = input_sha256(business, company.currency, record.module_version, evidence)
    if current_input != record.input_sha256:
        fail(
            E.E_DIGEST_MISMATCH,
            "/execution-record.json/inputSha256",
            "inputSha256 does not match",
        )
    expected_output = output_sha256(
        [detail.to_dict() for detail in result.details],
        [voucher_item.to_dict() for voucher_item in result.candidate_vouchers],
        [issue.to_dict() for issue in result.issues],
    )
    if expected_output != record.output_sha256:
        fail(
            E.E_DIGEST_MISMATCH,
            "/execution-record.json/outputSha256",
            "outputSha256 does not match",
        )

    validate_result_against_context(
        result,
        binding,
        company,
        policy,
        chart,
        period,
        source,
        business,
        require_open=False,
    )
    try:
        plan = _analyze(
            binding,
            company,
            policy,
            chart,
            period,
            source,
            review,
            review_evidence,
            history,
            record.module,
            record.module_version,
            record.input_sha256,
            record.started_at,
            record.execution_id,
        )
    except EfsError:
        # A recorded rejection encodes the very reason the analysis rejects.
        if record.decision != "rejected" or record.status != "blocked":
            raise
        if result.candidate_vouchers:
            fail(
                E.E_STATUS_INCONSISTENT,
                "/month-end-result.json/candidateVouchers",
                "a rejected result must not carry candidates",
            )
    else:
        _check_recorded_decision(result, plan)
    return {
        "businessId": business,
        "executionId": record.execution_id,
        "status": record.status,
        "decision": record.decision,
        "evidence": len(record.evidence),
        "history": len(history),
    }


def _check_recorded_decision(result, plan):
    record = result.execution_record
    if record.decision != plan.decision:
        fail(
            E.E_DECISION_INVALID,
            "/execution-record.json/decision",
            "the recorded decision does not follow from the supplied materials",
        )
    if plan.decision in ("duplicate", "conflict", "replace"):
        if record.previous_execution_id != plan.previous:
            fail(
                E.E_DECISION_INVALID,
                "/execution-record.json/previousExecutionId",
                "previousExecutionId does not match the version chain",
            )
    if plan.decision == "duplicate":
        if result.details or result.candidate_vouchers:
            fail(
                E.E_DECISION_INVALID,
                "/month-end-result.json",
                "a duplicate carries no details or candidates",
            )
        original = plan.last.result
        if original.execution_record.status == "warning":
            if (
                record.status != "warning"
                or len(result.issues) != 1
                or result.issues[0].path != "/executionRecord/previousExecutionId"
            ):
                fail(
                    E.E_STATUS_INCONSISTENT,
                    "/month-end-result.json/issues",
                    "a warning duplicate keeps exactly one review warning",
                )
        else:
            if record.status != "success" or result.issues:
                fail(
                    E.E_STATUS_INCONSISTENT,
                    "/execution-record.json/status",
                    "a successful duplicate keeps the original status",
                )
    if plan.decision in ("conflict", "rejected") and record.status != "blocked":
        fail(
            E.E_STATUS_INCONSISTENT,
            "/execution-record.json/status",
            "this decision must be blocked",
        )


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="month_end_result.py",
        description="Verify one explicit EFS-01 month-end material directory.",
    )
    parser.add_argument("--verify", metavar="DIR", help="material directory to verify")
    args = parser.parse_args(argv)
    if not args.verify:
        sys.stderr.write("EFS_USAGE: --verify DIR is required\n")
        return 3
    try:
        summary = verify_bundle_dir(args.verify)
    except EfsError as error:
        sys.stderr.write(
            "EFS_VERIFY_FAILED code=%s path=%s message=%s\n"
            % (error.code, error.path, error.message)
        )
        # The verification rejects the recorded attempt; the exit code stays
        # nonzero, and this verdict is distinct from a successful result.
        print("decision=rejected")
        return 2
    except Exception:  # pragma: no cover - defensive, never echo input values
        sys.stderr.write("EFS_VERIFY_FAILED code=EFS_INTERNAL path=/ message=unexpected failure\n")
        return 2
    print("EFS-01 verification: OK")
    print(
        "businessId=%s executionId=%s status=%s decision=%s evidence=%d history=%d"
        % (
            summary["businessId"],
            summary["executionId"],
            summary["status"],
            summary["decision"],
            summary["evidence"],
            summary["history"],
        )
    )
    print("materials are internally consistent; business status is not confirmed by this check")
    print("fixture-check-01 only simulates an external verification")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Candidate voucher model, exact entry validation and round-trip support."""

from dataclasses import dataclass

from . import ids
from .amounts import fraction_digits, parse_amount_text, sum_decimals
from .contexts import require_date_in_period, resolve_account
from .errors import (
    E_AMOUNT_NEGATIVE,
    E_AMOUNT_SCALE,
    E_CONTEXT_MISMATCH,
    E_PERIOD_CLOSED,
    E_VOUCHER_ENTRIES,
    E_VOUCHER_STATUS,
    E_VOUCHER_UNBALANCED,
    E_VERSION_UNSUPPORTED,
    fail,
)
from .fields import (
    check_fields,
    require_array,
    require_enum,
    require_object,
    require_text,
    require_uuid4,
)
from .identity import voucher_id

VERSION_VOUCHER = "efs/voucher/v1"
SIDES = ("debit", "credit")


@dataclass(frozen=True)
class Entry:
    account_code: str
    side: str
    amount: str

    def to_dict(self):
        return {
            "accountCode": self.account_code,
            "side": self.side,
            "amount": self.amount,
        }


@dataclass(frozen=True)
class Voucher:
    company_id: str
    ledger_id: str
    period_id: str
    date: str
    currency: str
    module: str
    source_system: str
    source_id: str
    business_id: str
    execution_id: str
    slot: str
    voucher_id: str
    summary: str
    entries: tuple

    def to_dict(self):
        return {
            "schemaVersion": VERSION_VOUCHER,
            "status": "candidate",
            "companyId": self.company_id,
            "ledgerId": self.ledger_id,
            "periodId": self.period_id,
            "date": self.date,
            "currency": self.currency,
            "module": self.module,
            "sourceSystem": self.source_system,
            "sourceId": self.source_id,
            "businessId": self.business_id,
            "executionId": self.execution_id,
            "slot": self.slot,
            "voucherId": self.voucher_id,
            "summary": self.summary,
            "entries": [entry.to_dict() for entry in self.entries],
        }


def parse_entries(value, path):
    entries = []
    for index, raw in enumerate(require_array(value, path)):
        item_path = "%s/%d" % (path, index)
        require_object(raw, item_path)
        check_fields(raw, ("accountCode", "side", "amount"), item_path)
        code = ids.require_id(raw["accountCode"], item_path + "/accountCode")
        side = require_enum(raw["side"], SIDES, item_path + "/side")
        amount = raw["amount"]
        if type(amount) is not str:
            fail(E_AMOUNT_NEGATIVE, item_path + "/amount", "amount must be a decimal string")
        value_decimal = parse_amount_text(amount, item_path + "/amount")
        if value_decimal <= 0:
            fail(E_AMOUNT_NEGATIVE, item_path + "/amount", "entry amount must be greater than zero")
        entries.append(Entry(code, side, amount))
    return tuple(entries)


def validate_entry_set(entries, path="/entries"):
    if len(entries) < 2:
        fail(E_VOUCHER_ENTRIES, path, "a voucher needs at least two entries")
    debit = [parse_amount_text(entry.amount, path) for entry in entries if entry.side == "debit"]
    credit = [parse_amount_text(entry.amount, path) for entry in entries if entry.side == "credit"]
    if not debit or not credit:
        fail(E_VOUCHER_ENTRIES, path, "a voucher needs at least one debit and one credit")
    debit_total = sum_decimals(debit, path)
    credit_total = sum_decimals(credit, path)
    if debit_total != credit_total:
        fail(E_VOUCHER_UNBALANCED, path, "debit and credit totals are not exactly equal")


def parse_voucher(obj, path="/voucher"):
    require_object(obj, path)
    check_fields(
        obj,
        (
            "schemaVersion",
            "status",
            "companyId",
            "ledgerId",
            "periodId",
            "date",
            "currency",
            "module",
            "sourceSystem",
            "sourceId",
            "businessId",
            "executionId",
            "slot",
            "voucherId",
            "summary",
            "entries",
        ),
        path,
    )
    if obj["schemaVersion"] != VERSION_VOUCHER:
        fail(E_VERSION_UNSUPPORTED, path + "/schemaVersion", "unsupported schemaVersion")
    if obj["status"] != "candidate":
        fail(E_VOUCHER_STATUS, path + "/status", "only candidate vouchers are accepted")
    execution_id = require_uuid4(obj["executionId"], path + "/executionId")
    slot = ids.require_id(obj["slot"], path + "/slot")
    expected_voucher_id = voucher_id(execution_id, slot)
    if obj["voucherId"] != expected_voucher_id:
        fail(E_CONTEXT_MISMATCH, path + "/voucherId", "voucherId is not executionId/slot")
    entries = parse_entries(obj["entries"], path + "/entries")
    validate_entry_set(entries, path + "/entries")
    return Voucher(
        company_id=ids.require_id(obj["companyId"], path + "/companyId"),
        ledger_id=ids.require_id(obj["ledgerId"], path + "/ledgerId"),
        period_id=ids.require_id(obj["periodId"], path + "/periodId"),
        date=ids.parse_date(obj["date"], path + "/date").isoformat(),
        currency=ids.require_currency(obj["currency"], path + "/currency"),
        module=ids.require_id(obj["module"], path + "/module"),
        source_system=ids.require_id(obj["sourceSystem"], path + "/sourceSystem"),
        source_id=ids.require_id(obj["sourceId"], path + "/sourceId"),
        business_id=ids.require_hash(obj["businessId"], path + "/businessId"),
        execution_id=execution_id,
        slot=slot,
        voucher_id=expected_voucher_id,
        summary=require_text(obj["summary"], path + "/summary"),
        entries=entries,
    )


def build_candidate_voucher(
    company_id,
    ledger_id,
    period_id,
    date,
    currency,
    module,
    source_system,
    source_id,
    business_id,
    execution_id,
    slot,
    summary,
    entries,
):
    """Construct a candidate from explicit values, then re-parse it strictly."""
    entries = tuple(entries)
    validate_entry_set(entries, "/voucher/entries")
    obj = {
        "schemaVersion": VERSION_VOUCHER,
        "status": "candidate",
        "companyId": company_id,
        "ledgerId": ledger_id,
        "periodId": period_id,
        "date": date,
        "currency": currency,
        "module": module,
        "sourceSystem": source_system,
        "sourceId": source_id,
        "businessId": business_id,
        "executionId": execution_id,
        "slot": slot,
        "voucherId": voucher_id(execution_id, slot),
        "summary": summary,
        "entries": [entry.to_dict() for entry in entries],
    }
    return parse_voucher(obj)


def validate_voucher_against_context(
    voucher,
    binding,
    company,
    policy,
    chart,
    period,
    expected_business_id,
    expected_execution_id=None,
    require_open=True,
    expected_module=None,
    expected_source_system=None,
    expected_source_id=None,
):
    """Validate a structurally valid voucher against the explicit contexts."""
    checks = (
        ("companyId", voucher.company_id, binding.company_id),
        ("ledgerId", voucher.ledger_id, binding.ledger_id),
        ("currency", voucher.currency, company.currency),
        ("periodId", voucher.period_id, period.period_id),
        ("businessId", voucher.business_id, expected_business_id),
    )
    for field, actual, expected in checks:
        if actual != expected:
            fail(
                E_CONTEXT_MISMATCH,
                "/voucher/" + field,
                "voucher field does not match the validated context",
            )
    if expected_execution_id is not None and voucher.execution_id != expected_execution_id:
        fail(
            E_CONTEXT_MISMATCH,
            "/voucher/executionId",
            "voucher does not belong to the execution under validation",
        )
    for field, actual, expected in (
        ("module", voucher.module, expected_module),
        ("sourceSystem", voucher.source_system, expected_source_system),
        ("sourceId", voucher.source_id, expected_source_id),
    ):
        if expected is not None and actual != expected:
            fail(
                E_CONTEXT_MISMATCH,
                "/voucher/" + field,
                "voucher source identity does not match the validated context",
            )
    date_value = ids.parse_date(voucher.date, "/voucher/date")
    require_date_in_period(date_value, period, "/voucher/date")
    if require_open and period.status != "open":
        fail(E_PERIOD_CLOSED, "/period/status", "the accounting period is closed")
    for index, entry in enumerate(voucher.entries):
        item_path = "/voucher/entries/%d" % index
        resolve_account(chart, entry.account_code, item_path + "/accountCode")
        if fraction_digits(entry.amount) != policy.scale:
            fail(
                E_AMOUNT_SCALE,
                item_path + "/amount",
                "entry amount does not use the policy scale exactly",
            )

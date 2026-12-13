"""The four strict context inputs plus the external workspace binding.

All four context objects are immutable and are matched against the explicit
``(companyId, ledgerId, currency)`` binding supplied by the caller. Nothing in
this module scans directories, remembers a previous selection, or derives an
identity from a display name or a path.
"""

import datetime
from dataclasses import dataclass

from . import ids
from .amounts import parse_amount_text
from .errors import (
    E_ACCOUNT_DISABLED,
    E_ACCOUNT_NOT_POSTABLE,
    E_ACCOUNT_UNKNOWN,
    E_CONTEXT_BINDING,
    E_CONTEXT_MISMATCH,
    E_POLICY_COVERAGE,
    E_STRUCT_DUPLICATE,
    E_STRUCT_ORDER,
    E_VERSION_UNSUPPORTED,
    fail,
)
from .fields import (
    check_fields,
    require_array,
    require_bool,
    require_enum,
    require_int,
    require_object,
    require_text,
)

VERSION_COMPANY = "efs/company/v1"
VERSION_POLICY = "efs/accounting-policy/v1"
VERSION_CHART = "efs/chart-of-accounts/v1"
VERSION_PERIOD = "efs/accounting-period/v1"


def _check_version(obj, expected, path):
    value = obj.get("schemaVersion")
    if value != expected:
        fail(E_VERSION_UNSUPPORTED, path + "/schemaVersion", "unsupported schemaVersion")


@dataclass(frozen=True)
class Company:
    company_id: str
    ledger_id: str
    name: str
    currency: str

    @classmethod
    def from_mapping(cls, obj, path="/company"):
        require_object(obj, path)
        check_fields(
            obj,
            ("schemaVersion", "companyId", "ledgerId", "name", "currency"),
            path,
        )
        _check_version(obj, VERSION_COMPANY, path)
        return cls(
            company_id=ids.require_id(obj["companyId"], path + "/companyId"),
            ledger_id=ids.require_id(obj["ledgerId"], path + "/ledgerId"),
            name=require_text(obj["name"], path + "/name"),
            currency=ids.require_currency(obj["currency"], path + "/currency"),
        )

    def to_dict(self):
        return {
            "schemaVersion": VERSION_COMPANY,
            "companyId": self.company_id,
            "ledgerId": self.ledger_id,
            "name": self.name,
            "currency": self.currency,
        }


@dataclass(frozen=True)
class AccountingPolicy:
    company_id: str
    ledger_id: str
    policy_id: str
    revision: int
    valid_from: datetime.date
    valid_to: datetime.date
    scale: int
    rounding: str

    @classmethod
    def from_mapping(cls, obj, path="/policy"):
        require_object(obj, path)
        check_fields(
            obj,
            (
                "schemaVersion",
                "companyId",
                "ledgerId",
                "policyId",
                "revision",
                "validFrom",
                "validTo",
                "scale",
                "rounding",
            ),
            path,
        )
        _check_version(obj, VERSION_POLICY, path)
        valid_from = ids.parse_date(obj["validFrom"], path + "/validFrom")
        valid_to = ids.parse_date(obj["validTo"], path + "/validTo")
        if valid_to < valid_from:
            fail(E_CONTEXT_MISMATCH, path + "/validTo", "validTo precedes validFrom")
        return cls(
            company_id=ids.require_id(obj["companyId"], path + "/companyId"),
            ledger_id=ids.require_id(obj["ledgerId"], path + "/ledgerId"),
            policy_id=ids.require_id(obj["policyId"], path + "/policyId"),
            revision=require_int(obj["revision"], path + "/revision", minimum=1),
            valid_from=valid_from,
            valid_to=valid_to,
            scale=require_int(obj["scale"], path + "/scale", minimum=0, maximum=64),
            rounding=require_enum(
                obj["rounding"], ("HALF_UP", "HALF_EVEN"), path + "/rounding"
            ),
        )

    def covers(self, period_id):
        first, last = ids.month_bounds(period_id)
        return self.valid_from <= first and self.valid_to >= last

    def to_dict(self):
        return {
            "schemaVersion": VERSION_POLICY,
            "companyId": self.company_id,
            "ledgerId": self.ledger_id,
            "policyId": self.policy_id,
            "revision": self.revision,
            "validFrom": self.valid_from.isoformat(),
            "validTo": self.valid_to.isoformat(),
            "scale": self.scale,
            "rounding": self.rounding,
        }


@dataclass(frozen=True)
class Account:
    code: str
    name: str
    enabled: bool
    postable: bool

    def to_dict(self):
        return {
            "code": self.code,
            "name": self.name,
            "enabled": self.enabled,
            "postable": self.postable,
        }


@dataclass(frozen=True)
class ChartOfAccounts:
    company_id: str
    ledger_id: str
    chart_id: str
    revision: int
    period_id: str
    accounts: tuple

    @classmethod
    def from_mapping(cls, obj, path="/chart"):
        require_object(obj, path)
        check_fields(
            obj,
            (
                "schemaVersion",
                "companyId",
                "ledgerId",
                "chartId",
                "revision",
                "periodId",
                "accounts",
            ),
            path,
        )
        _check_version(obj, VERSION_CHART, path)
        accounts_out = []
        seen = set()
        previous = None
        for index, raw in enumerate(
            require_array(obj["accounts"], path + "/accounts")
        ):
            item_path = "%s/accounts/%d" % (path, index)
            check_fields(
                raw,
                ("code", "name", "enabled", "postable"),
                item_path,
            )
            code = ids.require_id(raw["code"], item_path + "/code")
            if code in seen:
                fail(E_STRUCT_DUPLICATE, item_path + "/code", "duplicate account code")
            if previous is not None and code < previous:
                fail(
                    E_STRUCT_ORDER,
                    item_path + "/code",
                    "accounts must be sorted by code ascending",
                )
            seen.add(code)
            previous = code
            accounts_out.append(
                Account(
                    code=code,
                    name=require_text(raw["name"], item_path + "/name"),
                    enabled=require_bool(raw["enabled"], item_path + "/enabled"),
                    postable=require_bool(raw["postable"], item_path + "/postable"),
                )
            )
        if not accounts_out:
            fail(E_STRUCT_ORDER, path + "/accounts", "accounts must not be empty")
        return cls(
            company_id=ids.require_id(obj["companyId"], path + "/companyId"),
            ledger_id=ids.require_id(obj["ledgerId"], path + "/ledgerId"),
            chart_id=ids.require_id(obj["chartId"], path + "/chartId"),
            revision=require_int(obj["revision"], path + "/revision", minimum=1),
            period_id=ids.require_id(obj["periodId"], path + "/periodId"),
            accounts=tuple(accounts_out),
        )

    def to_dict(self):
        return {
            "schemaVersion": VERSION_CHART,
            "companyId": self.company_id,
            "ledgerId": self.ledger_id,
            "chartId": self.chart_id,
            "revision": self.revision,
            "periodId": self.period_id,
            "accounts": [account.to_dict() for account in self.accounts],
        }


@dataclass(frozen=True)
class AccountingPeriod:
    company_id: str
    ledger_id: str
    period_id: str
    start_date: datetime.date
    end_date: datetime.date
    status: str

    @classmethod
    def from_mapping(cls, obj, path="/period"):
        require_object(obj, path)
        check_fields(
            obj,
            (
                "schemaVersion",
                "companyId",
                "ledgerId",
                "periodId",
                "startDate",
                "endDate",
                "status",
            ),
            path,
        )
        _check_version(obj, VERSION_PERIOD, path)
        period_id = ids.require_id(obj["periodId"], path + "/periodId")
        first, last = ids.month_bounds(period_id)
        start = ids.parse_date(obj["startDate"], path + "/startDate")
        end = ids.parse_date(obj["endDate"], path + "/endDate")
        if start != first:
            fail(
                E_CONTEXT_MISMATCH,
                path + "/startDate",
                "startDate is not the first day of the period month",
            )
        if end != last:
            fail(
                E_CONTEXT_MISMATCH,
                path + "/endDate",
                "endDate is not the last day of the period month",
            )
        return cls(
            company_id=ids.require_id(obj["companyId"], path + "/companyId"),
            ledger_id=ids.require_id(obj["ledgerId"], path + "/ledgerId"),
            period_id=period_id,
            start_date=start,
            end_date=end,
            status=require_enum(obj["status"], ("open", "closed"), path + "/status"),
        )

    def to_dict(self):
        return {
            "schemaVersion": VERSION_PERIOD,
            "companyId": self.company_id,
            "ledgerId": self.ledger_id,
            "periodId": self.period_id,
            "startDate": self.start_date.isoformat(),
            "endDate": self.end_date.isoformat(),
            "status": self.status,
        }


@dataclass(frozen=True)
class WorkspaceBinding:
    company_id: str
    ledger_id: str
    currency: str

    @classmethod
    def from_mapping(cls, obj, path="/binding"):
        require_object(obj, path)
        check_fields(obj, ("companyId", "ledgerId", "currency"), path)
        return cls(
            company_id=ids.require_id(obj["companyId"], path + "/companyId"),
            ledger_id=ids.require_id(obj["ledgerId"], path + "/ledgerId"),
            currency=ids.require_currency(obj["currency"], path + "/currency"),
        )

    def to_dict(self):
        return {
            "companyId": self.company_id,
            "ledgerId": self.ledger_id,
            "currency": self.currency,
        }


@dataclass(frozen=True)
class SourceDocument:
    """The fictional module input. It intentionally has no public Schema."""

    company_id: str
    ledger_id: str
    period_id: str
    source_system: str
    source_id: str
    amount_text: str
    debit_code: str
    credit_code: str

    @classmethod
    def from_mapping(cls, obj, path="/source"):
        require_object(obj, path)
        check_fields(
            obj,
            (
                "companyId",
                "ledgerId",
                "periodId",
                "sourceSystem",
                "sourceId",
                "amount",
                "debitCode",
                "creditCode",
            ),
            path,
        )
        amount = parse_amount_text(obj["amount"], path + "/amount")
        del amount
        return cls(
            company_id=ids.require_id(obj["companyId"], path + "/companyId"),
            ledger_id=ids.require_id(obj["ledgerId"], path + "/ledgerId"),
            period_id=ids.require_id(obj["periodId"], path + "/periodId"),
            source_system=ids.require_id(obj["sourceSystem"], path + "/sourceSystem"),
            source_id=ids.require_id(obj["sourceId"], path + "/sourceId"),
            amount_text=obj["amount"],
            debit_code=ids.require_id(obj["debitCode"], path + "/debitCode"),
            credit_code=ids.require_id(obj["creditCode"], path + "/creditCode"),
        )

    def to_dict(self):
        return {
            "companyId": self.company_id,
            "ledgerId": self.ledger_id,
            "periodId": self.period_id,
            "sourceSystem": self.source_system,
            "sourceId": self.source_id,
            "amount": self.amount_text,
            "debitCode": self.debit_code,
            "creditCode": self.credit_code,
        }


def check_binding(binding, company):
    """Require the Company object to match the external binding exactly."""
    pairs = (
        ("companyId", company.company_id, binding.company_id),
        ("ledgerId", company.ledger_id, binding.ledger_id),
        ("currency", company.currency, binding.currency),
    )
    for field, actual, expected in pairs:
        if actual != expected:
            fail(
                E_CONTEXT_BINDING,
                "/company/" + field,
                "company does not match the workspace binding",
            )


def check_contexts(binding, company, policy, chart, period, source):
    """Validate the binding and all cross-object context identities."""
    check_binding(binding, company)
    objects = (
        ("/policy", policy),
        ("/chart", chart),
        ("/period", period),
        ("/source", source),
    )
    for path, item in objects:
        if item.company_id != binding.company_id:
            fail(
                E_CONTEXT_MISMATCH,
                path + "/companyId",
                "object belongs to a different company than the binding",
            )
        if item.ledger_id != binding.ledger_id:
            fail(
                E_CONTEXT_MISMATCH,
                path + "/ledgerId",
                "object belongs to a different ledger than the binding",
            )
    if not policy.covers(period.period_id):
        fail(
            E_POLICY_COVERAGE,
            "/policy/validTo",
            "policy does not cover the whole accounting period",
        )
    if chart.period_id != period.period_id:
        fail(
            E_CONTEXT_MISMATCH,
            "/chart/periodId",
            "chart snapshot does not belong to the accounting period",
        )
    if source.period_id != period.period_id:
        fail(
            E_CONTEXT_MISMATCH,
            "/source/periodId",
            "source does not belong to the accounting period",
        )


def require_date_in_period(date_value, period, path):
    if date_value < period.start_date or date_value > period.end_date:
        fail(E_CONTEXT_MISMATCH, path, "date falls outside the accounting period")


def resolve_account(chart, code, path):
    for account in chart.accounts:
        if account.code == code:
            if not account.enabled:
                fail(E_ACCOUNT_DISABLED, path, "account is disabled")
            if not account.postable:
                fail(E_ACCOUNT_NOT_POSTABLE, path, "account is not postable")
            return account
    fail(E_ACCOUNT_UNKNOWN, path, "account is not present in the chart snapshot")

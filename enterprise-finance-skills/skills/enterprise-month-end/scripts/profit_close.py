#!/usr/bin/env python3
"""EFS-06 profit-close engine (source-tree thin assembly over EFS-01).

Boundaries (mirrors the EFS-06 contract):

* One explicit company, ledger, currency, natural month and business unit.
* EFS-06 fixes one closing business key per company, ledger and natural month.
  The EFS-01 ``businessId`` formula is unchanged; the module source strongly
  validates a fixed business ``sourceSystem`` and a period-stable business
  ``sourceId``. The actual export/batch id is carried only as independent
  source evidence (``export``) and never changes the business identity, so a
  re-export cannot open a second closing business key.
* The only ledger input is an externally confirmed, versioned adjusted trial
  balance (``efs/profit-close-source/v2``). The trial balance is a separate
  material: this module never builds it from its own candidates, history or
  output, and never writes to it. A ``trialBalanceSha256`` over exactly the
  supplied balances plus an explicit external confirmation object make that
  independence and confirmation checkable.
* The supplied adjusted trial balance must itself balance exactly (total debits
  equal total credits). That is the *input* balance. Each generated closing
  candidate is balanced separately, per voucher. The two checks are distinct
  and are reported separately; the input check is not the candidate check.
* Account classification is an explicit, versioned module resource
  (``efs/profit-close-classification/v1``) keyed to the same chart id, chart
  revision, period, company and ledger. Codes are never classified by a prefix.
  Missing classification, conflicting mapping, an unknown or non-postable
  account, an abnormal balance with no defined handling, or a balance that is
  not exact at the policy scale blocks the attempt.
* One candidate voucher is produced per non-zero profit-and-loss account. A
  zero balance produces no entry. Candidates are candidates only: this module
  never posts, closes a period, writes state, or treats a candidate as a ledger
  fact.
* All identity, evidence, duplication/history and result construction reuse the
  frozen EFS-01 month-end layer: ``month_end_result._analyze`` and
  ``month_end_result._build_result``. No anti-duplicate rule is copied here.

The module is a source-tree assembly only. Packaging the governed EFS-01 copy
and wiring the unified Skill entry point is deferred to the joint task.

EFS-R08 adds a *batch product path* on the same entry point (``basis`` and
``close`` subcommands, implemented in ``profit_close_batch``). It reuses the
exact closing computation above through :func:`compute_closing`, but accepts a
simplified batch document, remembers account classification and the current
year-profit account in an external state root, and emits aggregated candidate
vouchers. The legacy ``--evaluate`` / ``--bundle`` / ``--example`` path and its
per-account candidate vouchers are unchanged.
"""

import argparse
import decimal
import json
import os
import sys
import uuid
from dataclasses import dataclass


def _find_project_root(start):
    """Locate the EFS-01 project root from this module's own location."""
    current = os.path.dirname(os.path.abspath(start))
    while True:
        if os.path.isfile(os.path.join(current, "month_end_result.py")):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            raise ImportError(
                "EFS-01 month_end_result.py was not found above the profit-close module"
            )
        current = parent


_PROJECT_ROOT = _find_project_root(__file__)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import month_end_result as _mer  # noqa: E402
from efs_core import errors as E  # noqa: E402
from efs_core import ids  # noqa: E402
from efs_core.amounts import (  # noqa: E402
    format_amount,
    parse_amount_text,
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
    WorkspaceBinding,
    check_contexts,
)
from efs_core.errors import EfsError, fail  # noqa: E402
from efs_core.fields import (  # noqa: E402
    check_fields,
    require_array,
    require_bool,
    require_enum,
    require_int,
    require_object,
    require_text,
    require_uuid4,
)
from efs_core.identity import build_evidence, business_id, input_sha256  # noqa: E402
from efs_core.jsonstrict import load_path  # noqa: E402
from efs_core.voucher import (  # noqa: E402
    Entry,
    build_candidate_voucher,
    validate_voucher_against_context,
)

MODULE = "profit-close"
MODULE_VERSION = "1.1.0"

SOURCE_VERSION = "efs/profit-close-source/v2"
CLASSIFICATION_VERSION = "efs/profit-close-classification/v1"
VERIFICATION_VERSION = "efs/profit-close-verification/v2"

SOURCE_MATERIAL_KIND = "confirmed-adjusted-trial-balance"
SOURCE_ORIGIN_EXTERNAL = "external"
CONFIRMATION_KIND = "external-confirmation"

SIDES = ("debit", "credit")
CLASSIFICATIONS = ("revenue", "expense", "balanceSheet")
ABNORMAL_MODES = ("mirror", "block")

# Stable, module-owned blocking issue codes. A blocked attempt publishes no
# candidate and never claims a ledger fact.
ISSUE_SOURCE_KIND = "PROFIT_CLOSE_SOURCE_KIND"
ISSUE_SOURCE_NOT_EXTERNAL = "PROFIT_CLOSE_SOURCE_NOT_EXTERNAL"
ISSUE_SOURCE_IDENTITY = "PROFIT_CLOSE_SOURCE_IDENTITY"
ISSUE_UNCONFIRMED = "PROFIT_CLOSE_UNCONFIRMED"
ISSUE_CONFIRMATION_TIME = "PROFIT_CLOSE_CONFIRMATION_TIME"
ISSUE_TRIAL_BALANCE_DIGEST = "PROFIT_CLOSE_TRIAL_BALANCE_DIGEST"
ISSUE_TRIAL_BALANCE_UNBALANCED = "PROFIT_CLOSE_TRIAL_BALANCE_UNBALANCED"
ISSUE_CLASSIFICATION_MISMATCH = "PROFIT_CLOSE_CLASSIFICATION_MISMATCH"
ISSUE_CHART_VERSION_MISMATCH = "PROFIT_CLOSE_CHART_VERSION_MISMATCH"
ISSUE_CLASSIFICATION_MISSING = "PROFIT_CLOSE_CLASSIFICATION_MISSING"
ISSUE_CLASSIFICATION_UNKNOWN_ACCOUNT = "PROFIT_CLOSE_CLASSIFICATION_UNKNOWN_ACCOUNT"
ISSUE_MAPPING_CONFLICT = "PROFIT_CLOSE_MAPPING_CONFLICT"
ISSUE_ABNORMAL_UNDEFINED = "PROFIT_CLOSE_ABNORMAL_DIRECTION_UNDEFINED"
ISSUE_ABNORMAL_BLOCKED = "PROFIT_CLOSE_ABNORMAL_BALANCE"
ISSUE_ROUNDING_REQUIRED = "PROFIT_CLOSE_ROUNDING_REQUIRED"
ISSUE_ACCOUNT_UNKNOWN = "PROFIT_CLOSE_ACCOUNT_UNKNOWN"
ISSUE_ACCOUNT_DISABLED = "PROFIT_CLOSE_ACCOUNT_DISABLED"
ISSUE_ACCOUNT_NOT_POSTABLE = "PROFIT_CLOSE_ACCOUNT_NOT_POSTABLE"
ISSUE_PROFIT_ACCOUNT_INVALID = "PROFIT_CLOSE_PROFIT_ACCOUNT_INVALID"


def _opposite(side):
    return "credit" if side == "debit" else "debit"


def _format_signed(value, scale):
    """Render a signed Decimal with exactly ``scale`` fractional digits."""
    if value == 0:
        return "0" if scale == 0 else "0." + "0" * scale
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if scale == 0:
        return text
    if "." not in text:
        text += "."
    whole, fraction = text.split(".", 1)
    fraction = (fraction + "0" * scale)[:scale]
    return whole + "." + fraction


def canonical_source_id(period_id):
    """The one period-stable business source id for the profit-close unit.

    EFS-06 fixes the closing granularity at one business key per company,
    ledger and natural month. The business ``sourceId`` therefore derives only
    from the period; the export/batch number is never part of it.
    """
    return "profit-close-%s" % period_id


# ---------------------------------------------------------------------------
# Versioned module inputs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Ref:
    id: str
    sha256: str


def _parse_ref(obj, path):
    require_object(obj, path)
    check_fields(obj, ("id", "sha256"), path)
    return Ref(
        id=ids.require_id(obj["id"], path + "/id"),
        sha256=ids.require_hash(obj["sha256"], path + "/sha256"),
    )


@dataclass(frozen=True)
class Confirmation:
    """The external confirmation carried by the trial-balance material."""

    kind: str
    confirmed: bool
    external: bool
    confirmed_at: str
    basis_id: str

    @classmethod
    def from_mapping(cls, obj, path):
        require_object(obj, path)
        check_fields(
            obj, ("kind", "confirmed", "external", "confirmedAt", "basisId"), path
        )
        if obj["kind"] != CONFIRMATION_KIND:
            fail(E.E_VALUE_ENUM, path + "/kind", "unsupported confirmation kind")
        ids.parse_timestamp(obj["confirmedAt"], path + "/confirmedAt")
        return cls(
            kind=obj["kind"],
            confirmed=require_bool(obj["confirmed"], path + "/confirmed"),
            external=require_bool(obj["external"], path + "/external"),
            confirmed_at=obj["confirmedAt"],
            basis_id=ids.require_id(obj["basisId"], path + "/basisId"),
        )

    def to_dict(self):
        return {
            "kind": self.kind,
            "confirmed": self.confirmed,
            "external": self.external,
            "confirmedAt": self.confirmed_at,
            "basisId": self.basis_id,
        }


@dataclass(frozen=True)
class Balance:
    account_code: str
    side: str
    amount_text: str

    @classmethod
    def from_mapping(cls, obj, path):
        require_object(obj, path)
        check_fields(obj, ("accountCode", "side", "amount"), path)
        parse_amount_text(obj["amount"], path + "/amount")
        return cls(
            account_code=ids.require_id(obj["accountCode"], path + "/accountCode"),
            side=require_enum(obj["side"], SIDES, path + "/side"),
            amount_text=obj["amount"],
        )

    def to_dict(self):
        return {
            "accountCode": self.account_code,
            "side": self.side,
            "amount": self.amount_text,
        }


@dataclass(frozen=True)
class ExportEvidence:
    """The actual export/batch that produced the trial balance.

    It is independent source evidence only. It is hashed into the source (and
    therefore the input fingerprint) but never participates in the business
    identity, so re-exporting the same period cannot create a second closing
    business key.
    """

    source_system: str
    source_id: str
    exported_at: str

    @classmethod
    def from_mapping(cls, obj, path):
        require_object(obj, path)
        check_fields(obj, ("sourceSystem", "sourceId", "exportedAt"), path)
        ids.parse_timestamp(obj["exportedAt"], path + "/exportedAt")
        return cls(
            source_system=ids.require_id(
                obj["sourceSystem"], path + "/sourceSystem"
            ),
            source_id=ids.require_id(obj["sourceId"], path + "/sourceId"),
            exported_at=obj["exportedAt"],
        )

    def to_dict(self):
        return {
            "sourceSystem": self.source_system,
            "sourceId": self.source_id,
            "exportedAt": self.exported_at,
        }


_SOURCE_FIELDS = (
    "schemaVersion",
    "materialKind",
    "origin",
    "companyId",
    "ledgerId",
    "periodId",
    "sourceSystem",
    "sourceId",
    "export",
    "chartId",
    "chartRevision",
    "trialBalanceSha256",
    "confirmation",
    "classificationRef",
    "balances",
)


@dataclass(frozen=True)
class ProfitCloseSource:
    """A confirmed, externally supplied adjusted trial balance.

    This is the module's real versioned ``source`` object. Its full
    ``to_dict()`` participates in the EFS-01 evidence digest; it is read-only.
    """

    company_id: str
    ledger_id: str
    period_id: str
    source_system: str
    source_id: str
    chart_id: str
    chart_revision: int
    material_kind: str
    origin: str
    export: ExportEvidence
    trial_balance_sha256: str
    confirmation: Confirmation
    classification_ref: Ref
    balances: tuple

    @classmethod
    def from_mapping(cls, obj, path="/source"):
        require_object(obj, path)
        check_fields(obj, _SOURCE_FIELDS, path)
        if obj["schemaVersion"] != SOURCE_VERSION:
            fail(
                E.E_VERSION_UNSUPPORTED,
                path + "/schemaVersion",
                "unsupported source schemaVersion",
            )
        period_id = ids.require_id(obj["periodId"], path + "/periodId")
        source_system = ids.require_id(
            obj["sourceSystem"], path + "/sourceSystem"
        )
        source_id = ids.require_id(obj["sourceId"], path + "/sourceId")
        if source_system != MODULE:
            fail(
                ISSUE_SOURCE_IDENTITY,
                path + "/sourceSystem",
                "the business source namespace must be the fixed profit-close namespace",
            )
        expected_source_id = canonical_source_id(period_id)
        if source_id != expected_source_id:
            fail(
                ISSUE_SOURCE_IDENTITY,
                path + "/sourceId",
                "the business source id must be the fixed period-stable id",
            )
        export = ExportEvidence.from_mapping(obj["export"], path + "/export")
        balances = []
        seen = set()
        previous = None
        for index, raw in enumerate(require_array(obj["balances"], path + "/balances")):
            item_path = "%s/balances/%d" % (path, index)
            balance = Balance.from_mapping(raw, item_path)
            if balance.account_code in seen:
                fail(
                    E.E_STRUCT_DUPLICATE,
                    item_path + "/accountCode",
                    "duplicate trial-balance account",
                )
            if previous is not None and balance.account_code < previous:
                fail(
                    E.E_STRUCT_ORDER,
                    item_path + "/accountCode",
                    "balances must be sorted by accountCode ascending",
                )
            seen.add(balance.account_code)
            previous = balance.account_code
            balances.append(balance)
        return cls(
            company_id=ids.require_id(obj["companyId"], path + "/companyId"),
            ledger_id=ids.require_id(obj["ledgerId"], path + "/ledgerId"),
            period_id=period_id,
            source_system=source_system,
            source_id=source_id,
            export=export,
            chart_id=ids.require_id(obj["chartId"], path + "/chartId"),
            chart_revision=require_int(
                obj["chartRevision"], path + "/chartRevision", minimum=1
            ),
            material_kind=require_text(
                obj["materialKind"], path + "/materialKind"
            ),
            origin=require_text(obj["origin"], path + "/origin"),
            trial_balance_sha256=ids.require_hash(
                obj["trialBalanceSha256"], path + "/trialBalanceSha256"
            ),
            confirmation=Confirmation.from_mapping(
                obj["confirmation"], path + "/confirmation"
            ),
            classification_ref=_parse_ref(
                obj["classificationRef"], path + "/classificationRef"
            ),
            balances=tuple(balances),
        )

    def trial_balance_digest(self):
        """Digest over exactly the supplied balances, independent of results."""
        return sha256_hex([balance.to_dict() for balance in self.balances])

    def to_dict(self):
        return {
            "schemaVersion": SOURCE_VERSION,
            "materialKind": self.material_kind,
            "origin": self.origin,
            "companyId": self.company_id,
            "ledgerId": self.ledger_id,
            "periodId": self.period_id,
            "sourceSystem": self.source_system,
            "sourceId": self.source_id,
            "export": self.export.to_dict(),
            "chartId": self.chart_id,
            "chartRevision": self.chart_revision,
            "trialBalanceSha256": self.trial_balance_sha256,
            "confirmation": self.confirmation.to_dict(),
            "classificationRef": {
                "id": self.classification_ref.id,
                "sha256": self.classification_ref.sha256,
            },
            "balances": [balance.to_dict() for balance in self.balances],
        }


@dataclass(frozen=True)
class AccountClass:
    code: str
    classification: str
    normal_direction: str
    abnormal_direction: str

    @classmethod
    def from_mapping(cls, obj, path):
        require_object(obj, path)
        check_fields(
            obj,
            ("code", "classification"),
            path,
            allowed=(
                "code",
                "classification",
                "normalDirection",
                "abnormalDirection",
            ),
        )
        normal = None
        if "normalDirection" in obj:
            normal = require_enum(obj["normalDirection"], SIDES, path + "/normalDirection")
        abnormal = None
        if "abnormalDirection" in obj:
            abnormal = require_enum(
                obj["abnormalDirection"], ABNORMAL_MODES, path + "/abnormalDirection"
            )
        return cls(
            code=ids.require_id(obj["code"], path + "/code"),
            classification=require_enum(
                obj["classification"], CLASSIFICATIONS, path + "/classification"
            ),
            normal_direction=normal,
            abnormal_direction=abnormal,
        )

    def to_dict(self):
        data = {"code": self.code, "classification": self.classification}
        if self.normal_direction is not None:
            data["normalDirection"] = self.normal_direction
        if self.abnormal_direction is not None:
            data["abnormalDirection"] = self.abnormal_direction
        return data


_CLASSIFICATION_FIELDS = (
    "schemaVersion",
    "classificationId",
    "companyId",
    "ledgerId",
    "chartId",
    "chartRevision",
    "periodId",
    "profitAccountCode",
    "accounts",
)


@dataclass(frozen=True)
class ProfitCloseClassification:
    """The module's versioned, per-chart account classification resource."""

    classification_id: str
    company_id: str
    ledger_id: str
    chart_id: str
    chart_revision: int
    period_id: str
    profit_account_code: str
    accounts: tuple

    @classmethod
    def from_mapping(cls, obj, path="/classification"):
        require_object(obj, path)
        check_fields(obj, _CLASSIFICATION_FIELDS, path)
        if obj["schemaVersion"] != CLASSIFICATION_VERSION:
            fail(
                E.E_VERSION_UNSUPPORTED,
                path + "/schemaVersion",
                "unsupported classification schemaVersion",
            )
        accounts = []
        seen = set()
        previous = None
        for index, raw in enumerate(require_array(obj["accounts"], path + "/accounts")):
            item_path = "%s/accounts/%d" % (path, index)
            account = AccountClass.from_mapping(raw, item_path)
            if account.code in seen:
                fail(
                    E.E_STRUCT_DUPLICATE,
                    item_path + "/code",
                    "duplicate classified account",
                )
            if previous is not None and account.code < previous:
                fail(
                    E.E_STRUCT_ORDER,
                    item_path + "/code",
                    "classified accounts must be sorted by code ascending",
                )
            seen.add(account.code)
            previous = account.code
            accounts.append(account)
        return cls(
            classification_id=ids.require_id(
                obj["classificationId"], path + "/classificationId"
            ),
            company_id=ids.require_id(obj["companyId"], path + "/companyId"),
            ledger_id=ids.require_id(obj["ledgerId"], path + "/ledgerId"),
            chart_id=ids.require_id(obj["chartId"], path + "/chartId"),
            chart_revision=require_int(
                obj["chartRevision"], path + "/chartRevision", minimum=1
            ),
            period_id=ids.require_id(obj["periodId"], path + "/periodId"),
            profit_account_code=ids.require_id(
                obj["profitAccountCode"], path + "/profitAccountCode"
            ),
            accounts=tuple(accounts),
        )

    def to_dict(self):
        return {
            "schemaVersion": CLASSIFICATION_VERSION,
            "classificationId": self.classification_id,
            "companyId": self.company_id,
            "ledgerId": self.ledger_id,
            "chartId": self.chart_id,
            "chartRevision": self.chart_revision,
            "periodId": self.period_id,
            "profitAccountCode": self.profit_account_code,
            "accounts": [account.to_dict() for account in self.accounts],
        }


# ---------------------------------------------------------------------------
# History parsing uses this module's source object
# ---------------------------------------------------------------------------


def parse_profit_close_history(obj, path="/history"):
    """Parse explicit history, reading ``materials.source`` with this module."""

    if type(obj) is not list:
        fail(E.E_STRUCT_TYPE, path, "history must be an explicit array")
    items = []
    for index, raw in enumerate(obj):
        item_path = "%s/%d" % (path, index)
        require_object(raw, item_path)
        check_fields(raw, ("result", "materials"), item_path)
        materials_raw = require_object(raw["materials"], item_path + "/materials")
        required = (
            "chart",
            "company",
            "period",
            "policy",
            "review",
            "source",
            "reviewEvidence",
        )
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
            "review": _mer.parse_review(
                materials_raw["review"], item_path + "/materials/review"
            ),
            "source": ProfitCloseSource.from_mapping(
                materials_raw["source"], item_path + "/materials/source"
            ),
            "reviewEvidence": _mer.parse_review_evidence(
                materials_raw["reviewEvidence"],
                item_path + "/materials/reviewEvidence",
            ),
        }
        for role in ("opening", "previous"):
            if role in materials_raw:
                _mer._parse_snapshot_identity(
                    materials_raw[role], item_path + "/materials/" + role
                )
                materials[role] = materials_raw[role]
        result = _mer.parse_month_end_result(
            raw["result"], item_path + "/result"
        )
        items.append(
            _mer.HistoryItem(
                raw=raw,
                result=result,
                materials=materials,
                review=materials["review"],
                review_evidence=materials["reviewEvidence"],
            )
        )
    return tuple(items)


# ---------------------------------------------------------------------------
# Balance-change verification
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class VerificationLine:
    account_code: str
    classification: str
    normal_direction: str
    balance_side: str
    balance_amount: str
    abnormal: bool
    abnormal_direction: str
    closing_entry_side: str
    profit_entry_side: str
    closing_amount: str
    resulting_balance: str

    def to_dict(self):
        data = {
            "accountCode": self.account_code,
            "classification": self.classification,
            "normalDirection": self.normal_direction,
            "balanceSide": self.balance_side,
            "balanceAmount": self.balance_amount,
            "abnormal": self.abnormal,
            "closingEntrySide": self.closing_entry_side,
            "profitEntrySide": self.profit_entry_side,
            "closingAmount": self.closing_amount,
            "resultingBalance": self.resulting_balance,
        }
        if self.abnormal_direction is not None:
            data["abnormalDirection"] = self.abnormal_direction
        return data


@dataclass(frozen=True)
class BalanceVerification:
    module_version: str
    business_id: str
    source_system: str
    source_id: str
    trial_balance_sha256: str
    chart_id: str
    chart_revision: int
    period_id: str
    currency: str
    scale: int
    profit_account_code: str
    total_debit: str
    total_credit: str
    balanced: bool
    trial_balance_debit: str
    trial_balance_credit: str
    trial_balance_balanced: bool
    profit_debit: str
    profit_credit: str
    profit_net_change: str
    lines: tuple

    def to_dict(self):
        return {
            "schemaVersion": VERIFICATION_VERSION,
            "module": MODULE,
            "moduleVersion": self.module_version,
            "businessId": self.business_id,
            "source": {
                "sourceSystem": self.source_system,
                "sourceId": self.source_id,
                "trialBalanceSha256": self.trial_balance_sha256,
            },
            "chart": {
                "chartId": self.chart_id,
                "revision": self.chart_revision,
                "periodId": self.period_id,
            },
            "currency": self.currency,
            "scale": self.scale,
            "profitAccountCode": self.profit_account_code,
            "totalDebit": self.total_debit,
            "totalCredit": self.total_credit,
            "balanced": self.balanced,
            "trialBalanceDebit": self.trial_balance_debit,
            "trialBalanceCredit": self.trial_balance_credit,
            "trialBalanceBalanced": self.trial_balance_balanced,
            "profitDebit": self.profit_debit,
            "profitCredit": self.profit_credit,
            "profitNetChange": self.profit_net_change,
            "lines": [line.to_dict() for line in self.lines],
        }


@dataclass(frozen=True)
class ProfitCloseOutcome:
    result: object
    verification: object = None

    def to_dict(self):
        data = {"monthEndResult": self.result.to_dict()}
        if self.verification is not None:
            data["balanceVerification"] = self.verification.to_dict()
        return data


# ---------------------------------------------------------------------------
# Closing computation
# ---------------------------------------------------------------------------


def business_of(binding, period, source):
    return business_id(
        binding.company_id,
        binding.ledger_id,
        period.period_id,
        MODULE,
        source.source_system,
        source.source_id,
    )


def input_fingerprint(binding, company, policy, chart, period, source,
                      module_version=MODULE_VERSION):
    """The EFS-01 input fingerprint for an attempt (review excluded)."""
    materials = {
        "chart": chart.to_dict(),
        "company": company.to_dict(),
        "period": period.to_dict(),
        "policy": policy.to_dict(),
        "source": source.to_dict(),
    }
    evidence = build_evidence(materials)
    return input_sha256(
        business_of(binding, period, source),
        company.currency,
        module_version,
        evidence,
    )


def _find_account(chart, code):
    for account in chart.accounts:
        if account.code == code:
            return account
    return None


def _require_external_confirmation(source, review):
    if source.material_kind != SOURCE_MATERIAL_KIND:
        fail(
            ISSUE_SOURCE_KIND,
            "/source/materialKind",
            "the source is not a confirmed adjusted trial balance",
        )
    if source.origin != SOURCE_ORIGIN_EXTERNAL:
        fail(
            ISSUE_SOURCE_NOT_EXTERNAL,
            "/source/origin",
            "the trial balance is not declared as external material",
        )
    if not source.confirmation.confirmed:
        fail(
            ISSUE_UNCONFIRMED,
            "/source/confirmation/confirmed",
            "the trial balance is not explicitly confirmed",
        )
    if not source.confirmation.external:
        fail(
            ISSUE_SOURCE_NOT_EXTERNAL,
            "/source/confirmation/external",
            "the confirmation is not declared external",
        )
    if ids.parse_timestamp(
        source.confirmation.confirmed_at, "/source/confirmation/confirmedAt"
    ) > ids.parse_timestamp(review.as_of, "/review/asOf"):
        fail(
            ISSUE_CONFIRMATION_TIME,
            "/source/confirmation/confirmedAt",
            "the confirmation is later than the review asOf",
        )
    if source.trial_balance_digest() != source.trial_balance_sha256:
        fail(
            ISSUE_TRIAL_BALANCE_DIGEST,
            "/source/trialBalanceSha256",
            "the trial balance digest does not match the supplied balances",
        )


def _require_classification_binding(source, classification, chart, period):
    if classification.classification_id != source.classification_ref.id:
        fail(
            ISSUE_CLASSIFICATION_MISMATCH,
            "/source/classificationRef/id",
            "the classification reference names another resource",
        )
    if sha256_hex(classification.to_dict()) != source.classification_ref.sha256:
        fail(
            ISSUE_CLASSIFICATION_MISMATCH,
            "/source/classificationRef/sha256",
            "the classification resource does not match the referenced digest",
        )
    pairs = (
        ("companyId", classification.company_id, chart.company_id),
        ("ledgerId", classification.ledger_id, chart.ledger_id),
        ("chartId", classification.chart_id, chart.chart_id),
        ("chartRevision", classification.chart_revision, chart.revision),
        ("periodId", classification.period_id, period.period_id),
    )
    for field, actual, expected in pairs:
        if actual != expected:
            fail(
                ISSUE_CHART_VERSION_MISMATCH,
                "/classification/" + field,
                "the classification does not belong to the current chart version",
            )
    if source.chart_id != chart.chart_id or source.chart_revision != chart.revision:
        fail(
            ISSUE_CHART_VERSION_MISMATCH,
            "/source/chartRevision",
            "the trial balance does not belong to the current chart version",
        )


def _require_balanced_trial_balance(source):
    """Check the supplied adjusted trial balance balances exactly.

    This is the *input* balance, not the closing-candidate balance. The trial
    balance is an external confirmed material; the generated candidates are
    balanced separately, per voucher. The two checks are intentionally
    distinct and must not be conflated.
    """
    debits = []
    credits = []
    for index, balance in enumerate(source.balances):
        value = parse_amount_text(
            balance.amount_text, "/source/balances/%d/amount" % index
        )
        if balance.side == "debit":
            debits.append(value)
        else:
            credits.append(value)
    debit_total = sum_decimals(debits, "/source/balances")
    credit_total = sum_decimals(credits, "/source/balances")
    if debit_total != credit_total:
        fail(
            ISSUE_TRIAL_BALANCE_UNBALANCED,
            "/source/balances",
            "the supplied adjusted trial balance does not balance exactly",
        )
    return debit_total, credit_total


def compute_closing(
    binding,
    company,
    policy,
    chart,
    period,
    source,
    classification,
    business,
    execution_id,
    module_version,
    voucher_date,
):
    """The single closing computation core shared by both entry points.

    It is intentionally free of the EFS-06 governance materials (external
    confirmation, classification reference digests, review and history): the
    legacy audit path validates those first and then calls this function, while
    the batch path validates its own simplified inputs and calls the exact same
    computation. There is no second, divergent closing algorithm.
    """
    trial_balance_debit, trial_balance_credit = _require_balanced_trial_balance(
        source
    )

    mapping = {}
    for index, item in enumerate(classification.accounts):
        mapping[item.code] = (index, item)
        if _find_account(chart, item.code) is None:
            fail(
                ISSUE_CLASSIFICATION_UNKNOWN_ACCOUNT,
                "/classification/accounts/%d/code" % index,
                "classification names an account outside the current chart version",
            )

    profit_code = classification.profit_account_code
    profit_account = _find_account(chart, profit_code)
    if profit_account is None:
        fail(
            ISSUE_PROFIT_ACCOUNT_INVALID,
            "/classification/profitAccountCode",
            "the profit account is not present in the current chart version",
        )
    if not profit_account.enabled:
        fail(
            ISSUE_PROFIT_ACCOUNT_INVALID,
            "/classification/profitAccountCode",
            "the profit account is disabled in the current chart version",
        )
    if not profit_account.postable:
        fail(
            ISSUE_PROFIT_ACCOUNT_INVALID,
            "/classification/profitAccountCode",
            "the profit account is not directly postable in the current chart version",
        )
    profit_entry = mapping.get(profit_code)
    if profit_entry is not None and profit_entry[1].classification != "balanceSheet":
        fail(
            ISSUE_MAPPING_CONFLICT,
            "/classification/profitAccountCode",
            "the profit account is also classified as a profit-and-loss account",
        )

    details = []
    candidates = []
    lines = []
    # Accumulate exact Decimal values in lists and sum them with the shared
    # ``sum_decimals`` helper. Sequential ``+=`` under the process-wide
    # Decimal context (precision 28) loses the last digits of wide-scale
    # amounts even though every voucher and detail line is exact.
    total_debit_values = []
    total_credit_values = []
    profit_debit_values = []
    profit_credit_values = []
    zero_balance_text = _format_signed(decimal.Decimal(0), policy.scale)

    for index, balance in enumerate(source.balances):
        item_path = "/source/balances/%d" % index
        mapping_entry = mapping.get(balance.account_code)
        if mapping_entry is None:
            fail(
                ISSUE_CLASSIFICATION_MISSING,
                item_path + "/accountCode",
                "a trial-balance account has no explicit classification",
            )
        class_index, item = mapping_entry
        if item.classification == "balanceSheet":
            continue

        account = _find_account(chart, balance.account_code)
        if account is None:
            fail(
                ISSUE_ACCOUNT_UNKNOWN,
                item_path + "/accountCode",
                "a classified account is not present in the current chart version",
            )
        if not account.enabled:
            fail(
                ISSUE_ACCOUNT_DISABLED,
                item_path + "/accountCode",
                "a classified account is disabled in the current chart version",
            )
        if not account.postable:
            fail(
                ISSUE_ACCOUNT_NOT_POSTABLE,
                item_path + "/accountCode",
                "a classified account is not directly postable in the current chart version",
            )

        expected_normal = "credit" if item.classification == "revenue" else "debit"
        if item.normal_direction != expected_normal:
            fail(
                ISSUE_MAPPING_CONFLICT,
                "/classification/accounts/%d/normalDirection" % class_index,
                "the classification normal direction conflicts with its class",
            )

        raw_value = parse_amount_text(balance.amount_text, item_path + "/amount")
        quantized = quantize_amount(
            raw_value, policy.scale, policy.rounding, item_path + "/amount"
        )
        if quantized != raw_value:
            fail(
                ISSUE_ROUNDING_REQUIRED,
                item_path + "/amount",
                "the confirmed balance is not exact at the policy scale",
            )
        if quantized == 0:
            continue
        amount_text = format_amount(quantized, policy.scale)
        if rounding_delta(quantized, raw_value) != "0":
            fail(
                ISSUE_ROUNDING_REQUIRED,
                item_path + "/amount",
                "the confirmed balance is not exact at the policy scale",
            )

        abnormal = balance.side != expected_normal
        if abnormal:
            mode = item.abnormal_direction
            if mode is None:
                fail(
                    ISSUE_ABNORMAL_UNDEFINED,
                    "/classification/accounts/%d/abnormalDirection" % class_index,
                    "an abnormal balance direction has no explicit handling",
                )
            if mode == "block":
                fail(
                    ISSUE_ABNORMAL_BLOCKED,
                    item_path,
                    "an abnormal balance direction is explicitly blocked",
                )

        closing_side = _opposite(balance.side)
        profit_side = balance.side
        entries = (
            Entry(balance.account_code, closing_side, amount_text),
            Entry(profit_code, profit_side, amount_text),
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
            balance.account_code,
            "损益结转 " + balance.account_code,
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
        candidates.append(voucher)
        details.append(
            _mer.Detail(
                "d-" + balance.account_code,
                balance.amount_text,
                amount_text,
                "0",
                balance.account_code,
            )
        )
        lines.append(
            VerificationLine(
                account_code=balance.account_code,
                classification=item.classification,
                normal_direction=item.normal_direction,
                balance_side=balance.side,
                balance_amount=amount_text,
                abnormal=abnormal,
                abnormal_direction=item.abnormal_direction,
                closing_entry_side=closing_side,
                profit_entry_side=profit_side,
                closing_amount=amount_text,
                resulting_balance=zero_balance_text,
            )
        )
        if closing_side == "debit":
            total_debit_values.append(quantized)
        else:
            total_credit_values.append(quantized)
        if profit_side == "debit":
            total_debit_values.append(quantized)
            profit_debit_values.append(quantized)
        else:
            total_credit_values.append(quantized)
            profit_credit_values.append(quantized)

    total_debit = sum_decimals(total_debit_values, "/source/balances")
    total_credit = sum_decimals(total_credit_values, "/source/balances")
    profit_debit = sum_decimals(profit_debit_values, "/source/balances")
    profit_credit = sum_decimals(profit_credit_values, "/source/balances")
    # ``-profit_debit`` would apply the process-wide Decimal context and round
    # wide-scale values; ``copy_negate`` is exact and context-free.
    profit_net_change = sum_decimals(
        [profit_credit, profit_debit.copy_negate()], "/source/balances"
    )

    verification = BalanceVerification(
        module_version=module_version,
        business_id=business,
        source_system=source.source_system,
        source_id=source.source_id,
        trial_balance_sha256=source.trial_balance_sha256,
        chart_id=chart.chart_id,
        chart_revision=chart.revision,
        period_id=period.period_id,
        currency=company.currency,
        scale=policy.scale,
        profit_account_code=profit_code,
        total_debit=_format_signed(total_debit, policy.scale),
        total_credit=_format_signed(total_credit, policy.scale),
        balanced=total_debit == total_credit,
        trial_balance_debit=_format_signed(trial_balance_debit, policy.scale),
        trial_balance_credit=_format_signed(trial_balance_credit, policy.scale),
        trial_balance_balanced=trial_balance_debit == trial_balance_credit,
        profit_debit=_format_signed(profit_debit, policy.scale),
        profit_credit=_format_signed(profit_credit, policy.scale),
        profit_net_change=_format_signed(profit_net_change, policy.scale),
        lines=tuple(lines),
    )
    return tuple(details), tuple(candidates), verification


def _compute_close(
    binding,
    company,
    policy,
    chart,
    period,
    source,
    classification,
    review,
    business,
    execution_id,
    module_version,
    voucher_date,
):
    """Legacy EFS-06 path: governance checks, then the shared core."""
    _require_external_confirmation(source, review)
    _require_classification_binding(source, classification, chart, period)
    return compute_closing(
        binding,
        company,
        policy,
        chart,
        period,
        source,
        classification,
        business,
        execution_id,
        module_version,
        voucher_date,
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def evaluate(
    binding,
    company,
    policy,
    chart,
    period,
    source,
    classification,
    review,
    review_evidence,
    history_raw,
    execution_id,
    started_at,
    module_version=MODULE_VERSION,
    voucher_date=None,
):
    """Evaluate one explicit profit-close attempt.

    Entry failures (missing raw material, context mismatch, unparseable
    history) raise ``EfsError`` before any result exists. Once identity and
    evidence can be established, a business validation failure is reported as a
    ``blocked`` :class:`ProfitCloseOutcome` with no candidate.
    """

    require_uuid4(execution_id, "/executionId")
    ids.parse_timestamp(started_at, "/startedAt")
    if review is None:
        fail(E.E_INPUT_REQUIRED, "/review", "review must be supplied explicitly")
    if review_evidence is None:
        fail(
            E.E_INPUT_REQUIRED,
            "/reviewEvidence",
            "review evidence must be supplied explicitly",
        )
    if history_raw is None:
        fail(E.E_INPUT_REQUIRED, "/history", "history must be supplied explicitly")
    if source is None:
        fail(
            E.E_INPUT_REQUIRED,
            "/source",
            "an explicit confirmed trial balance is required",
        )
    if classification is None:
        fail(
            E.E_INPUT_REQUIRED,
            "/classification",
            "an explicit classification resource is required",
        )

    check_contexts(binding, company, policy, chart, period, source)
    materials = {
        "chart": chart.to_dict(),
        "company": company.to_dict(),
        "period": period.to_dict(),
        "policy": policy.to_dict(),
        "review": review.raw,
        "source": source.to_dict(),
    }
    evidence = build_evidence(materials)
    business = business_of(binding, period, source)
    current_input = input_sha256(
        business, company.currency, module_version, evidence
    )
    if voucher_date is None:
        voucher_date = period.end_date.isoformat()
    ids.parse_date(voucher_date, "/voucher/date")
    history = parse_profit_close_history(history_raw)

    try:
        plan = _mer._analyze(
            binding,
            company,
            policy,
            chart,
            period,
            source,
            review,
            review_evidence,
            history,
            MODULE,
            module_version,
            current_input,
            started_at,
            execution_id,
        )
    except EfsError as error:
        result = _mer._build_result(
            binding,
            company,
            policy,
            chart,
            period,
            source,
            review,
            evidence,
            MODULE,
            module_version,
            execution_id,
            started_at,
            "rejected",
            None,
            "blocked",
            (),
            (),
            (
                _mer.Issue(
                    error.code,
                    "blocking",
                    _mer._issue_path(error.path),
                    error.message,
                ),
            ),
        )
        return ProfitCloseOutcome(result, None)

    if plan.decision in ("conflict", "rejected"):
        code = "CONFLICT" if plan.decision == "conflict" else "REJECTED"
        result = _mer._build_result(
            binding,
            company,
            policy,
            chart,
            period,
            source,
            review,
            evidence,
            MODULE,
            module_version,
            execution_id,
            started_at,
            plan.decision,
            plan.previous,
            "blocked",
            (),
            (),
            (
                _mer.Issue(
                    code,
                    "blocking",
                    "/review",
                    "the attempt cannot produce candidates",
                ),
            ),
        )
        return ProfitCloseOutcome(result, None)

    if plan.decision == "duplicate":
        original = plan.last.result
        if original.execution_record.status == "warning":
            issues = (
                _mer.Issue(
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
        result = _mer._build_result(
            binding,
            company,
            policy,
            chart,
            period,
            source,
            review,
            evidence,
            MODULE,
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
        return ProfitCloseOutcome(result, None)

    details = ()
    candidates = ()
    issues = ()
    verification = None
    status = "success"
    try:
        if period.status != "open":
            fail(
                E.E_PERIOD_CLOSED,
                "/period/status",
                "the accounting period is closed",
            )
        details, candidates, verification = _compute_close(
            binding,
            company,
            policy,
            chart,
            period,
            source,
            classification,
            review,
            business,
            execution_id,
            module_version,
            voucher_date,
        )
    except EfsError as error:
        status = "blocked"
        issues = (
            _mer.Issue(
                error.code,
                "blocking",
                _mer._issue_path(error.path),
                error.message,
            ),
        )
        details = ()
        candidates = ()
        verification = None

    result = _mer._build_result(
        binding,
        company,
        policy,
        chart,
        period,
        source,
        review,
        evidence,
        MODULE,
        module_version,
        execution_id,
        started_at,
        plan.decision,
        plan.previous,
        status,
        details,
        candidates,
        issues,
    )
    return ProfitCloseOutcome(result, verification)


# ---------------------------------------------------------------------------
# Command line (source-tree convenience entry)
# ---------------------------------------------------------------------------

_SCRIPTS = os.path.dirname(os.path.abspath(__file__))
_SKILL_ROOT = os.path.dirname(_SCRIPTS)

_SOURCE_FILE = "profit-close-source.json"
_CLASSIFICATION_FILE = "profit-close-classification.json"

_REQUIRED_DIR_FILES = (
    "workspace-binding.json",
    "company.json",
    "accounting-policy.json",
    "chart-of-accounts.json",
    "accounting-period.json",
    _SOURCE_FILE,
    _CLASSIFICATION_FILE,
    "review.json",
    "review-evidence.json",
    "history.json",
)


def _read(directory, name):
    path = os.path.join(directory, name)
    if not os.path.isfile(path):
        fail(E.E_FILE_MISSING, "/" + name, "required material file is missing")
    return load_path(path)


def _load_directory(directory):
    if not os.path.isdir(directory):
        fail(E.E_FILE_MISSING, "/", "material directory is missing")
    return {
        "binding": _read(directory, "workspace-binding.json"),
        "company": _read(directory, "company.json"),
        "policy": _read(directory, "accounting-policy.json"),
        "chart": _read(directory, "chart-of-accounts.json"),
        "period": _read(directory, "accounting-period.json"),
        "source": _read(directory, _SOURCE_FILE),
        "classification": _read(directory, _CLASSIFICATION_FILE),
        "review": _read(directory, "review.json"),
        "reviewEvidence": _read(directory, "review-evidence.json"),
        "history": _read(directory, "history.json"),
    }


_BUNDLE_FIELDS = (
    "binding",
    "company",
    "policy",
    "chart",
    "period",
    "source",
    "classification",
    "review",
    "reviewEvidence",
    "history",
)


def _load_bundle(path):
    if not os.path.isfile(path):
        fail(E.E_FILE_MISSING, "/", "material bundle is missing")
    raw = load_path(path)
    require_object(raw, "/bundle")
    check_fields(raw, _BUNDLE_FIELDS, "/bundle")
    return raw


def _parse_materials(raw):
    return {
        "binding": WorkspaceBinding.from_mapping(raw["binding"]),
        "company": Company.from_mapping(raw["company"]),
        "policy": AccountingPolicy.from_mapping(raw["policy"]),
        "chart": ChartOfAccounts.from_mapping(raw["chart"]),
        "period": AccountingPeriod.from_mapping(raw["period"]),
        "source": ProfitCloseSource.from_mapping(raw["source"]),
        "classification": ProfitCloseClassification.from_mapping(
            raw["classification"]
        ),
        "review": _mer.parse_review(raw["review"], "/review"),
        "reviewEvidence": _mer.parse_review_evidence(
            raw["reviewEvidence"], "/reviewEvidence"
        ),
        "history": raw["history"],
    }


def _run(raw, execution_id, started_at):
    materials = _parse_materials(raw)
    if execution_id is None:
        execution_id = str(uuid.uuid4())
    if started_at is None:
        started_at = materials["review"].as_of
    return evaluate(
        materials["binding"],
        materials["company"],
        materials["policy"],
        materials["chart"],
        materials["period"],
        materials["source"],
        materials["classification"],
        materials["review"],
        materials["reviewEvidence"],
        materials["history"],
        execution_id,
        started_at,
    )


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    # The batch product entry (EFS-R08) shares this script but keeps its own
    # module. The legacy flags (--evaluate / --bundle / --example) are
    # untouched; the new subcommands are additive.
    if argv and argv[0] in ("basis", "close"):
        # ``python3 -I`` keeps the script directory off sys.path, so the batch
        # module (which sits beside this entry point) must be reachable here.
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        import profit_close_batch

        return profit_close_batch.main(argv)
    parser = argparse.ArgumentParser(
        prog="profit_close.py",
        description=(
            "Produce candidate profit-close vouchers and a balance-change "
            "verification from one explicit confirmed adjusted trial balance."
        ),
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--evaluate", metavar="DIR", help="explicit material directory")
    source.add_argument("--bundle", metavar="FILE", help="single explicit material bundle")
    source.add_argument(
        "--example",
        action="store_true",
        help="use the fictional reference bundle shipped with this module",
    )
    parser.add_argument("--execution-id", help="explicit canonical UUID v4")
    parser.add_argument("--started-at", help="explicit UTC start timestamp")
    args = parser.parse_args(argv)

    try:
        if args.example:
            path = os.path.join(
                _SKILL_ROOT, "references", "profit_close_example_bundle.json"
            )
            raw = _load_bundle(path)
        elif args.bundle:
            raw = _load_bundle(args.bundle)
        elif args.evaluate:
            raw = _load_directory(args.evaluate)
        else:
            sys.stderr.write(
                "EFS_USAGE: one of --evaluate DIR, --bundle FILE or --example is required\n"
            )
            return 3
        outcome = _run(raw, args.execution_id, args.started_at)
    except EfsError as error:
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

    print(json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2))
    if outcome.result.execution_record.status == "blocked":
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""EFS-02 independent straight-line fixed-asset depreciation module.

The module owns the professional fields, the calculation and its evidence. It
imports the shared layer and the month-end assembly, never the other way round:
``efs_core`` and ``month_end_assembly`` do not import this module.

One call covers a single stable asset and one natural month. Straight-line
depreciation is computed from an explicit, versioned asset ledger, an explicit
depreciation policy (method, start/end month rules and usage-to-account
mapping) and an explicit confirmed prior snapshot. Nothing is defaulted.
"""

import decimal
from dataclasses import dataclass

import month_end_snapshot as snap
from efs_core import ids
from efs_core.amounts import (
    format_amount,
    fraction_digits,
    parse_amount_text,
    quantize_amount,
    rounding_delta,
)
from efs_core.errors import E_VERSION_UNSUPPORTED, EfsError, fail
from efs_core.fields import (
    check_fields,
    require_array,
    require_enum,
    require_int,
    require_object,
    require_text,
)
from efs_core.voucher import Entry, build_candidate_voucher, validate_voucher_against_context
from month_end_result import Detail, Issue

VERSION_LEDGER = "efs/asset-ledger/v1"
VERSION_POLICY = "efs/depreciation-policy/v1"
VERSION_SOURCE = "efs/asset-source/v1"
VERSION_RESULT = "efs/depreciation-result/v1"

MODULE = "fixed-asset-depreciation"
MODULE_VERSION = "1.0.0"
SOURCE_SYSTEM = "asset-ledger"

METHODS = ("STRAIGHT_LINE",)
START_RULES = ("MONTH_AFTER_IN_SERVICE", "IN_SERVICE_MONTH")
END_RULES = ("DISPOSAL_MONTH", "MONTH_BEFORE_DISPOSAL")

E_ASSET_POLICY_MISSING = "EFS_ASSET_POLICY_MISSING"
E_ASSET_MAPPING_MISSING = "EFS_ASSET_MAPPING_MISSING"
E_ASSET_TERM_INVALID = "EFS_ASSET_TERM_INVALID"
E_ASSET_PRIOR_MISMATCH = "EFS_ASSET_PRIOR_MISMATCH"
E_ASSET_SCHEDULE_MISMATCH = "EFS_ASSET_SCHEDULE_MISMATCH"
E_ASSET_STATE_INVALID = "EFS_ASSET_STATE_INVALID"
E_ASSET_PRIOR_SCHEDULE_DIFF = "EFS_ASSET_PRIOR_SCHEDULE_DIFF"
E_ASSET_TAIL_TOPUP_REVIEW = "EFS_ASSET_TAIL_TOPUP_REVIEW"


def _divide(value, count):
    precision = max(len(value.as_tuple().digits), 32) + 24
    context = decimal.Context(prec=precision, rounding=decimal.ROUND_HALF_UP)
    context.traps[decimal.InvalidOperation] = True
    context.traps[decimal.DivisionByZero] = True
    with decimal.localcontext(context):
        return value / decimal.Decimal(count)


def _multiply(value, count):
    precision = max(len(value.as_tuple().digits), 32) + 24
    context = decimal.Context(prec=precision, rounding=decimal.ROUND_HALF_UP)
    with decimal.localcontext(context):
        return value * decimal.Decimal(count)


def _plain(value):
    return format(value, "f")


def _month_of(value):
    return ids.period_of_date(value)


@dataclass(frozen=True)
class AssetLedger:
    company_id: str
    ledger_id: str
    currency: str
    module: str
    asset_id: str
    revision: int
    asset_name: str
    usage: str
    depreciation_policy_id: str
    depreciation_policy_revision: int
    original_cost: decimal.Decimal
    residual_value: decimal.Decimal
    useful_life_months: int
    in_service_date: object
    disposal_date: object

    @classmethod
    def from_mapping(cls, obj, path="/assetLedger"):
        require_object(obj, path)
        required = (
            "schemaVersion",
            "companyId",
            "ledgerId",
            "currency",
            "module",
            "assetId",
            "revision",
            "assetName",
            "usage",
            "depreciationPolicyId",
            "depreciationPolicyRevision",
            "originalCost",
            "residualValue",
            "usefulLifeMonths",
            "inServiceDate",
        )
        allowed = required + ("disposalDate",)
        check_fields(obj, required, path, allowed=allowed)
        if obj["schemaVersion"] != VERSION_LEDGER:
            fail(E_VERSION_UNSUPPORTED, path + "/schemaVersion", "unsupported ledger version")
        disposal = None
        if "disposalDate" in obj:
            disposal = ids.parse_date(obj["disposalDate"], path + "/disposalDate")
        in_service = ids.parse_date(obj["inServiceDate"], path + "/inServiceDate")
        return cls(
            company_id=ids.require_id(obj["companyId"], path + "/companyId"),
            ledger_id=ids.require_id(obj["ledgerId"], path + "/ledgerId"),
            currency=ids.require_currency(obj["currency"], path + "/currency"),
            module=ids.require_id(obj["module"], path + "/module"),
            asset_id=ids.require_id(obj["assetId"], path + "/assetId"),
            revision=require_int(obj["revision"], path + "/revision", minimum=1),
            asset_name=require_text(obj["assetName"], path + "/assetName"),
            usage=ids.require_id(obj["usage"], path + "/usage"),
            depreciation_policy_id=ids.require_id(
                obj["depreciationPolicyId"], path + "/depreciationPolicyId"
            ),
            depreciation_policy_revision=require_int(
                obj["depreciationPolicyRevision"],
                path + "/depreciationPolicyRevision",
                minimum=1,
            ),
            original_cost=parse_amount_text(obj["originalCost"], path + "/originalCost"),
            residual_value=parse_amount_text(obj["residualValue"], path + "/residualValue"),
            useful_life_months=require_int(
                obj["usefulLifeMonths"], path + "/usefulLifeMonths", minimum=1
            ),
            in_service_date=in_service,
            disposal_date=disposal,
        )


@dataclass(frozen=True)
class DepreciationPolicy:
    company_id: str
    ledger_id: str
    currency: str
    module: str
    policy_id: str
    revision: int
    method: str
    start_rule: str
    end_rule: str
    usage_accounts: tuple

    @classmethod
    def from_mapping(cls, obj, path="/depreciationPolicy"):
        require_object(obj, path)
        check_fields(
            obj,
            (
                "schemaVersion",
                "companyId",
                "ledgerId",
                "currency",
                "module",
                "policyId",
                "revision",
                "depreciationMethod",
                "startRule",
                "endRule",
                "usageAccounts",
            ),
            path,
        )
        if obj["schemaVersion"] != VERSION_POLICY:
            fail(E_VERSION_UNSUPPORTED, path + "/schemaVersion", "unsupported policy version")
        accounts = []
        seen = set()
        previous = None
        for index, raw in enumerate(require_array(obj["usageAccounts"], path + "/usageAccounts")):
            item_path = "%s/usageAccounts/%d" % (path, index)
            check_fields(
                raw,
                ("usage", "expenseAccountCode", "accumulatedDepreciationCode"),
                item_path,
            )
            usage = ids.require_id(raw["usage"], item_path + "/usage")
            if usage in seen:
                fail(E_ASSET_MAPPING_MISSING, item_path + "/usage", "duplicate usage mapping")
            if previous is not None and usage < previous:
                fail(E_ASSET_MAPPING_MISSING, item_path + "/usage", "usage mappings must be sorted")
            seen.add(usage)
            previous = usage
            accounts.append(
                {
                    "usage": usage,
                    "expenseAccountCode": ids.require_id(
                        raw["expenseAccountCode"], item_path + "/expenseAccountCode"
                    ),
                    "accumulatedDepreciationCode": ids.require_id(
                        raw["accumulatedDepreciationCode"],
                        item_path + "/accumulatedDepreciationCode",
                    ),
                }
            )
        if not accounts:
            fail(E_ASSET_MAPPING_MISSING, path + "/usageAccounts", "usage mapping is empty")
        return cls(
            company_id=ids.require_id(obj["companyId"], path + "/companyId"),
            ledger_id=ids.require_id(obj["ledgerId"], path + "/ledgerId"),
            currency=ids.require_currency(obj["currency"], path + "/currency"),
            module=ids.require_id(obj["module"], path + "/module"),
            policy_id=ids.require_id(obj["policyId"], path + "/policyId"),
            revision=require_int(obj["revision"], path + "/revision", minimum=1),
            method=require_enum(obj["depreciationMethod"], METHODS, path + "/depreciationMethod"),
            start_rule=require_enum(obj["startRule"], START_RULES, path + "/startRule"),
            end_rule=require_enum(obj["endRule"], END_RULES, path + "/endRule"),
            usage_accounts=tuple(accounts),
        )

    def mapping_for(self, usage):
        for item in self.usage_accounts:
            if item["usage"] == usage:
                return item
        fail(E_ASSET_MAPPING_MISSING, "/usageAccounts", "no account mapping for the asset usage")


class AssetSource(object):
    """Evidence-facing projection of the full professional source.

    Display-only fields (the asset name) are excluded so that renaming an asset
    does not change the calculation fingerprint. The projection includes the
    depreciation policy and the usage mapping because both affect the numbers.
    """

    def __init__(self, ledger, dep_policy, period_id):
        self.company_id = ledger.company_id
        self.ledger_id = ledger.ledger_id
        self.period_id = period_id
        self.source_system = SOURCE_SYSTEM
        self.source_id = ledger.asset_id
        self.raw = {
            "schemaVersion": VERSION_SOURCE,
            "companyId": ledger.company_id,
            "ledgerId": ledger.ledger_id,
            "currency": ledger.currency,
            "module": ledger.module,
            "sourceSystem": SOURCE_SYSTEM,
            "sourceId": ledger.asset_id,
            "periodId": period_id,
            "asset": {
                "assetId": ledger.asset_id,
                "revision": ledger.revision,
                "usage": ledger.usage,
                "originalCost": _plain(ledger.original_cost),
                "residualValue": _plain(ledger.residual_value),
                "usefulLifeMonths": ledger.useful_life_months,
                "inServiceDate": ledger.in_service_date.isoformat(),
                "depreciationPolicyId": ledger.depreciation_policy_id,
                "depreciationPolicyRevision": ledger.depreciation_policy_revision,
            },
            "depreciationPolicy": {
                "policyId": dep_policy.policy_id,
                "revision": dep_policy.revision,
                "depreciationMethod": dep_policy.method,
                "startRule": dep_policy.start_rule,
                "endRule": dep_policy.end_rule,
                "usageAccounts": [dict(item) for item in dep_policy.usage_accounts],
            },
        }
        if ledger.disposal_date is not None:
            self.raw["asset"]["disposalDate"] = ledger.disposal_date.isoformat()

    def to_dict(self):
        return self.raw


@dataclass(frozen=True)
class DepreciationOutcome:
    status: str
    amount_text: str
    raw_text: str
    delta_text: str
    slot: object
    monthly_text: str
    cumulative_text: str
    months_depreciated: int
    remaining_months: int
    net_book_text: str
    is_final: bool
    schedule: dict
    content: dict
    professional: dict
    diagnostics: tuple = ()


def _schedule(ledger, dep_policy):
    in_service = _month_of(ledger.in_service_date)
    if ledger.disposal_date is not None and ledger.disposal_date < ledger.in_service_date:
        fail(E_ASSET_TERM_INVALID, "/assetLedger/disposalDate", "disposal precedes in-service date")
    disposal = _month_of(ledger.disposal_date) if ledger.disposal_date is not None else None
    return _schedule_of(
        dep_policy.start_rule,
        dep_policy.end_rule,
        in_service,
        disposal,
        ledger.useful_life_months,
    )


def _schedule_of(start_rule, end_rule, in_service_period, disposal_period, useful_life_months):
    """Derive the depreciation months from the policy rules alone.

    Pure month arithmetic shared by the month-end path and the batch path; it
    never reads an asset ledger, so both callers derive exactly one schedule.
    """
    require_enum(start_rule, START_RULES, "/startRule")
    require_enum(end_rule, END_RULES, "/endRule")
    if start_rule == "IN_SERVICE_MONTH":
        start = in_service_period
    else:
        start = snap.next_period(in_service_period)
    last = snap.add_months(start, useful_life_months - 1)
    if disposal_period is not None:
        if snap.month_index(disposal_period) < snap.month_index(in_service_period):
            fail(E_ASSET_TERM_INVALID, "/disposalPeriod", "disposal precedes in-service month")
        if end_rule == "DISPOSAL_MONTH":
            candidate = disposal_period
        else:
            candidate = snap.previous_period(disposal_period)
        if snap.month_index(candidate) < snap.month_index(last):
            last = candidate
    return {
        "inServiceMonth": in_service_period,
        "startMonth": start,
        "lastDepreciationMonth": last,
    }


def _coerce_amount(value, path):
    if isinstance(value, decimal.Decimal):
        if not value.is_finite():
            fail(E_ASSET_TERM_INVALID, path, "amount must be a finite decimal")
        return value
    return parse_amount_text(value, path)


@dataclass(frozen=True)
class AssetDepreciationResult:
    """Output of the stateless single-asset straight-line core."""

    status: str
    depreciable_base: decimal.Decimal
    monthly_depreciation: decimal.Decimal
    period_depreciation: decimal.Decimal
    raw_amount: decimal.Decimal
    rounding_delta: decimal.Decimal
    opening_cumulative: decimal.Decimal
    closing_cumulative: decimal.Decimal
    net_book_value: decimal.Decimal
    opening_months_depreciated: int
    closing_months_depreciated: int
    remaining_months: int
    is_final_month: bool
    tail_top_up: decimal.Decimal
    theoretical_opening_cumulative: decimal.Decimal
    prior_schedule_delta: decimal.Decimal
    diagnostics: tuple
    asset_id: str
    period_id: str
    opening_basis: str
    start_month: str
    last_depreciation_month: str

    def to_dict(self, scale):
        """Project the result into the batch-facing camelCase JSON shape."""
        data = {
            "assetId": self.asset_id,
            "periodId": self.period_id,
            "status": self.status,
            "depreciableBase": format_amount(self.depreciable_base, scale),
            "monthlyDepreciation": format_amount(self.monthly_depreciation, scale),
            "periodDepreciation": format_amount(self.period_depreciation, scale),
            "rawAmount": _plain(self.raw_amount),
            "roundingDelta": rounding_delta(self.period_depreciation, self.raw_amount),
            "openingCumulative": format_amount(self.opening_cumulative, scale),
            "closingCumulative": format_amount(self.closing_cumulative, scale),
            "netBookValue": format_amount(self.net_book_value, scale),
            "openingMonthsDepreciated": self.opening_months_depreciated,
            "closingMonthsDepreciated": self.closing_months_depreciated,
            "remainingMonths": self.remaining_months,
            "isFinalMonth": self.is_final_month,
            "tailTopUp": _plain(self.tail_top_up),
            "theoreticalOpeningCumulative": format_amount(
                self.theoretical_opening_cumulative, scale
            ),
            "priorScheduleDelta": format_amount(self.prior_schedule_delta, scale),
            "openingBasis": self.opening_basis,
            "startMonth": self.start_month,
            "lastDepreciationMonth": self.last_depreciation_month,
            "diagnostics": [dict(item) for item in self.diagnostics],
        }
        return data


def compute_asset_depreciation(
    *,
    period_id,
    scale,
    rounding,
    start_rule,
    end_rule,
    asset_id,
    original_cost,
    residual_value,
    useful_life_months,
    in_service_period,
    opening_months_depreciated,
    opening_cumulative_depreciation,
    method="STRAIGHT_LINE",
    disposal_period=None,
    opening_basis="projected",
):
    """Compute one natural month of a single asset with straight-line depreciation.

    This is the only depreciation calculation core. It is stateless: it takes an
    explicit opening fact (``opening_months_depreciated`` plus
    ``opening_cumulative_depreciation``) instead of a confirmed snapshot, so the
    month-end entry and the batch entry share one algorithm.

    The opening cumulative is a book-confirmed fact and is never changed or
    forced to equal the theoretical schedule amount. When it differs, the gap is
    reported through ``theoretical_opening_cumulative``/``prior_schedule_delta``
    and a non-blocking ``EFS_ASSET_PRIOR_SCHEDULE_DIFF`` warning. Hard accounting
    invariants still raise ``EfsError`` and block.
    """
    require_enum(method, METHODS, "/method")
    require_enum(start_rule, START_RULES, "/startRule")
    require_enum(end_rule, END_RULES, "/endRule")
    months = require_int(useful_life_months, "/usefulLifeMonths", minimum=1)
    cost = _coerce_amount(original_cost, "/originalCost")
    residual = _coerce_amount(residual_value, "/residualValue")
    if cost < 0 or residual < 0:
        fail(E_ASSET_TERM_INVALID, "/originalCost", "cost and residual must not be negative")
    if fraction_digits(_plain(cost)) != scale or fraction_digits(_plain(residual)) != scale:
        fail(E_ASSET_TERM_INVALID, "/originalCost", "cost or residual does not use the policy scale")
    base = cost - residual
    if base <= 0:
        fail(E_ASSET_TERM_INVALID, "/residualValue", "residual leaves no depreciable amount")
    schedule = _schedule_of(
        start_rule,
        end_rule,
        in_service_period,
        disposal_period,
        months,
    )
    done = require_int(
        opening_months_depreciated, "/openingMonthsDepreciated", minimum=0, maximum=months
    )
    opening = _coerce_amount(
        opening_cumulative_depreciation, "/openingCumulativeDepreciation"
    )
    if fraction_digits(_plain(opening)) != scale:
        fail(
            E_ASSET_TERM_INVALID,
            "/openingCumulativeDepreciation",
            "the opening cumulative does not use the policy scale",
        )
    if opening < 0:
        fail(
            E_ASSET_STATE_INVALID,
            "/openingCumulativeDepreciation",
            "the opening cumulative must not be negative",
        )
    if opening > base:
        fail(
            E_ASSET_STATE_INVALID,
            "/openingCumulativeDepreciation",
            "the opening cumulative exceeds the depreciable amount",
        )
    if done == 0 and opening != 0:
        fail(
            E_ASSET_STATE_INVALID,
            "/openingCumulativeDepreciation",
            "a zero-month opening cannot carry a cumulative amount",
        )
    if done == months and opening != base:
        fail(
            E_ASSET_STATE_INVALID,
            "/openingCumulativeDepreciation",
            "the asset reached the end of its life without the full depreciable amount",
        )
    monthly = quantize_amount(_divide(base, months), scale, rounding)
    theoretical = base if done == months else _multiply(monthly, done)
    prior_delta = opening - theoretical
    current_index = snap.month_index(period_id)
    start_index = snap.month_index(schedule["startMonth"])
    last_index = snap.month_index(schedule["lastDepreciationMonth"])
    if current_index < start_index:
        expected_done = 0
        eligible = False
    elif current_index > last_index:
        expected_done = max(0, last_index - start_index + 1)
        eligible = False
    else:
        expected_done = current_index - start_index
        eligible = True
    if done != expected_done:
        fail(
            E_ASSET_SCHEDULE_MISMATCH,
            "/openingMonthsDepreciated",
            "the opening months do not match the derived depreciation schedule",
        )
    diagnostics = []
    if prior_delta != 0:
        diagnostics.append(
            {
                "code": E_ASSET_PRIOR_SCHEDULE_DIFF,
                "severity": "warning",
                "path": "/openingCumulativeDepreciation",
                "message": (
                    "the book opening cumulative differs from the straight-line "
                    "schedule by %s; the book amount is kept" % _plain(prior_delta)
                ),
            }
        )
    if not eligible:
        zero = quantize_amount(decimal.Decimal(0), scale, rounding)
        return AssetDepreciationResult(
            status="no-depreciation",
            depreciable_base=base,
            monthly_depreciation=monthly,
            period_depreciation=zero,
            raw_amount=decimal.Decimal(0),
            rounding_delta=decimal.Decimal(0),
            opening_cumulative=opening,
            closing_cumulative=opening,
            net_book_value=cost - opening,
            opening_months_depreciated=done,
            closing_months_depreciated=done,
            remaining_months=months - done,
            is_final_month=False,
            tail_top_up=decimal.Decimal(0),
            theoretical_opening_cumulative=theoretical,
            prior_schedule_delta=prior_delta,
            diagnostics=tuple(diagnostics),
            asset_id=asset_id,
            period_id=period_id,
            opening_basis=opening_basis,
            start_month=schedule["startMonth"],
            last_depreciation_month=schedule["lastDepreciationMonth"],
        )
    closing_months = done + 1
    is_final = closing_months == months
    if is_final:
        amount = base - opening
        raw = amount
        tail = amount - monthly
    else:
        exact = _divide(base, months)
        amount = monthly
        raw = exact
        tail = decimal.Decimal(0)
    if amount < 0:
        fail(
            E_ASSET_STATE_INVALID,
            "/openingCumulativeDepreciation",
            "the opening cumulative exceeds the depreciable amount",
        )
    closing = opening + amount
    if closing > base:
        fail(
            E_ASSET_TERM_INVALID,
            "/openingCumulativeDepreciation",
            "the computed cumulative exceeds the depreciable amount",
        )
    if not is_final and closing == base:
        fail(
            E_ASSET_TERM_INVALID,
            "/usefulLifeMonths",
            "the schedule finishes before the stated life",
        )
    tolerance = decimal.Decimal(months) * decimal.Decimal(1).scaleb(-scale)
    if is_final and abs(tail) > tolerance:
        diagnostics.append(
            {
                "code": E_ASSET_TAIL_TOPUP_REVIEW,
                "severity": "warning",
                "path": "/tailTopUp",
                "message": (
                    "the final-month top-up %s exceeds the accumulated rounding "
                    "drift; review the opening basis" % _plain(tail)
                ),
            }
        )
    return AssetDepreciationResult(
        status="accrued",
        depreciable_base=base,
        monthly_depreciation=monthly,
        period_depreciation=amount,
        raw_amount=raw,
        rounding_delta=decimal.Decimal(rounding_delta(amount, raw)),
        opening_cumulative=opening,
        closing_cumulative=closing,
        net_book_value=cost - closing,
        opening_months_depreciated=done,
        closing_months_depreciated=closing_months,
        remaining_months=months - closing_months,
        is_final_month=is_final,
        tail_top_up=tail,
        theoretical_opening_cumulative=theoretical,
        prior_schedule_delta=prior_delta,
        diagnostics=tuple(diagnostics),
        asset_id=asset_id,
        period_id=period_id,
        opening_basis=opening_basis,
        start_month=schedule["startMonth"],
        last_depreciation_month=schedule["lastDepreciationMonth"],
    )


def compute_depreciation(company, accounting_policy, chart, period, ledger, dep_policy, prior):
    """Compute one month of straight-line depreciation.

    Returns a :class:`DepreciationOutcome`. Raises ``EfsError`` for a business
    validation failure so the caller can turn it into a blocked result.
    """
    if ledger.company_id != company.company_id or ledger.ledger_id != company.ledger_id:
        fail(E_ASSET_STATE_INVALID, "/assetLedger", "ledger belongs to another company or ledger")
    if ledger.currency != company.currency:
        fail(E_ASSET_STATE_INVALID, "/assetLedger/currency", "ledger currency differs")
    if dep_policy.company_id != company.company_id or dep_policy.ledger_id != company.ledger_id:
        fail(E_ASSET_POLICY_MISSING, "/depreciationPolicy", "policy belongs to another company or ledger")
    if dep_policy.currency != company.currency or dep_policy.module != ledger.module:
        fail(E_ASSET_POLICY_MISSING, "/depreciationPolicy", "policy currency or module differs")
    if (
        dep_policy.policy_id != ledger.depreciation_policy_id
        or dep_policy.revision != ledger.depreciation_policy_revision
    ):
        fail(E_ASSET_POLICY_MISSING, "/assetLedger/depreciationPolicyId", "the referenced policy version is not the supplied one")
    if ledger.module != MODULE:
        fail(E_ASSET_STATE_INVALID, "/assetLedger/module", "ledger module is not fixed-asset depreciation")
    scale = accounting_policy.scale
    if (
        fraction_digits(_plain(ledger.original_cost)) != scale
        or fraction_digits(_plain(ledger.residual_value)) != scale
    ):
        fail(E_ASSET_TERM_INVALID, "/assetLedger/originalCost", "cost or residual does not use the policy scale")
    base = ledger.original_cost - ledger.residual_value
    if base <= 0:
        fail(E_ASSET_TERM_INVALID, "/assetLedger/residualValue", "residual leaves no depreciable amount")
    months = ledger.useful_life_months
    schedule = _schedule(ledger, dep_policy)
    if prior is None:
        fail(E_ASSET_PRIOR_MISMATCH, "/snapshot", "a confirmed prior snapshot is required")
    content = prior.content
    _validate_prior(content, ledger, base, months, schedule, prior)
    current = period.period_id
    current_index = snap.month_index(current)
    start_index = snap.month_index(schedule["startMonth"])
    last_index = snap.month_index(schedule["lastDepreciationMonth"])
    if current_index < start_index:
        expected_done = 0
    elif current_index > last_index:
        # A disposal before the derived start month leaves no eligible
        # depreciation month at all; the lower bound is zero, never negative.
        expected_done = max(0, last_index - start_index + 1)
    else:
        expected_done = current_index - start_index
    if content["monthsDepreciated"] != expected_done:
        fail(
            E_ASSET_SCHEDULE_MISMATCH,
            "/snapshot/content/monthsDepreciated",
            "the prior snapshot does not match the derived depreciation schedule",
        )
    opening_basis = "book_confirmed" if prior.raw["kind"] == snap.KIND_OPENING else "projected"
    core = compute_asset_depreciation(
        period_id=current,
        scale=scale,
        rounding=accounting_policy.rounding,
        method=dep_policy.method,
        start_rule=dep_policy.start_rule,
        end_rule=dep_policy.end_rule,
        asset_id=ledger.asset_id,
        original_cost=ledger.original_cost,
        residual_value=ledger.residual_value,
        useful_life_months=months,
        in_service_period=schedule["inServiceMonth"],
        disposal_period=(
            _month_of(ledger.disposal_date) if ledger.disposal_date is not None else None
        ),
        opening_months_depreciated=expected_done,
        opening_cumulative_depreciation=parse_amount_text(
            content["cumulativeDepreciation"], "/snapshot/content/cumulativeDepreciation"
        ),
        opening_basis=opening_basis,
    )
    core_schedule = {
        "startMonth": core.start_month,
        "lastDepreciationMonth": core.last_depreciation_month,
    }
    outcome_content = _content(
        ledger,
        base,
        months,
        core_schedule,
        core.closing_months_depreciated,
        core.closing_cumulative,
        scale,
    )
    professional = _build_professional(
        company,
        period,
        ledger,
        dep_policy,
        prior,
        content,
        core_schedule,
        core,
        scale,
    )
    return DepreciationOutcome(
        status=core.status,
        amount_text=format_amount(core.period_depreciation, scale),
        raw_text=_plain(core.raw_amount),
        delta_text=rounding_delta(core.period_depreciation, core.raw_amount),
        slot=None if core.status != "accrued" else "dep-" + ledger.usage,
        monthly_text=format_amount(core.monthly_depreciation, scale),
        cumulative_text=format_amount(core.closing_cumulative, scale),
        months_depreciated=core.closing_months_depreciated,
        remaining_months=core.remaining_months,
        net_book_text=format_amount(core.net_book_value, scale),
        is_final=core.is_final_month,
        schedule=_schedule_dict(core_schedule, core.is_final_month),
        content=outcome_content,
        professional=professional,
        diagnostics=core.diagnostics,
    )


def _schedule_dict(schedule, is_final):
    return {
        "startMonth": schedule["startMonth"],
        "lastDepreciationMonth": schedule["lastDepreciationMonth"],
        "isFinalMonth": is_final,
    }


def _build_professional(
    company,
    period,
    ledger,
    dep_policy,
    prior,
    content,
    schedule,
    core,
    scale,
):
    professional = {
        "schemaVersion": VERSION_RESULT,
        "companyId": company.company_id,
        "ledgerId": company.ledger_id,
        "currency": company.currency,
        "module": ledger.module,
        "moduleVersion": MODULE_VERSION,
        "objectId": ledger.asset_id,
        "periodId": period.period_id,
        "asset": {
            "assetId": ledger.asset_id,
            "revision": ledger.revision,
            "usage": ledger.usage,
            "originalCost": _plain(ledger.original_cost),
            "residualValue": _plain(ledger.residual_value),
            "depreciableBase": _plain(ledger.original_cost - ledger.residual_value),
            "usefulLifeMonths": ledger.useful_life_months,
            "inServiceDate": ledger.in_service_date.isoformat(),
            "disposalDate": ledger.disposal_date.isoformat() if ledger.disposal_date else None,
        },
        "policy": {
            "policyId": dep_policy.policy_id,
            "revision": dep_policy.revision,
            "depreciationMethod": dep_policy.method,
            "startRule": dep_policy.start_rule,
            "endRule": dep_policy.end_rule,
        },
        "prior": {
            "periodId": prior.period_id,
            "snapshotSha256": prior.sha256,
            "monthsDepreciated": content["monthsDepreciated"],
            "cumulativeDepreciation": content["cumulativeDepreciation"],
        },
        "schedule": _schedule_dict(schedule, core.is_final_month),
        "computation": {
            "monthlyDepreciation": format_amount(core.monthly_depreciation, scale),
            "periodDepreciation": format_amount(core.period_depreciation, scale),
            "cumulativeDepreciation": format_amount(core.closing_cumulative, scale),
            "monthsDepreciated": core.closing_months_depreciated,
            "remainingMonths": core.remaining_months,
            "netBookValue": format_amount(core.net_book_value, scale),
            "tailTopUp": _plain(core.tail_top_up),
            "isFinalMonth": core.is_final_month,
        },
        "status": core.status,
        "issues": [dict(item) for item in core.diagnostics],
    }
    # The published result keeps its exact legacy shape while the opening basis
    # follows the schedule. Only a book opening that differs from the schedule
    # (or an abnormal final-month top-up) adds the disclosure block, so existing
    # verified examples stay byte-for-byte compatible.
    if core.diagnostics:
        professional["opening"] = {
            "theoreticalOpeningCumulative": format_amount(
                core.theoretical_opening_cumulative, scale
            ),
            "priorScheduleDelta": format_amount(core.prior_schedule_delta, scale),
        }
    return professional


def _content(ledger, base, months, schedule, months_done, cumulative, scale):
    return {
        "assetId": ledger.asset_id,
        "originalCost": _plain(ledger.original_cost),
        "residualValue": _plain(ledger.residual_value),
        "depreciableBase": _plain(base),
        "usefulLifeMonths": months,
        "monthsDepreciated": months_done,
        "cumulativeDepreciation": format_amount(cumulative, scale),
        "remainingMonths": months - months_done,
        "netBookValue": format_amount(ledger.original_cost - cumulative, scale),
        "startMonth": schedule["startMonth"],
        "lastDepreciationMonth": schedule["lastDepreciationMonth"],
    }


def _validate_prior(content, ledger, base, months, schedule, prior):
    require_object(content, "/snapshot/content")
    check_fields(
        content,
        (
            "assetId",
            "originalCost",
            "residualValue",
            "depreciableBase",
            "usefulLifeMonths",
            "monthsDepreciated",
            "cumulativeDepreciation",
            "remainingMonths",
            "netBookValue",
            "startMonth",
            "lastDepreciationMonth",
        ),
        "/snapshot/content",
    )
    if content["assetId"] != ledger.asset_id:
        fail(E_ASSET_PRIOR_MISMATCH, "/snapshot/content/assetId", "the prior snapshot covers another asset")
    if content["originalCost"] != _plain(ledger.original_cost) or content["residualValue"] != _plain(ledger.residual_value):
        fail(E_ASSET_PRIOR_MISMATCH, "/snapshot/content/originalCost", "the prior terms differ from the current ledger")
    if content["usefulLifeMonths"] != months:
        fail(E_ASSET_PRIOR_MISMATCH, "/snapshot/content/usefulLifeMonths", "the prior life differs from the current ledger")
    if content["startMonth"] != schedule["startMonth"]:
        fail(E_ASSET_PRIOR_MISMATCH, "/snapshot/content/startMonth", "the prior start month differs")
    if content["lastDepreciationMonth"] != schedule["lastDepreciationMonth"]:
        fail(E_ASSET_PRIOR_MISMATCH, "/snapshot/content/lastDepreciationMonth", "the prior last month differs")
    done = require_int(content["monthsDepreciated"], "/snapshot/content/monthsDepreciated", minimum=0, maximum=months)
    cumulative = parse_amount_text(content["cumulativeDepreciation"], "/snapshot/content/cumulativeDepreciation")
    remaining = require_int(content["remainingMonths"], "/snapshot/content/remainingMonths", minimum=0, maximum=months)
    if remaining != months - done:
        fail(E_ASSET_PRIOR_MISMATCH, "/snapshot/content/remainingMonths", "remaining months is inconsistent")
    # The book-confirmed opening cumulative is accepted as-is. It is not forced
    # to equal the theoretical monthly schedule; the gap is disclosed later as
    # ``theoreticalOpeningCumulative`` / ``priorScheduleDelta`` and only the
    # accounting invariants below remain hard blocks.
    if cumulative > base:
        fail(
            E_ASSET_STATE_INVALID,
            "/snapshot/content/cumulativeDepreciation",
            "the prior cumulative exceeds the depreciable amount",
        )
    expected_net = ledger.original_cost - cumulative
    if content["netBookValue"] != _plain(expected_net):
        fail(E_ASSET_PRIOR_MISMATCH, "/snapshot/content/netBookValue", "the prior net book value is inconsistent")
    if content["depreciableBase"] != _plain(base):
        fail(E_ASSET_PRIOR_MISMATCH, "/snapshot/content/depreciableBase", "the prior depreciable base differs")


def _scale_of(value):
    text = _plain(value)
    return fraction_digits(text)


def validate_result(
    outcome,
    company,
    accounting_policy,
    chart,
    period,
    ledger,
    dep_policy,
    binding,
    business,
    execution_id,
):
    """Build candidate detail/voucher objects from an already computed outcome."""
    if outcome.status != "accrued":
        detail = Detail("no-depreciation", outcome.raw_text, outcome.amount_text, outcome.delta_text, None)
        return (detail,), (), outcome
    mapping = dep_policy.mapping_for(ledger.usage)
    detail = Detail("d1", outcome.raw_text, outcome.amount_text, outcome.delta_text, outcome.slot)
    entries = (
        Entry(mapping["expenseAccountCode"], "debit", outcome.amount_text),
        Entry(mapping["accumulatedDepreciationCode"], "credit", outcome.amount_text),
    )
    voucher = build_candidate_voucher(
        binding.company_id,
        binding.ledger_id,
        period.period_id,
        period.end_date.isoformat(),
        company.currency,
        ledger.module,
        SOURCE_SYSTEM,
        ledger.asset_id,
        business,
        execution_id,
        outcome.slot,
        "虚构固定资产折旧计提 " + ledger.asset_id,
        entries,
    )
    validate_voucher_against_context(
        voucher,
        binding,
        company,
        accounting_policy,
        chart,
        period,
        business,
        expected_execution_id=execution_id,
        require_open=True,
        expected_module=ledger.module,
        expected_source_system=SOURCE_SYSTEM,
        expected_source_id=ledger.asset_id,
    )
    return (detail,), (voucher,), outcome


def make_compute(ledger, dep_policy, prior):
    """Return a month_end_result compute hook and a holder for the outcome."""
    holder = {}

    def compute(ctx):
        try:
            outcome = compute_depreciation(
                ctx.company, ctx.policy, ctx.chart, ctx.period, ledger, dep_policy, prior
            )
            details, candidates, outcome = validate_result(
                outcome,
                ctx.company,
                ctx.policy,
                ctx.chart,
                ctx.period,
                ledger,
                dep_policy,
                ctx.binding,
                ctx.business_id,
                ctx.execution_id,
            )
        except EfsError as error:
            holder["outcome"] = None
            holder["error"] = error
            return (), (), (Issue(error.code, "blocking", error.path, error.message),), "blocked"
        holder["outcome"] = outcome
        holder.pop("error", None)
        # Diagnostics stay in the professional result. They are disclosure
        # notes (a book opening that differs from the schedule, or an unusual
        # final-month top-up), not review gates: the month computation and its
        # candidate voucher are complete, and a normal month still publishes its
        # snapshot so the next month can inherit it.
        if outcome.status == "accrued":
            return details, candidates, (), "success"
        return details, (), (), "success"

    return compute, holder


def build_month_snapshot(identity, period_id, execution_id, prior, content):
    return {
        "schemaVersion": snap.SNAPSHOT_VERSION,
        "companyId": identity["companyId"],
        "ledgerId": identity["ledgerId"],
        "currency": identity["currency"],
        "module": identity["module"],
        "objectId": identity["objectId"],
        "periodId": period_id,
        "version": 1,
        "kind": snap.KIND_MONTH,
        "status": snap.STATUS_CONFIRMED,
        "moduleVersion": MODULE_VERSION,
        "executionId": execution_id,
        "previousSha256": prior.sha256,
        "supersedes": None,
        "content": content,
    }


def build_opening_snapshot(identity, period_id, content):
    return {
        "schemaVersion": snap.SNAPSHOT_VERSION,
        "companyId": identity["companyId"],
        "ledgerId": identity["ledgerId"],
        "currency": identity["currency"],
        "module": identity["module"],
        "objectId": identity["objectId"],
        "periodId": period_id,
        "version": 1,
        "kind": snap.KIND_OPENING,
        "status": snap.STATUS_CONFIRMED,
        "moduleVersion": MODULE_VERSION,
        "executionId": None,
        "previousSha256": None,
        "supersedes": None,
        "content": content,
    }

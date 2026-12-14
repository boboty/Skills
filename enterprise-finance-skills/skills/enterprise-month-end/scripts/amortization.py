"""EFS-03 independent generic amortization module.

The module owns the professional fields, the calculation and its evidence for
one explicitly identified amortizable object (an intangible asset or a
long-term deferred expense) and one natural month. It imports the shared public
layer, the month-end assembly and the shared month-end snapshot mechanism,
never the other way round. It deliberately does **not** import the fixed-asset
depreciation calculation: EFS-02 and EFS-03 are independent professional
modules that only share the common layer.

Nothing is defaulted. The ledger explicitly declares the amortizable category,
the original amount, the residual amount, the term in months, the in-service
date and the referenced policy version. The policy explicitly declares the
method, the start rule, the end rule and the usage-to-account mapping. A
confirmed prior snapshot supplies the opening state. Early termination, a
missing or mismatched policy, an unsupported object category, an inconsistent
term or any other unsupported change blocks; the engine never infers it.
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

VERSION_LEDGER = "efs/amortization-ledger/v1"
VERSION_POLICY = "efs/amortization-policy/v1"
VERSION_SOURCE = "efs/amortization-source/v1"
VERSION_RESULT = "efs/amortization-result/v1"

MODULE = "generic-amortization"
MODULE_VERSION = "1.0.0"
SOURCE_SYSTEM = "amortization-ledger"

METHODS = ("STRAIGHT_LINE",)
START_RULES = ("MONTH_AFTER_IN_SERVICE", "IN_SERVICE_MONTH")
END_RULES = ("MATURITY_MONTH", "MONTH_BEFORE_MATURITY")
CATEGORIES = ("INTANGIBLE_ASSET", "LONG_TERM_DEFERRED_EXPENSE")

E_AMORT_POLICY_MISSING = "EFS_AMORTIZATION_POLICY_MISSING"
E_AMORT_MAPPING_MISSING = "EFS_AMORTIZATION_MAPPING_MISSING"
E_AMORT_TERM_INVALID = "EFS_AMORTIZATION_TERM_INVALID"
E_AMORT_PRIOR_MISMATCH = "EFS_AMORTIZATION_PRIOR_MISMATCH"
E_AMORT_SCHEDULE_MISMATCH = "EFS_AMORTIZATION_SCHEDULE_MISMATCH"
E_AMORT_STATE_INVALID = "EFS_AMORTIZATION_STATE_INVALID"
E_AMORT_TERMINATION_UNSUPPORTED = "EFS_AMORTIZATION_TERMINATION_UNSUPPORTED"
E_AMORT_CHANGE_UNSUPPORTED = "EFS_AMORTIZATION_CHANGE_UNSUPPORTED"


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


def _add(left, right):
    """Exact addition with a precision derived from the operands.

    The process-wide Decimal context defaults to 28 significant digits, which is
    smaller than the amount strings the public layer accepts. Every amount
    operation here therefore derives its own precision so a legal large or
    high-scale amount never rounds silently.
    """
    precision = max(len(left.as_tuple().digits), len(right.as_tuple().digits)) + 8
    context = decimal.Context(prec=max(precision, 32), rounding=decimal.ROUND_HALF_UP)
    with decimal.localcontext(context):
        return left + right


def _subtract(left, right):
    precision = max(len(left.as_tuple().digits), len(right.as_tuple().digits)) + 8
    context = decimal.Context(prec=max(precision, 32), rounding=decimal.ROUND_HALF_UP)
    with decimal.localcontext(context):
        return left - right


def _plain(value):
    return format(value, "f")


def monthly_amount(base, term_months, scale, rounding):
    """Scheduled straight-line monthly amount for one amortizable base."""
    return quantize_amount(_divide(base, term_months), scale, rounding)


def straight_line_month(
    base, term_months, months_done, opening_cumulative, scale, rounding
):
    """Pure straight-line arithmetic for the month being computed.

    ``months_done`` is the number of months already amortized before this month
    and ``opening_cumulative`` the carried cumulative amount at that point. The
    final month takes ``base - opening_cumulative`` so the cumulative exactly
    equals the amortizable base; every other month takes the quantized monthly
    amount. ``raw_text`` is the exact unrounded amount, ``tail_text`` the final
    month's top-up above the scheduled monthly amount.

    This is the single straight-line rule shared by the monthly snapshot path
    (``compute_amortization``) and the batch path (``amortization_batch``); the
    callers keep their own business validations.
    """
    monthly = monthly_amount(base, term_months, scale, rounding)
    is_final = months_done + 1 == term_months
    if is_final:
        amount = _subtract(base, opening_cumulative)
        return monthly, amount, _plain(amount), _plain(_subtract(amount, monthly)), True
    exact = _divide(base, term_months)
    amount = quantize_amount(exact, scale, rounding)
    return monthly, amount, _plain(exact), "0", False


def _month_of(value):
    return ids.period_of_date(value)


@dataclass(frozen=True)
class AmortizationLedger:
    company_id: str
    ledger_id: str
    currency: str
    module: str
    object_id: str
    revision: int
    object_name: str
    category: str
    usage: str
    amortization_policy_id: str
    amortization_policy_revision: int
    original_amount: decimal.Decimal
    residual_value: decimal.Decimal
    term_months: int
    in_service_date: object
    maturity_date: object
    early_termination_date: object

    @classmethod
    def from_mapping(cls, obj, path="/amortizationLedger"):
        require_object(obj, path)
        required = (
            "schemaVersion",
            "companyId",
            "ledgerId",
            "currency",
            "module",
            "objectId",
            "revision",
            "objectName",
            "category",
            "usage",
            "amortizationPolicyId",
            "amortizationPolicyRevision",
            "originalAmount",
            "residualValue",
            "termMonths",
            "inServiceDate",
        )
        allowed = required + ("maturityDate", "earlyTerminationDate")
        check_fields(obj, required, path, allowed=allowed)
        if obj["schemaVersion"] != VERSION_LEDGER:
            fail(E_VERSION_UNSUPPORTED, path + "/schemaVersion", "unsupported ledger version")
        maturity = None
        if "maturityDate" in obj:
            maturity = ids.parse_date(obj["maturityDate"], path + "/maturityDate")
        termination = None
        if "earlyTerminationDate" in obj:
            termination = ids.parse_date(
                obj["earlyTerminationDate"], path + "/earlyTerminationDate"
            )
        return cls(
            company_id=ids.require_id(obj["companyId"], path + "/companyId"),
            ledger_id=ids.require_id(obj["ledgerId"], path + "/ledgerId"),
            currency=ids.require_currency(obj["currency"], path + "/currency"),
            module=ids.require_id(obj["module"], path + "/module"),
            object_id=ids.require_id(obj["objectId"], path + "/objectId"),
            revision=require_int(obj["revision"], path + "/revision", minimum=1),
            object_name=require_text(obj["objectName"], path + "/objectName"),
            category=require_enum(obj["category"], CATEGORIES, path + "/category"),
            usage=ids.require_id(obj["usage"], path + "/usage"),
            amortization_policy_id=ids.require_id(
                obj["amortizationPolicyId"], path + "/amortizationPolicyId"
            ),
            amortization_policy_revision=require_int(
                obj["amortizationPolicyRevision"],
                path + "/amortizationPolicyRevision",
                minimum=1,
            ),
            original_amount=parse_amount_text(obj["originalAmount"], path + "/originalAmount"),
            residual_value=parse_amount_text(obj["residualValue"], path + "/residualValue"),
            term_months=require_int(obj["termMonths"], path + "/termMonths", minimum=1),
            in_service_date=ids.parse_date(obj["inServiceDate"], path + "/inServiceDate"),
            maturity_date=maturity,
            early_termination_date=termination,
        )


@dataclass(frozen=True)
class AmortizationPolicy:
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
    def from_mapping(cls, obj, path="/amortizationPolicy"):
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
                "amortizationMethod",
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
                ("usage", "expenseAccountCode", "accumulatedAmortizationCode"),
                item_path,
            )
            usage = ids.require_id(raw["usage"], item_path + "/usage")
            if usage in seen:
                fail(E_AMORT_MAPPING_MISSING, item_path + "/usage", "duplicate usage mapping")
            if previous is not None and usage < previous:
                fail(E_AMORT_MAPPING_MISSING, item_path + "/usage", "usage mappings must be sorted")
            seen.add(usage)
            previous = usage
            accounts.append(
                {
                    "usage": usage,
                    "expenseAccountCode": ids.require_id(
                        raw["expenseAccountCode"], item_path + "/expenseAccountCode"
                    ),
                    "accumulatedAmortizationCode": ids.require_id(
                        raw["accumulatedAmortizationCode"],
                        item_path + "/accumulatedAmortizationCode",
                    ),
                }
            )
        if not accounts:
            fail(E_AMORT_MAPPING_MISSING, path + "/usageAccounts", "usage mapping is empty")
        return cls(
            company_id=ids.require_id(obj["companyId"], path + "/companyId"),
            ledger_id=ids.require_id(obj["ledgerId"], path + "/ledgerId"),
            currency=ids.require_currency(obj["currency"], path + "/currency"),
            module=ids.require_id(obj["module"], path + "/module"),
            policy_id=ids.require_id(obj["policyId"], path + "/policyId"),
            revision=require_int(obj["revision"], path + "/revision", minimum=1),
            method=require_enum(obj["amortizationMethod"], METHODS, path + "/amortizationMethod"),
            start_rule=require_enum(obj["startRule"], START_RULES, path + "/startRule"),
            end_rule=require_enum(obj["endRule"], END_RULES, path + "/endRule"),
            usage_accounts=tuple(accounts),
        )

    def mapping_for(self, usage):
        for item in self.usage_accounts:
            if item["usage"] == usage:
                return item
        fail(E_AMORT_MAPPING_MISSING, "/usageAccounts", "no account mapping for the object usage")


class AmortizationSource(object):
    """Evidence-facing projection of the full professional input.

    Display-only fields (the object name) are excluded so that renaming an
    object does not change the calculation fingerprint. The projection includes
    the amortization policy and the usage mapping because both affect the
    numbers or the accounts.
    """

    def __init__(self, ledger, policy, period_id):
        self.company_id = ledger.company_id
        self.ledger_id = ledger.ledger_id
        self.period_id = period_id
        self.source_system = SOURCE_SYSTEM
        self.source_id = ledger.object_id
        self.raw = {
            "schemaVersion": VERSION_SOURCE,
            "companyId": ledger.company_id,
            "ledgerId": ledger.ledger_id,
            "currency": ledger.currency,
            "module": ledger.module,
            "sourceSystem": SOURCE_SYSTEM,
            "sourceId": ledger.object_id,
            "periodId": period_id,
            "object": {
                "objectId": ledger.object_id,
                "revision": ledger.revision,
                "category": ledger.category,
                "usage": ledger.usage,
                "originalAmount": _plain(ledger.original_amount),
                "residualValue": _plain(ledger.residual_value),
                "termMonths": ledger.term_months,
                "inServiceDate": ledger.in_service_date.isoformat(),
                "amortizationPolicyId": ledger.amortization_policy_id,
                "amortizationPolicyRevision": ledger.amortization_policy_revision,
            },
            "amortizationPolicy": {
                "policyId": policy.policy_id,
                "revision": policy.revision,
                "amortizationMethod": policy.method,
                "startRule": policy.start_rule,
                "endRule": policy.end_rule,
                "usageAccounts": [dict(item) for item in policy.usage_accounts],
            },
        }
        if ledger.maturity_date is not None:
            self.raw["object"]["maturityDate"] = ledger.maturity_date.isoformat()

    def to_dict(self):
        return self.raw


@dataclass(frozen=True)
class AmortizationOutcome:
    status: str
    amount_text: str
    raw_text: str
    delta_text: str
    slot: object
    monthly_text: str
    cumulative_text: str
    months_amortized: int
    remaining_months: int
    net_carrying_text: str
    is_final: bool
    schedule: dict
    content: dict
    professional: dict


def _schedule(ledger, policy):
    """Derive and cross-check the amortization schedule.

    ``termMonths`` always describes how many natural months are amortized from
    the derived start month. An optional explicit ``maturityDate`` must agree
    with that term under the policy end rule; a disagreement blocks instead of
    silently preferring one of the two.
    """
    in_service = _month_of(ledger.in_service_date)
    if policy.start_rule == "IN_SERVICE_MONTH":
        start = in_service
    else:
        start = snap.next_period(in_service)
    term_last = snap.add_months(start, ledger.term_months - 1)
    if ledger.maturity_date is None:
        if policy.end_rule != "MATURITY_MONTH":
            fail(
                E_AMORT_TERM_INVALID,
                "/amortizationPolicy/endRule",
                "the end rule requires an explicit maturity date",
            )
        return {
            "startMonth": start,
            "lastAmortizationMonth": term_last,
            "maturityMonth": term_last,
        }
    if ledger.maturity_date < ledger.in_service_date:
        fail(
            E_AMORT_TERM_INVALID,
            "/amortizationLedger/maturityDate",
            "the maturity date precedes the in-service date",
        )
    maturity = _month_of(ledger.maturity_date)
    if policy.end_rule == "MATURITY_MONTH":
        expected_last = maturity
    else:
        expected_last = snap.previous_period(maturity)
    if expected_last != term_last:
        fail(
            E_AMORT_TERM_INVALID,
            "/amortizationLedger/maturityDate",
            "the maturity date and the term months do not describe one schedule",
        )
    return {
        "startMonth": start,
        "lastAmortizationMonth": expected_last,
        "maturityMonth": maturity,
    }


def compute_amortization(company, accounting_policy, chart, period, ledger, policy, prior):
    """Compute one month of straight-line amortization.

    Returns an :class:`AmortizationOutcome`. Raises ``EfsError`` for a business
    validation failure so the caller can turn it into a blocked result.
    """
    if ledger.company_id != company.company_id or ledger.ledger_id != company.ledger_id:
        fail(E_AMORT_STATE_INVALID, "/amortizationLedger", "ledger belongs to another company or ledger")
    if ledger.currency != company.currency:
        fail(E_AMORT_STATE_INVALID, "/amortizationLedger/currency", "ledger currency differs")
    if policy.company_id != company.company_id or policy.ledger_id != company.ledger_id:
        fail(E_AMORT_POLICY_MISSING, "/amortizationPolicy", "policy belongs to another company or ledger")
    if policy.currency != company.currency or policy.module != ledger.module:
        fail(E_AMORT_POLICY_MISSING, "/amortizationPolicy", "policy currency or module differs")
    if (
        policy.policy_id != ledger.amortization_policy_id
        or policy.revision != ledger.amortization_policy_revision
    ):
        fail(
            E_AMORT_POLICY_MISSING,
            "/amortizationLedger/amortizationPolicyId",
            "the referenced policy version is not the supplied one",
        )
    if ledger.module != MODULE:
        fail(E_AMORT_STATE_INVALID, "/amortizationLedger/module", "ledger module is not generic amortization")
    if ledger.early_termination_date is not None:
        fail(
            E_AMORT_TERMINATION_UNSUPPORTED,
            "/amortizationLedger/earlyTerminationDate",
            "early termination is not supported; a new confirmed baseline is required",
        )
    scale = accounting_policy.scale
    if (
        fraction_digits(_plain(ledger.original_amount)) != scale
        or fraction_digits(_plain(ledger.residual_value)) != scale
    ):
        fail(
            E_AMORT_TERM_INVALID,
            "/amortizationLedger/originalAmount",
            "the amounts do not use the policy scale",
        )
    base = ledger.original_amount - ledger.residual_value
    if base <= 0:
        fail(
            E_AMORT_TERM_INVALID,
            "/amortizationLedger/residualValue",
            "the residual leaves no amortizable amount",
        )
    months = ledger.term_months
    schedule = _schedule(ledger, policy)
    if prior is None:
        fail(E_AMORT_PRIOR_MISMATCH, "/snapshot", "a confirmed prior snapshot is required")
    content = prior.content
    _validate_prior(
        content,
        ledger,
        base,
        months,
        schedule,
        prior,
        scale,
        accounting_policy.rounding,
    )
    monthly = quantize_amount(_divide(base, months), scale, accounting_policy.rounding)
    current = period.period_id
    current_index = snap.month_index(current)
    start_index = snap.month_index(schedule["startMonth"])
    last_index = snap.month_index(schedule["lastAmortizationMonth"])
    if current_index < start_index:
        expected_done = 0
        eligible = False
    elif current_index > last_index:
        expected_done = months
        eligible = False
    else:
        expected_done = current_index - start_index
        eligible = True
    if content["monthsAmortized"] != expected_done:
        fail(
            E_AMORT_SCHEDULE_MISMATCH,
            "/snapshot/content/monthsAmortized",
            "the prior snapshot does not match the derived amortization schedule",
        )
    prior_cumulative = parse_amount_text(
        content["cumulativeAmortization"], "/snapshot/content/cumulativeAmortization"
    )
    if not eligible:
        zero = quantize_amount(decimal.Decimal(0), scale, accounting_policy.rounding)
        outcome_content = _content(
            ledger, base, months, schedule, expected_done, prior_cumulative, scale
        )
        professional = _build_professional(
            company,
            period,
            ledger,
            policy,
            prior,
            content,
            schedule,
            False,
            "no-amortization",
            format_amount(zero, scale),
            monthly,
            prior_cumulative,
            expected_done,
            "0",
            scale,
        )
        return AmortizationOutcome(
            status="no-amortization",
            amount_text=format_amount(zero, scale),
            raw_text="0",
            delta_text="0",
            slot=None,
            monthly_text=format_amount(monthly, scale),
            cumulative_text=format_amount(prior_cumulative, scale),
            months_amortized=expected_done,
            remaining_months=months - expected_done,
            net_carrying_text=format_amount(ledger.original_amount - prior_cumulative, scale),
            is_final=False,
            schedule=_schedule_dict(schedule, False),
            content=outcome_content,
            professional=professional,
        )
    m = expected_done + 1
    monthly, amount, raw_text, tail, is_final = straight_line_month(
        base, months, expected_done, prior_cumulative, scale, accounting_policy.rounding
    )
    if amount < 0:
        fail(
            E_AMORT_STATE_INVALID,
            "/snapshot/content/cumulativeAmortization",
            "the prior cumulative exceeds the amortizable amount",
        )
    if amount == 0:
        fail(
            E_AMORT_TERM_INVALID,
            "/amortizationLedger/termMonths",
            "the periodic amount quantizes to zero and cannot be represented",
        )
    cumulative = _add(prior_cumulative, amount)
    if cumulative > base:
        fail(E_AMORT_TERM_INVALID, "/amortizationLedger", "the computed cumulative exceeds the amortizable amount")
    if not is_final and cumulative == base:
        fail(
            E_AMORT_TERM_INVALID,
            "/amortizationLedger/termMonths",
            "the schedule finishes before the stated term",
        )
    amount_text = format_amount(amount, scale)
    outcome_content = _content(ledger, base, months, schedule, m, cumulative, scale)
    professional = _build_professional(
        company,
        period,
        ledger,
        policy,
        prior,
        content,
        schedule,
        is_final,
        "amortized",
        amount_text,
        monthly,
        cumulative,
        m,
        tail,
        scale,
    )
    return AmortizationOutcome(
        status="amortized",
        amount_text=amount_text,
        raw_text=raw_text,
        delta_text=rounding_delta(amount, parse_amount_text(raw_text, "/detail/rawAmount")),
        slot="amort-" + ledger.usage,
        monthly_text=format_amount(monthly, scale),
        cumulative_text=format_amount(cumulative, scale),
        months_amortized=m,
        remaining_months=months - m,
        net_carrying_text=format_amount(ledger.original_amount - cumulative, scale),
        is_final=is_final,
        schedule=_schedule_dict(schedule, is_final),
        content=outcome_content,
        professional=professional,
    )


def _schedule_dict(schedule, is_final):
    return {
        "startMonth": schedule["startMonth"],
        "lastAmortizationMonth": schedule["lastAmortizationMonth"],
        "isFinalMonth": is_final,
    }


def _build_professional(
    company,
    period,
    ledger,
    policy,
    prior,
    content,
    schedule,
    is_final,
    status,
    amount_text,
    monthly,
    cumulative,
    months_done,
    tail,
    scale,
):
    return {
        "schemaVersion": VERSION_RESULT,
        "companyId": company.company_id,
        "ledgerId": company.ledger_id,
        "currency": company.currency,
        "module": ledger.module,
        "moduleVersion": MODULE_VERSION,
        "objectId": ledger.object_id,
        "periodId": period.period_id,
        "category": ledger.category,
        "ledger": {
            "objectId": ledger.object_id,
            "revision": ledger.revision,
            "category": ledger.category,
            "usage": ledger.usage,
            "originalAmount": _plain(ledger.original_amount),
            "residualValue": _plain(ledger.residual_value),
            "amortizableBase": _plain(ledger.original_amount - ledger.residual_value),
            "termMonths": ledger.term_months,
            "inServiceDate": ledger.in_service_date.isoformat(),
            "maturityDate": (
                ledger.maturity_date.isoformat() if ledger.maturity_date else None
            ),
        },
        "policy": {
            "policyId": policy.policy_id,
            "revision": policy.revision,
            "amortizationMethod": policy.method,
            "startRule": policy.start_rule,
            "endRule": policy.end_rule,
        },
        "prior": {
            "periodId": prior.period_id,
            "snapshotSha256": prior.sha256,
            "monthsAmortized": content["monthsAmortized"],
            "cumulativeAmortization": content["cumulativeAmortization"],
        },
        "schedule": _schedule_dict(schedule, is_final),
        "computation": {
            "monthlyAmortization": format_amount(monthly, scale),
            "periodAmortization": amount_text,
            "cumulativeAmortization": format_amount(cumulative, scale),
            "monthsAmortized": months_done,
            "remainingMonths": ledger.term_months - months_done,
            "netCarryingAmount": format_amount(ledger.original_amount - cumulative, scale),
            "tailTopUp": tail,
            "isFinalMonth": is_final,
        },
        "status": status,
        "issues": [],
    }


def _content(ledger, base, months, schedule, months_done, cumulative, scale):
    return {
        "objectId": ledger.object_id,
        "category": ledger.category,
        "originalAmount": _plain(ledger.original_amount),
        "residualValue": _plain(ledger.residual_value),
        "amortizableBase": _plain(base),
        "termMonths": months,
        "monthsAmortized": months_done,
        "cumulativeAmortization": format_amount(cumulative, scale),
        "remainingMonths": months - months_done,
        "netCarryingAmount": format_amount(ledger.original_amount - cumulative, scale),
        "startMonth": schedule["startMonth"],
        "lastAmortizationMonth": schedule["lastAmortizationMonth"],
    }


def _validate_prior(content, ledger, base, months, schedule, prior, scale, rounding):
    require_object(content, "/snapshot/content")
    check_fields(
        content,
        (
            "objectId",
            "category",
            "originalAmount",
            "residualValue",
            "amortizableBase",
            "termMonths",
            "monthsAmortized",
            "cumulativeAmortization",
            "remainingMonths",
            "netCarryingAmount",
            "startMonth",
            "lastAmortizationMonth",
        ),
        "/snapshot/content",
    )
    if content["objectId"] != ledger.object_id:
        fail(E_AMORT_PRIOR_MISMATCH, "/snapshot/content/objectId", "the prior snapshot covers another object")
    if content["category"] != ledger.category:
        fail(
            E_AMORT_CHANGE_UNSUPPORTED,
            "/snapshot/content/category",
            "the amortizable category changed since the prior snapshot",
        )
    if content["originalAmount"] != _plain(ledger.original_amount) or content[
        "residualValue"
    ] != _plain(ledger.residual_value):
        fail(
            E_AMORT_PRIOR_MISMATCH,
            "/snapshot/content/originalAmount",
            "the prior terms differ from the current ledger",
        )
    if content["termMonths"] != months:
        fail(
            E_AMORT_PRIOR_MISMATCH,
            "/snapshot/content/termMonths",
            "the prior term differs from the current ledger",
        )
    if content["startMonth"] != schedule["startMonth"]:
        fail(E_AMORT_PRIOR_MISMATCH, "/snapshot/content/startMonth", "the prior start month differs")
    if content["lastAmortizationMonth"] != schedule["lastAmortizationMonth"]:
        fail(
            E_AMORT_PRIOR_MISMATCH,
            "/snapshot/content/lastAmortizationMonth",
            "the prior last amortization month differs",
        )
    done = require_int(
        content["monthsAmortized"],
        "/snapshot/content/monthsAmortized",
        minimum=0,
        maximum=months,
    )
    cumulative = parse_amount_text(
        content["cumulativeAmortization"], "/snapshot/content/cumulativeAmortization"
    )
    remaining = require_int(
        content["remainingMonths"],
        "/snapshot/content/remainingMonths",
        minimum=0,
        maximum=months,
    )
    if remaining != months - done:
        fail(
            E_AMORT_PRIOR_MISMATCH,
            "/snapshot/content/remainingMonths",
            "remaining months is inconsistent",
        )
    monthly = quantize_amount(_divide(base, months), scale, rounding)
    if done == months:
        expected = base
    else:
        expected = _multiply(monthly, done)
    if cumulative != expected:
        fail(
            E_AMORT_PRIOR_MISMATCH,
            "/snapshot/content/cumulativeAmortization",
            "the prior cumulative does not follow the schedule",
        )
    if done < months and expected >= base:
        fail(
            E_AMORT_PRIOR_MISMATCH,
            "/snapshot/content/cumulativeAmortization",
            "the prior state finishes the schedule before the final period",
        )
    expected_net = ledger.original_amount - cumulative
    if content["netCarryingAmount"] != _plain(expected_net):
        fail(
            E_AMORT_PRIOR_MISMATCH,
            "/snapshot/content/netCarryingAmount",
            "the prior net carrying amount is inconsistent",
        )
    if content["amortizableBase"] != _plain(base):
        fail(
            E_AMORT_PRIOR_MISMATCH,
            "/snapshot/content/amortizableBase",
            "the prior amortizable base differs",
        )


def validate_result(
    outcome,
    company,
    accounting_policy,
    chart,
    period,
    ledger,
    policy,
    binding,
    business,
    execution_id,
):
    """Build candidate detail/voucher objects from an already computed outcome."""
    if outcome.status != "amortized":
        detail = Detail(
            "no-amortization", outcome.raw_text, outcome.amount_text, outcome.delta_text, None
        )
        return (detail,), (), outcome
    mapping = policy.mapping_for(ledger.usage)
    detail = Detail("d1", outcome.raw_text, outcome.amount_text, outcome.delta_text, outcome.slot)
    entries = (
        Entry(mapping["expenseAccountCode"], "debit", outcome.amount_text),
        Entry(mapping["accumulatedAmortizationCode"], "credit", outcome.amount_text),
    )
    voucher = build_candidate_voucher(
        binding.company_id,
        binding.ledger_id,
        period.period_id,
        period.end_date.isoformat(),
        company.currency,
        ledger.module,
        SOURCE_SYSTEM,
        ledger.object_id,
        business,
        execution_id,
        outcome.slot,
        "通用摊销计提 " + ledger.object_id,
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
        expected_source_id=ledger.object_id,
    )
    return (detail,), (voucher,), outcome


def make_compute(ledger, policy, prior):
    """Return a month_end_result compute hook and a holder for the outcome."""
    holder = {}

    def compute(ctx):
        try:
            outcome = compute_amortization(
                ctx.company, ctx.policy, ctx.chart, ctx.period, ledger, policy, prior
            )
            details, candidates, outcome = validate_result(
                outcome,
                ctx.company,
                ctx.policy,
                ctx.chart,
                ctx.period,
                ledger,
                policy,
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
        if outcome.status == "amortized":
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
